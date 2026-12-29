import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import stat
import struct
import tempfile
import unittest
from unittest.mock import patch

import dashboard
import status


class GatewayTest(unittest.TestCase):
    @patch('status.time.monotonic', return_value=1)
    @patch('status.os.getuid', return_value=1001)
    @patch('status.socket.socket')
    @patch.object(Path, 'read_bytes', return_value=b'(mock) '+b'0 '*19+b'48')
    @patch.object(Path, 'lstat')
    def test_peer_and_frame(self, info, proc, socket, uid, clock):
        info.return_value.st_mode = stat.S_IFSOCK | 0o600
        info.return_value.st_uid = 1001
        conn = socket.return_value.__enter__.return_value
        conn.getsockopt.return_value = struct.pack('3i', 23, 1001, 0)
        frame: dict = dict(protocol=1, id=1, ok=True, result=dict(pid=23, profile='default',
                     active_agents=1, active_work=[{'kind': 'turn'}]))
        def read():
            return status.active_work(Path('synthetic'), (23, 48), 'default', 2)
        raw = json.dumps(frame).encode()+b'\n'
        conn.recv.return_value = raw
        self.assertEqual(read(), (1, []))
        self.assertEqual(json.loads(conn.sendall.call_args.args[0])['params'], {'profile': 'default'})
        unit = {'kind': 'cron', 'job_id': '?', 'pid': 23}
        frame['result']['active_work'] = [unit]
        conn.recv.return_value = json.dumps(frame).encode()+b'\n'
        self.assertEqual(read(), (1, [unit]))
        for bad in [b'{"ok":false,'+raw[1:], raw.replace(b'default', b'other'), raw.replace(b'"active_agents": 1', b'"active_agents": 0')]:
            conn.recv.return_value = bad
            with self.assertRaises(ValueError):
                read()
        conn.recv.return_value = raw
        conn.getsockopt.return_value = struct.pack('3i', 24, 1001, 0)
        with self.assertRaises(ValueError):
            read()


class CollectorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = dashboard.load(dashboard.EXAMPLE)
        self.cfg.update(agents={'default': 'Leaf'}, interfaces=['eth0'])
        self.start = 1800000000
        self.state = self.root/'state.db'
        self.board = self.root/'kanban.db'
        self.sql(self.state, '''
            CREATE TABLE session_turn_leases(conversation_id, acquired_at, expires_at);
            CREATE TABLE sessions(id,profile_name,source,chat_type,chat_id,thread_id,session_key,title,
                hidden,archived,ended_at,auto_archived,expiry_finalized,parent_session_id);
            INSERT INTO sessions VALUES('item','default','cli',NULL,NULL,NULL,NULL,'Redraw the garden',0,0,NULL,0,0,NULL);
        ''')
        self.sql(self.board, '''
            CREATE TABLE tasks(id,assignee,status,current_run_id,claim_expires,last_heartbeat_at,completed_at);
            CREATE TABLE task_runs(id,task_id,profile,status,started_at,ended_at);
            CREATE TABLE task_events(task_id,run_id,kind,created_at);
        ''')
        self.gateway: dict = {'gateway_state': 'running', 'pid': 23, 'start_time': 48,
                        'served_profiles': ['default'], 'active_agents': 0}
        self.work = self.enterContext(patch('status.active_work', return_value=(0, [])))
        self.enterContext(patch('status.resources', return_value=(None, 12, 32)))
        self.dev = self.root/'dev'
        self.enterContext(patch('status.NET_DEV', self.dev))
        self.reader = status.Collector(self.root, self.cfg)

    def sql(self, path, script):
        db = sqlite3.connect(path)
        try:
            db.executescript(script)
        finally:
            db.close()

    def sample(self, offset, stamp=None):
        now = self.start+offset
        self.gateway['updated_at'] = datetime.fromtimestamp(stamp or now, timezone.utc).isoformat()
        (self.root/'gateway_state.json').write_text(json.dumps(self.gateway))
        return self.reader.sample(now, 100+offset)

    def cron(self, home=None):
        path = (home or self.root)/'cron'/'executions.db'
        path.parent.mkdir()
        stamp = datetime.fromtimestamp(self.start, timezone.utc).isoformat()
        self.sql(path, f'''
            CREATE TABLE executions(job_id TEXT, status TEXT, pid INTEGER, process_started_at INTEGER,
                claimed_at TEXT, started_at TEXT, progress_at TEXT, finished_at TEXT, handoff_pending INTEGER);
            INSERT INTO executions VALUES('private-id','running',42,123,'{stamp}','{stamp}',NULL,NULL,0);
        ''')
        self.proc = self.enterContext(patch.object(Path, 'read_bytes', return_value=
                                      b'42 (worker) S '+b'0 '*18+b'123'))
        return path

    def parallel(self):
        self.cfg.update(agents={'default': 'Leaf', 'art': 'Sun'}, show_titles=True,
                        cron_names={'default': {'private-id': 'Report'},
                                    'art': {'private-id': 'Morning', 'second': 'Evening'}})
        self.gateway['served_profiles'].append('art')
        self.reader = status.Collector(self.root, self.cfg)
        home = self.root/'profiles'/'art'
        home.mkdir(parents=True)
        self.sql(home/'state.db', 'CREATE TABLE session_turn_leases(acquired_at, expires_at)')
        self.sql(self.state, '''
            INSERT INTO sessions SELECT 'twin',profile_name,source,NULL,NULL,NULL,NULL,title,0,0,NULL,0,0,NULL FROM sessions;
            INSERT INTO session_turn_leases VALUES('item',1799999990,1800000300),
                ('twin',1799999990,1800000300),('expired',1799999980,1799999999);
        ''')
        self.cron()
        path = self.cron(home)
        self.sql(path, '''INSERT INTO executions SELECT 'second',status,pid,process_started_at,
            claimed_at,'2027-01-15T08:00:02Z',NULL,NULL,0 FROM executions''')

    def test_active_keys_are_private_and_retired(self):
        self.parallel()
        self.cfg['show_titles'] = False
        self.sql(self.board, '''
            INSERT INTO tasks VALUES('private-task','art','running',1,1800000600,NULL,NULL);
            INSERT INTO task_runs VALUES(1,'private-task','art','running',1799999990,NULL);
        ''')
        view = self.sample(4)
        keys = view['work_keys']
        tokens = [token for group in keys for token in group]
        self.assertEqual(len(set(tokens)), 6)
        for token in tokens:
            self.assertRegex(token, r'^[A-Za-z0-9_-]{16}$')
            self.assertNotIn(token, json.dumps([view['events'], view['history']]))
        self.assertNotRegex(json.dumps(view), 'private-|twin|Redraw|Report|Morning|Evening')
        self.cfg['show_titles'] = True
        self.assertEqual(self.sample(5)['work_keys'], keys)
        self.sql(self.state, 'DELETE FROM session_turn_leases')
        self.sql(self.board, "UPDATE tasks SET status='archived'; UPDATE task_runs SET status='done'")
        self.sql(self.root/'cron'/'executions.db', "UPDATE executions SET status='completed'")
        remaining = self.sample(6)
        self.assertEqual(remaining['work_keys'], [[], keys[1][1:]])
        for token in keys[0]+keys[1][:1]:
            self.assertNotIn(token, json.dumps(remaining))
        self.sql(self.state, "INSERT INTO session_turn_leases VALUES('item',1799999990,1800000300)")
        self.sql(self.root/'cron'/'executions.db', "UPDATE executions SET status='running'")
        self.sql(self.board, "UPDATE tasks SET status='running'; UPDATE task_runs SET status='running'")
        restarted = self.sample(7)['work_keys']
        self.assertTrue(set(tokens).isdisjoint(restarted[0]+restarted[1][:1]))
        self.assertEqual(restarted[1][1:], keys[1][1:])

    def test_parallel_runs_keep_their_own_names_and_clocks(self):
        self.parallel()
        view = self.sample(4)
        turn = ['turn', 14, status.encode_title('Redraw the garden')]
        self.assertEqual(view.get('work'), [
            [3, [turn, turn, ['cron', 4, status.encode_title('Report')]]],
            [2, [['cron', 4, status.encode_title('Morning')], ['cron', 2, status.encode_title('Evening')]]]])
        self.assertNotIn('private-id', json.dumps(view))
        self.assertEqual(view['cron_titles'], [None, None])
        self.sql(self.state, "UPDATE sessions SET hidden=1 WHERE id='item'")
        self.assertEqual(self.sample(5)['work'][0][1][:2],
                         [['turn', 15, None], ['turn', 15, turn[2]]])
        self.cfg['show_titles'] = False
        self.assertTrue(all(not title for _, group in self.sample(6)['work'] for _, _, title in group))
        self.cfg['show_titles'] = True
        self.work.side_effect = OSError
        view = self.sample(7)
        self.assertEqual(view['state'], 'unknown')
        self.assertEqual(view['work'], [[2, [['turn', 17, None]]*2], [0, []]])

    def test_cron_provenance_survives_partial_chat_and_duplicate_leases(self):
        self.parallel()
        self.sql(self.state, '''
            DELETE FROM session_turn_leases WHERE conversation_id='item';
            UPDATE sessions SET source='cron',chat_type='private',chat_id=NULL,thread_id=NULL,
                session_key=NULL,title='Private prompt' WHERE id='twin';
        ''')
        job = ['cron', 8, status.encode_title('Report')]
        for case, change in [('partial', ''), ('intact', 'UPDATE sessions SET chat_type=NULL'),
                             ('duplicate', "INSERT INTO session_turn_leases SELECT * FROM session_turn_leases WHERE conversation_id='twin'")]:
            with self.subTest(case=case):
                self.sql(self.state, change)
                view = self.sample(8)
                self.assertEqual(view['work'], [[1, [job]], [2, [['cron', 8, status.encode_title('Morning')],
                                                                ['cron', 6, status.encode_title('Evening')]]]])
                self.assertEqual(view['rows'][0], ['cron', 8])
                self.assertEqual(view['state'], 'busy')
                self.assertIsNone(view['titles'][0])
                self.assertNotIn(status.encode_title('Private prompt'), json.dumps(view))
        self.sql(self.state, "INSERT INTO session_turn_leases VALUES('item',1799999990,1800000300)")
        with self.subTest(case='ordinary sibling'):
            self.assertEqual(self.sample(8)['work'][0],
                             [2, [['turn', 18, status.encode_title('Redraw the garden')], job]])
        self.sql(self.state, "UPDATE sessions SET chat_type='private' WHERE id='twin'")
        (self.root/'cron'/'executions.db').unlink()
        view = self.sample(8)
        self.assertEqual(view['cron'][0], 0)
        self.assertEqual(view['work'][0], [2, [['turn', 18, status.encode_title('Redraw the garden')],
                                              ['turn', 18, None]]])

    def test_cron_only_resets_idle(self):
        for i in range(0, 62, 2):
            view = self.sample(i)
        self.assertEqual(view['mode'], 'C')
        path = self.cron()
        view = self.sample(62)
        self.assertEqual(view['state'], 'busy')
        self.assertEqual(view['mode'], 'A')
        self.assertEqual(view['rows'], [['cron', 62]])
        self.assertEqual(view.get('work'), [[1, [['cron', 62, None]]]])
        self.assertEqual(view['cron'], [1])
        self.assertNotIn('private-id', json.dumps(view))
        self.sql(path, "UPDATE executions SET status='completed'")
        for i in range(64, 126, 2):
            view = self.sample(i)
            self.assertEqual(view['cron'], [0])
            self.assertEqual(view['mode'], 'C')

    def test_cron_privacy_and_concurrency(self):
        path = self.cron()
        self.cfg['cron_names'] = {'default': {'private-id': 'Garden <b>report</b>'}}
        self.assertEqual(self.sample(0)['cron_titles'], [None])
        self.cfg['show_titles'] = True
        self.sql(self.state, """
            INSERT INTO session_turn_leases VALUES('item',1799999990,1800000300);
            UPDATE sessions SET source='cron',title='Private prompt prefix';
        """)
        view = self.sample(2)
        self.assertEqual(view['titles'], [None])
        self.assertEqual(view['rows'], [['cron', 2]])
        self.assertEqual(view.get('work'), [[1, [['cron', 2, view['cron_titles'][0]]]]])
        self.assertEqual(base64.b64decode(view['cron_titles'][0]), b'Garden <b>report</b>')
        self.sql(path, 'INSERT INTO executions SELECT * FROM executions')
        self.sql(self.state, "UPDATE sessions SET source='cli',title='Garden plan'")
        self.cfg['cron_names']['default']['private-id'] = 'bad\nname'
        view = self.sample(4)
        self.assertEqual(view['cron'], [2])
        self.assertEqual(view['cron_titles'], [None])
        self.assertEqual(base64.b64decode(view['titles'][0]), b'Garden plan')
        self.cfg['cron_names'] = {}
        self.sql(self.board, '''
            INSERT INTO tasks VALUES('work','default','running',1,1800000600,NULL,NULL);
            INSERT INTO task_runs VALUES(1,'work','default','running',1799999990,NULL);
        ''')
        view = self.sample(6)
        self.assertEqual(view['rows'], [['task', 16]])
        self.assertEqual(view['work'][0], [4, [['task', 16, None], ['turn', 16, None], ['cron', 6, None]]])
        self.assertEqual(view['cron'], [2])
        self.assertEqual(view['cron_titles'], [None])

    def test_cron_gateway_overlap(self):
        self.cron()
        scoped = {'kind': 'cron', 'job_id': '?', 'pid': 23}
        unit = {'kind': 'cron', 'job_id': 'private-id', 'pid': 42, 'wedged': False}
        self.work.side_effect = [(1, [scoped]), (1, [unit]), (2, [scoped]), (2, [unit])]
        view = self.sample(0)
        self.assertEqual(view['rows'], [['cron', 0]])
        self.assertEqual(view.get('work'), [[1, [['cron', 0, None]]]])
        self.assertEqual(view['cron'], [1])
        self.assertEqual(view['gateway'], 1)
        self.assertNotIn('private-id', json.dumps(view))
        view = self.sample(2)
        self.assertEqual(view['rows'], [['gateway', None]])
        self.assertEqual(view['cron'], [1])
        unit['wedged'] = True
        self.work.side_effect = [(1, [scoped]), (1, [unit])]
        view = self.sample(4)
        self.assertEqual(view['cron'], [0])
        self.assertEqual(view['state'], 'unknown')

    def test_other_profile_cron(self):
        home = self.root/'profiles'/'extra'
        home.mkdir(parents=True)
        self.sql(home/'state.db', 'CREATE TABLE session_turn_leases(acquired_at, expires_at)')
        path = self.cron(home)
        self.cfg['other_profiles'] = ['extra']
        self.gateway['served_profiles'].append('extra')
        self.reader = status.Collector(self.root, self.cfg)
        view = self.sample(0)
        self.assertEqual(view['state'], 'busy')
        self.assertEqual(view['rows'], [['idle', None]])
        self.assertEqual(view['cron'], [0])
        self.assertEqual(view['other_cron'], 1)
        self.assertNotIn('extra', json.dumps(view))
        self.assertNotIn('private-id', json.dumps(view))
        self.cfg.update(show_titles=True, cron_names={'extra': {'private-id': 'Garden'}})
        self.assertEqual(self.sample(1)['events'], [[self.start, -1, 'cron_started', 'R2FyZGVu']])
        self.cron()
        self.sql(path, 'INSERT INTO executions SELECT * FROM executions')
        placeholder = {'kind': 'cron', 'job_id': '?', 'pid': 23}
        unit = {'kind': 'cron', 'job_id': 'private-id', 'pid': 42, 'wedged': False}
        self.work.side_effect = [(0, []), (1, [placeholder]), (1, [unit])]
        view = self.sample(2)
        self.assertEqual(view['cron'], [1])
        self.assertEqual(view['other_cron'], 2)
        self.assertEqual(view['gateway'], 1)
        self.assertEqual(view['cron_titles'], [None])
        self.assertEqual(len(view['rows']), 1)
        self.work.side_effect = None
        self.sql(path, "UPDATE executions SET status='completed'")
        view = self.sample(4)
        self.assertEqual(view['other_cron'], 0)
        self.assertEqual(view['cron'], [1])

    def test_unconfirmed_cron_never_establishes_idle(self):
        path = self.cron()
        for change in ["started_at='2027-01-15T00:00:00'", "started_at='2099-01-01T00:00:00Z'",
                       "progress_at='bad'", 'handoff_pending=1', 'finished_at=started_at',
                       'process_started_at=456', 'process_started_at=NULL']:
            with self.subTest(change=change):
                self.sql(path, f'UPDATE executions SET {change}')
                view = self.sample(0)
                self.assertEqual(view['state'], 'unknown')
                self.assertEqual(view['cron'], [0])
                self.sql(path, '''UPDATE executions SET started_at=claimed_at, progress_at=NULL,
                                   handoff_pending=0,finished_at=NULL,process_started_at=123''')
        self.assertEqual(self.sample(7199)['state'], 'busy')
        self.assertEqual(self.sample(7200)['state'], 'unknown')
        stamp = datetime.fromtimestamp(self.start+7200, timezone.utc).isoformat()
        self.sql(path, f"UPDATE executions SET progress_at='{stamp}'")
        self.assertEqual(self.sample(7202)['rows'], [['cron', 7202]])
        self.proc.return_value = b'42 (worker) Z '+b'0 '*18+b'123'
        self.assertEqual(self.sample(7204)['state'], 'unknown')
        self.proc.side_effect = FileNotFoundError
        self.assertEqual(self.sample(7206)['state'], 'unknown')
        self.sql(path, "UPDATE executions SET status='claimed',started_at=NULL")
        self.assertEqual(self.sample(7208)['state'], 'idle')
        path.write_bytes(b'corrupt')
        self.assertEqual(self.sample(7210)['state'], 'unknown')

    def test_confirmed_idle_and_busy(self):
        for i in range(0, 62, 2):
            self.assertEqual(self.sample(i)['mode'], 'C')
        self.work.return_value = (1, [])
        self.assertEqual(self.sample(62)['rows'], [['gateway', None]])
        self.assertEqual(self.sample(64)['mode'], 'A')
        self.work.side_effect = OSError
        self.assertEqual(self.sample(66)['state'], 'unknown')

    def test_frozen_gap_and_incomplete(self):
        self.assertEqual(self.sample(0, self.start)['mode'], 'C')
        self.assertEqual(self.sample(90, self.start)['state'], 'unknown')
        self.assertEqual(self.sample(90, self.start)['mode'], 'A')
        self.assertEqual(self.sample(100)['mode'], 'C')
        self.gateway['served_profiles'].append('extra')
        self.assertEqual(self.sample(102)['state'], 'unknown')
        self.gateway['served_profiles'].pop()
        folder = self.root/'kanban'/'boards'/'extra'
        folder.mkdir(parents=True)
        (folder/'kanban.db').touch()
        self.assertEqual(self.sample(104)['state'], 'unknown')

    def test_turn_privacy(self):
        self.sql(self.state, """
            INSERT INTO session_turn_leases VALUES('item',1799999990,1800000300);
            UPDATE sessions SET title='認証コード <b>token</b>';
        """)
        view = self.sample(0)
        self.assertEqual(view['rows'], [['turn', 10]])
        self.assertEqual(view['titles'], [None])
        self.cfg['show_titles'] = True
        self.reader = status.Collector(self.root, self.cfg)
        self.assertEqual(self.sample(2)['titles'], [base64.b64encode('認証コード <b>token</b>'.encode()).decode()])
        self.sql(self.state, "UPDATE sessions SET profile_name='other'")
        self.assertEqual(self.sample(3)['titles'], [None])
        self.sql(self.state, "UPDATE sessions SET profile_name='default'")
        self.sql(self.state, "UPDATE sessions SET source='slack',chat_type='channel',chat_id='room',session_key='agent:main:slack:channel:other'")
        self.assertEqual(self.sample(4)['titles'], [None])
        self.sql(self.state, "UPDATE sessions SET session_key='agent:main:slack:channel:room'")
        self.work.return_value = (1, [])
        self.assertIsNotNone(self.sample(6)['titles'][0])
        self.work.return_value = (2, [])
        self.assertEqual(self.sample(8)['titles'], [None])
        self.work.return_value = (1, [])
        self.sql(self.state, 'UPDATE sessions SET hidden=1')
        self.assertEqual(self.sample(10)['titles'], [None])
        self.assertEqual(self.sample(250)['state'], 'unknown')

    def test_duplicate_lease_and_gateway_do_not_multiply_turns(self):
        self.cfg['show_titles'] = True
        self.sql(self.state, '''
            INSERT INTO session_turn_leases VALUES('item',1799999990,1800000300);
            INSERT INTO session_turn_leases SELECT * FROM session_turn_leases;
        ''')
        self.work.return_value = (2, [])
        self.assertEqual(self.sample(0).get('work'), [[1, [['turn', 10, None]]]])
        self.work.return_value = (0, [])
        self.sql(self.state, 'INSERT INTO sessions SELECT * FROM sessions')
        self.assertEqual(self.sample(1)['work'], [[1, [['turn', 11, None]]]])

    def test_implicit_cron_name_is_never_used(self):
        self.cfg['show_titles'] = True
        self.sql(self.state, '''UPDATE sessions SET source=char(9)||'Cron';
            INSERT INTO session_turn_leases VALUES('item',1799999990,1800000300)''')
        self.assertEqual(self.sample(0)['work'], [[1, [['turn', 10, None]]]])

    def test_running_task_title_requires_current_run_and_owner(self):
        self.sql(self.board, '''
            ALTER TABLE tasks ADD COLUMN title TEXT;
            INSERT INTO tasks VALUES('private-task','default','running',7,1800000600,NULL,NULL,'庭の設計');
            INSERT INTO task_runs VALUES(7,'private-task','default','running',1799999990,NULL);
        ''')
        self.assertIsNone(self.sample(0)['work'][0][1][0][2])
        self.cfg['show_titles'] = True
        self.assertEqual(self.sample(2)['work'][0][1], [['task', 12, status.encode_title('庭の設計')]])
        self.sql(self.board, 'INSERT INTO task_runs SELECT * FROM task_runs')
        self.assertNotIn(status.encode_title('庭の設計'), json.dumps(self.sample(3)))
        self.sql(self.board, 'DELETE FROM task_runs WHERE rowid=2')
        for change in ["profile='other'", "profile='default',task_id='different'", "task_id='private-task',id=8"]:
            self.sql(self.board, 'UPDATE task_runs SET '+change)
            view = self.sample(4)
            self.assertEqual(view['state'], 'unknown')
            self.assertNotIn(status.encode_title('庭の設計'), json.dumps(view))

    def test_activity(self):
        self.sql(self.board, '''
            INSERT INTO tasks VALUES('work','default','running',1,1800000600,NULL,NULL);
            INSERT INTO task_runs VALUES(1,'work','default','running',1799999990,NULL);
            INSERT INTO task_events VALUES('work',1,'claimed',1799999990);
            INSERT INTO tasks(id,status) VALUES('next','ready');
        ''')
        view = self.sample(0)
        self.assertEqual(view['rows'], [['task', 10]])
        self.assertEqual(view['waiting'], 1)
        self.sql(self.board, '''
            UPDATE tasks SET status='done',completed_at=1800000001 WHERE id='work';
            UPDATE task_runs SET status='done',ended_at=1800000001;
            INSERT INTO task_events VALUES('work',1,'completed',1800000001);
        ''')
        view = self.sample(2)
        self.assertEqual(view['today'], 1)
        self.assertEqual(view['events'][0], [1800000001, 0, 'completed'])
        self.assertEqual(view['notice'], 1800000001)
        self.assertIsNone(self.sample(4)['notice'])

    def test_physical_history(self):
        def counters(rx, tx):
            self.dev.write_text(f'eth0: {rx} 0 0 0 0 0 0 0 {tx} 0 0 0 0 0 0 0\nlo: 999\n')
        counters(10, 20)
        self.assertEqual(self.sample(0)['history'][0][-2:], [None, None])
        counters(140, 70)
        self.assertEqual(self.sample(2)['history'][-1][1:], [12, 32, 65, 25])
        counters(0, 10)
        self.assertEqual(self.sample(4)['history'][-1][-2:], [None, None])
        self.assertEqual(len(self.sample(10)['history']), 1)

    def test_title_limits(self):
        for title in ['', ' padded', 'line\nbreak', '\u202eabc', '\u200d', '日'*257]:
            self.assertIsNone(status.encode_title(title), title)
        self.assertEqual(base64.b64decode(status.encode_title('日'*49+' token')).decode(), '日'*48)

    def test_other_profile_kanban_event_resolution(self):
        home = self.root/'profiles'/'extra'
        home.mkdir(parents=True)
        self.sql(home/'state.db', 'CREATE TABLE session_turn_leases(acquired_at, expires_at)')
        self.cfg['other_profiles'] = ['extra']
        self.gateway['served_profiles'].append('extra')
        self.reader = status.Collector(self.root, self.cfg)
        self.sql(self.board, '''
            INSERT INTO tasks VALUES('t-extra','default','done',1,NULL,NULL,1800000001);
            INSERT INTO task_runs VALUES(1,'t-extra','extra','done',1799999990,1800000001);
            INSERT INTO task_events VALUES('t-extra',1,'claimed',1799999990);
            INSERT INTO task_events VALUES('t-extra',1,'completed',1800000001);
        ''')
        view = self.sample(2)
        self.assertEqual(view['events'], [[1800000001, -1, 'completed'], [1799999990, -1, 'claimed']])
        self.assertNotIn('extra', json.dumps(view))
        self.cfg['activity_aliases'] = {'extra': 'Helper'}
        self.reader = status.Collector(self.root, self.cfg)
        view = self.sample(4)
        self.assertEqual(view['events'], [[1800000001, 'Helper', 'completed'], [1799999990, 'Helper', 'claimed']])
        self.assertNotIn('extra', json.dumps(view))

    def test_cron_history_in_recent_activity(self):
        path = self.root/'cron'/'executions.db'
        path.parent.mkdir()
        self.sql(path, '''
            CREATE TABLE executions(job_id TEXT, status TEXT, pid INTEGER, process_started_at INTEGER,
                claimed_at TEXT, started_at TEXT, progress_at TEXT, finished_at TEXT, handoff_pending INTEGER);
            INSERT INTO executions VALUES('job-ok','completed',42,123,
                '2027-01-15T16:59:50+09:00','2027-01-15T16:59:55+09:00',NULL,'2027-01-15T17:00:01+09:00',0);
        ''')
        view = self.sample(2)
        self.assertEqual(view['events'], [
            [1800000001, 0, 'cron_completed'],
            [1799999995, 0, 'cron_started'],
        ])
        self.assertNotIn('job-ok', json.dumps(view))

    def test_terminal_history_does_not_wake_ambient(self):
        for offset in range(0, 62, 2):
            view = self.sample(offset)
        self.assertEqual(view['mode'], 'C')
        path = self.cron()
        self.sql(path, "UPDATE executions SET status='failed',finished_at='2027-01-15T08:01:01Z'")
        view = self.sample(62)
        self.assertEqual(view['events'][0], [1800000061, 0, 'cron_failed'])
        self.assertEqual((view['mode'], view['notice'], view['today']), ('C', None, 0))

    def test_invalid_history_preserves_live_work(self):
        path = self.cron()
        self.sql(path, '''
            INSERT INTO executions(job_id,status,started_at,finished_at,handoff_pending) VALUES
                ('plan','claimed',NULL,NULL,0), ('bad','completed','bad','2027-01-15T08:00:01Z',0),
                ('future','completed','2027-01-15T08:01:00Z',NULL,0),
                ('naive','failed',NULL,'2027-01-15T08:00:01',0),
                ('old','completed','2027-01-14T08:00:00Z','2027-01-14T08:00:01Z',0),
                ('pending','failed',NULL,'2027-01-15T08:00:01Z',1);
        ''')
        self.assertEqual(self.sample(2)['events'], [[1800000000, 0, 'cron_started']])
        self.sql(path, """INSERT INTO executions(job_id,status,started_at,handoff_pending)
                          VALUES(CAST(x'ff' AS TEXT),'completed','2027-01-15T08:00:01Z',0)""")
        view = self.sample(4)
        self.assertEqual((view['state'], view['rows'], view['cron']), ('busy', [['cron', 4]], [1]))

    def test_simultaneous_tasks_and_jobs(self):
        path = self.cron()
        self.sql(path, '''
            UPDATE executions SET status='completed',finished_at='2027-01-15T17:00:00.123456+09:00';
            INSERT INTO executions(job_id,status,finished_at,handoff_pending)
                VALUES('second','failed','2027-01-15T08:00:00.123455Z',0);
        ''')
        self.sql(self.board, '''
            ALTER TABLE tasks ADD COLUMN title;
            INSERT INTO tasks(id,assignee,status,title) VALUES('b','default','ready','Beta'),('a','default','ready','Alpha');
            INSERT INTO task_runs VALUES(2,'a','default','done',1799999999,1800000001);
            INSERT INTO task_events VALUES('b',2,'claimed',1800000000.123456),('a',2,'claimed',1800000000.123456);
        ''')
        self.cfg['cron_names'] = {'default': {'private-id': 'First', 'second': 'Second'}}
        self.assertEqual(self.sample(2)['events'], [[self.start, 0, 'cron_completed'],
                         [self.start, 0, 'claimed'], [self.start, None, 'claimed']])
        self.cfg['show_titles'] = True
        view = self.sample(4)
        self.assertEqual([base64.b64decode(e[3]) for e in view['events']], [b'First', b'Alpha', b'Beta'])
        self.sql(path, "UPDATE executions SET finished_at='2027-01-15T08:00:00.123456Z'")
        self.assertEqual([base64.b64decode(e[3]) for e in self.sample(6)['events']],
                         [b'First', b'Second', b'Alpha'])
        self.sql(self.board, "UPDATE tasks SET title=CAST(x'ff' AS TEXT)")
        self.cfg['cron_names'] = {'default': {'private-id': 'bad\nname'}}
        view = self.sample(8)
        self.assertEqual(view['waiting'], 2)
        self.assertEqual(view['events'], [[self.start, 0, 'cron_completed'],
                         [self.start, 0, 'cron_failed'], [self.start, 0, 'claimed']])

    _UNSET = object()

    def manual_board(self, *, path=None, task_id='private-manual-task', assignee='default', profile='default',
                     started_at=_UNSET, created_at=_UNSET, task_expires=_UNSET, run_expires=_UNSET,
                     beat=None, task_lock='manual:default', run_lock='manual:default',
                     task_pid=None, run_pid=None, goal_mode=0, workflow=None, scheduled=None,
                     title='手動確認', drop_task_cols=(), drop_run_cols=()):
        started_at = self.start if started_at is self._UNSET else started_at
        task_expires = self.start + 900 if task_expires is self._UNSET else task_expires
        run_expires = task_expires if run_expires is self._UNSET else run_expires
        if created_at is self._UNSET:
            anchors = [v for v in (started_at, task_expires) if type(v) in (int, float) and v > 3600]
            created_at = (min(anchors) if anchors else self.start) - 3600
        task_defs = [
            ('id', 'TEXT', task_id),
            ('assignee', 'TEXT', assignee),
            ('status', 'TEXT', 'running'),
            ('current_run_id', 'INTEGER', 1),
            ('claim_expires', 'INTEGER', task_expires),
            ('last_heartbeat_at', 'INTEGER', beat),
            ('completed_at', 'INTEGER', None),
            ('created_at', 'INTEGER', created_at),
            ('title', 'TEXT', title),
            ('claim_lock', 'TEXT', task_lock),
            ('worker_pid', 'INTEGER', task_pid),
            ('goal_mode', 'INTEGER', goal_mode),
            ('workflow_template_id', 'TEXT', workflow),
            ('scheduled_until', 'INTEGER', scheduled),
        ]
        run_defs = [
            ('id', 'INTEGER', 1),
            ('task_id', 'TEXT', task_id),
            ('profile', 'TEXT', profile),
            ('status', 'TEXT', 'running'),
            ('started_at', 'INTEGER', started_at),
            ('ended_at', 'INTEGER', None),
            ('claim_lock', 'TEXT', run_lock),
            ('claim_expires', 'INTEGER', run_expires),
            ('worker_pid', 'INTEGER', run_pid),
        ]
        task_defs = [d for d in task_defs if d[0] not in drop_task_cols]
        run_defs = [d for d in run_defs if d[0] not in drop_run_cols]
        target = self.board if path is None else path
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.unlink()
        db = sqlite3.connect(target)
        try:
            db.execute(f"CREATE TABLE tasks({','.join(f'{n} {t}' for n, t, _ in task_defs)})")
            db.execute(f"CREATE TABLE task_runs({','.join(f'{n} {t}' for n, t, _ in run_defs)})")
            db.execute('CREATE TABLE task_events(task_id TEXT, run_id INTEGER, kind TEXT, created_at INTEGER)')
            db.execute(f"INSERT INTO tasks VALUES({','.join('?' for _ in task_defs)})", [v for _, _, v in task_defs])
            db.execute(f"INSERT INTO task_runs VALUES({','.join('?' for _ in run_defs)})", [v for _, _, v in run_defs])
            db.commit()
        finally:
            db.close()

    def test_manual_claim_age_454_ttl_446_without_heartbeat(self):
        self.manual_board()
        view = self.sample(454)
        self.assertEqual(view['state'], 'busy')
        self.assertEqual(view['mode'], 'A')
        self.assertEqual(view['rows'], [['task', 454]])
        self.assertEqual(view['work'], [[1, [['task', 454, None]]]])
        self.assertNotRegex(json.dumps(view), 'private-manual-task|manual:default|手動確認')
        self.cfg['show_titles'] = True
        titled = self.sample(455)
        self.assertEqual(titled['state'], 'busy')
        self.assertEqual(titled['rows'], [['task', 455]])
        self.assertEqual(titled['work'], [[1, [['task', 455, status.encode_title('手動確認')]]]])
        self.assertNotRegex(json.dumps(titled), 'private-manual-task|manual:default')

    def test_manual_claim_expiry_boundaries_and_false_idle_protection(self):
        self.manual_board()
        for offset in (180, 181, 454, 899):
            with self.subTest(offset=offset):
                view = self.sample(offset)
                self.assertEqual(view['state'], 'busy')
                self.assertEqual(view['mode'], 'A')
                self.assertEqual(view['rows'], [['task', offset]])
        for offset in range(900, 962, 2):
            with self.subTest(idle_offset=offset):
                view = self.sample(offset)
                self.assertEqual(view['state'], 'idle')
                self.assertEqual(view['mode'], 'C')
                self.assertEqual(view['rows'], [['idle', None]])
                self.assertEqual(view['work'], [[0, []]])
                self.assertEqual(view['today'], 0)
                self.assertIsNone(view['notice'])
        for case, kwargs in [
            ('ttl_above_limit', dict(task_expires=self.start + 454 + 902, run_expires=self.start + 454 + 902)),
            ('future_start', dict(started_at=self.start + 455)),
            ('created_after_start', dict(created_at=self.start + 1)),
            ('null_created_at', dict(created_at=None)),
            ('heartbeat_before_start', dict(beat=self.start - 1)),
            ('heartbeat_in_future', dict(beat=self.start + 455)),
            ('bad_heartbeat_type', dict(beat='not-a-timestamp')),
        ]:
            with self.subTest(case=case):
                self.reader = status.Collector(self.root, self.cfg)
                self.manual_board(**kwargs)
                view = self.sample(454)
                self.assertEqual(view['state'], 'unknown')
                self.assertEqual(view['rows'], [None])

    def test_manual_claim_rejects_wrong_owner_equal_locks(self):
        self.manual_board(assignee='default', profile='default',
                          task_lock='manual:private-owner', run_lock='manual:private-owner',
                          beat=None, task_expires=self.start + 900, run_expires=self.start + 900)
        view = self.sample(454)
        self.assertEqual(view['state'], 'unknown')
        self.assertEqual(view['mode'], 'A')
        self.assertEqual(view['rows'], [None])
        self.assertEqual(view['work'], [[0, []]])
        self.assertNotRegex(json.dumps(view), 'private-manual-task|private-owner|manual:|手動確認')

    def test_manual_claim_rejects_invalid_identity_worker_and_flags(self):
        cases = [
            ('prefix_only', dict(task_lock='manual:', run_lock='manual:')),
            ('empty_assignee_profile', dict(assignee='', profile='', task_lock='manual:', run_lock='manual:')),
            ('whitespace_owner', dict(assignee='   ', profile='   ', task_lock='manual:   ', run_lock='manual:   ')),
            ('leading_space_owner', dict(assignee=' default', profile=' default',
                                         task_lock='manual: default', run_lock='manual: default')),
            ('trailing_space_owner', dict(assignee='default ', profile='default ',
                                          task_lock='manual:default ', run_lock='manual:default ')),
            ('newline_owner', dict(assignee='default\n', profile='default\n',
                                   task_lock='manual:default\n', run_lock='manual:default\n')),
            ('nul_owner', dict(assignee='default\x00', profile='default\x00',
                               task_lock='manual:default\x00', run_lock='manual:default\x00')),
            ('bidi_owner', dict(assignee='default\u202e', profile='default\u202e',
                                task_lock='manual:default\u202e', run_lock='manual:default\u202e')),
            ('uppercase_prefix', dict(task_lock='MANUAL:default', run_lock='MANUAL:default')),
            ('worker_prefix', dict(task_lock='worker:default', run_lock='worker:default')),
            ('null_locks', dict(task_lock=None, run_lock=None)),
            ('blob_locks', dict(task_lock=b'manual:default', run_lock=b'manual:default')),
            ('mismatched_run_lock', dict(task_lock='manual:default', run_lock='manual:other')),
            ('mismatched_task_lock', dict(task_lock='manual:other', run_lock='manual:default')),
            ('missing_run_lock', dict(task_lock='manual:default', run_lock=None)),
            ('missing_task_lock', dict(task_lock=None, run_lock='manual:default')),
            ('assignee_profile_mismatch', dict(assignee='default', profile='other',
                                               task_lock='manual:other', run_lock='manual:other')),
            ('task_worker_pid_positive', dict(task_pid=4242)),
            ('task_worker_pid_zero', dict(task_pid=0)),
            ('run_worker_pid_positive', dict(run_pid=4242)),
            ('run_worker_pid_zero', dict(run_pid=0)),
            ('both_worker_pid', dict(task_pid=4242, run_pid=4242)),
            ('mismatched_run_expiry', dict(run_expires=self.start + 899)),
            ('null_run_expiry', dict(run_expires=None)),
            ('text_run_expiry', dict(run_expires='not-an-expiry')),
            ('blob_run_expiry', dict(run_expires=b'1800000900')),
            ('goal_mode_one', dict(goal_mode=1)),
            ('goal_mode_negative', dict(goal_mode=-1)),
            ('goal_mode_null', dict(goal_mode=None)),
            ('goal_mode_text', dict(goal_mode='false')),
            ('goal_mode_float', dict(goal_mode=0.5)),
            ('goal_mode_blob', dict(goal_mode=b'0')),
            ('workflow_template_set', dict(workflow='tpl-1')),
            ('workflow_template_empty_str', dict(workflow='')),
            ('scheduled_until_set', dict(scheduled=self.start + 1200)),
            ('scheduled_until_zero', dict(scheduled=0)),
        ]
        for case, kwargs in cases:
            with self.subTest(case=case):
                self.reader = status.Collector(self.root, self.cfg)
                self.manual_board(**kwargs)
                view = self.sample(454)
                self.assertEqual(view['state'], 'unknown')
                self.assertEqual(view['mode'], 'A')
                self.assertEqual(view['rows'], [None])
                self.assertEqual(view['work'], [[0, []]])

    def test_manual_claim_ordinary_and_legacy_schemas_have_no_exemption(self):
        # Ordinary fresh task with worker metadata still works under 180s.
        self.manual_board(task_lock='worker:abc', run_lock='worker:abc', task_pid=4242, run_pid=4242,
                          goal_mode=1, workflow='wf-1', scheduled=self.start + 600)
        fresh = self.sample(10)
        self.assertEqual(fresh['state'], 'busy')
        self.assertEqual(fresh['rows'], [['task', 10]])
        # Same ordinary task becomes unknown once stale (>180s) without heartbeat.
        stale = self.sample(454)
        self.assertEqual(stale['state'], 'unknown')
        self.assertEqual(stale['rows'], [None])
        # Minimal legacy schema (no manual columns at all) gets no exemption.
        self.reader = status.Collector(self.root, self.cfg)
        self.manual_board(
            drop_task_cols=('created_at', 'title', 'claim_lock', 'worker_pid', 'goal_mode',
                            'workflow_template_id', 'scheduled_until'),
            drop_run_cols=('claim_lock', 'claim_expires', 'worker_pid'),
        )
        self.assertEqual(self.sample(10)['state'], 'busy')
        self.assertEqual(self.sample(454)['state'], 'unknown')
        # Omitting any single manual column falls back to ordinary with no exemption.
        for col in ('claim_lock', 'worker_pid', 'goal_mode', 'workflow_template_id', 'scheduled_until'):
            with self.subTest(missing_task_col=col):
                self.reader = status.Collector(self.root, self.cfg)
                self.manual_board(drop_task_cols=(col,))
                self.assertEqual(self.sample(454)['state'], 'unknown')
        for col in ('claim_lock', 'claim_expires', 'worker_pid'):
            with self.subTest(missing_run_col=col):
                self.reader = status.Collector(self.root, self.cfg)
                self.manual_board(drop_run_cols=(col,))
                self.assertEqual(self.sample(454)['state'], 'unknown')

    def test_manual_claim_completion_and_recovery(self):
        self.manual_board()
        active = self.sample(454)
        self.assertEqual(active['state'], 'busy')
        self.assertEqual(active['rows'], [['task', 454]])
        self.assertNotRegex(json.dumps(active), 'private-manual-task|manual:default')
        token = active['work_keys'][0][0]
        # Exact expiry excludes the claim without false completion and enters Ambient immediately.
        expired = self.sample(900)
        self.assertEqual(expired['state'], 'idle')
        self.assertEqual(expired['mode'], 'C')
        self.assertEqual(expired['rows'], [['idle', None]])
        self.assertEqual(expired['work'], [[0, []]])
        self.assertEqual(expired['today'], 0)
        self.assertIsNone(expired['notice'])
        self.assertNotIn(token, json.dumps(expired))
        # Re-claim with a new manual run recovers cleanly using the new run's started_at.
        self.sql(self.board, f'''
            UPDATE task_runs SET status='failed',ended_at={self.start+901} WHERE id=1;
            INSERT INTO task_runs(id,task_id,profile,status,started_at,ended_at,claim_lock,claim_expires,worker_pid)
                VALUES(2,'private-manual-task','default','running',{self.start+901},NULL,
                       'manual:default',{self.start+1801},NULL);
            UPDATE tasks SET current_run_id=2,claim_expires={self.start+1801} WHERE id='private-manual-task';
        ''')
        reclaimed = self.sample(1100)
        self.assertEqual(reclaimed['state'], 'busy')
        self.assertEqual(reclaimed['rows'], [['task', 199]])
        self.assertNotEqual(reclaimed['work_keys'][0][0], token)
        self.assertNotRegex(json.dumps(reclaimed), 'private-manual-task|manual:default')
        # Completion recovers cleanly to idle with today count, event, and notice.
        self.sql(self.board, f'''
            UPDATE tasks SET status='done',completed_at={self.start+1101} WHERE id='private-manual-task';
            UPDATE task_runs SET status='done',ended_at={self.start+1101} WHERE id=2;
            INSERT INTO task_events VALUES('private-manual-task',2,'completed',{self.start+1101});
        ''')
        done = self.sample(1102)
        self.assertEqual(done['state'], 'idle')
        self.assertEqual(done['rows'], [['idle', None]])
        self.assertEqual(done['today'], 1)
        self.assertEqual(done['notice'], self.start + 1101)
        self.assertEqual(done['events'][0], [self.start + 1101, 0, 'completed'])

    def test_expired_claim_excluded_alongside_healthy_work_same_and_cross_board(self):
        self.cfg.update(agents={'default': 'Leaf', 'art': 'Sun'}, boards=['personal'], show_titles=True)
        self.gateway['served_profiles'] = ['default', 'art']
        art_home = self.root/'profiles'/'art'
        art_home.mkdir(parents=True)
        self.sql(art_home/'state.db', 'CREATE TABLE session_turn_leases(acquired_at, expires_at)')
        self.reader = status.Collector(self.root, self.cfg)
        # Root board: healthy manual task + coherent manual claim expired >3h + ready + done today.
        self.manual_board(task_id='private-expired-same', assignee='art', profile='art',
                          started_at=self.start - 11705, task_expires=self.start - 10805,
                          task_lock='manual:art', run_lock='manual:art', title='期限切れ手動作業')
        self.sql(self.board, f'''
            INSERT INTO tasks VALUES('private-healthy','default','running',2,{self.start+900},NULL,NULL,
                {self.start-3600},'設計レビュー','manual:default',NULL,0,NULL,NULL);
            INSERT INTO task_runs VALUES(2,'private-healthy','default','running',{self.start},NULL,
                'manual:default',{self.start+900},NULL);
            INSERT INTO tasks(id,status) VALUES('private-ready-root','ready');
            INSERT INTO tasks(id,status,completed_at) VALUES('private-done-root','done',{self.start+10});
        ''')
        # Secondary board: coherent manual claim expired >3h + exact-equality expired claim + ready + done today.
        personal = self.root/'kanban'/'boards'/'personal'/'kanban.db'
        self.manual_board(path=personal, task_id='private-expired-cross', assignee='art', profile='art',
                          started_at=self.start - 12900, task_expires=self.start - 12000,
                          task_lock='manual:art', run_lock='manual:art', title='別ボード期限切れ')
        self.sql(personal, f'''
            INSERT INTO tasks VALUES('private-expired-eq','art','running',2,{self.start+454},NULL,NULL,
                {self.start-500},'ちょうど期限切れ','manual:art',NULL,0,NULL,NULL);
            INSERT INTO task_runs VALUES(2,'private-expired-eq','art','running',{self.start-446},NULL,
                'manual:art',{self.start+454},NULL);
            INSERT INTO tasks(id,status) VALUES('private-ready-personal','ready');
            INSERT INTO tasks(id,status,completed_at) VALUES('private-done-personal','done',{self.start+20});
        ''')
        view = self.sample(454)
        self.assertEqual(view['state'], 'busy')
        self.assertEqual(view['mode'], 'A')
        self.assertEqual(view['rows'], [['task', 454], ['idle', None]])
        self.assertEqual(view['work'], [[1, [['task', 454, status.encode_title('設計レビュー')]]], [0, []]])
        self.assertEqual(view['today'], 2)
        self.assertEqual(view['waiting'], 2)
        self.assertIsNone(view['notice'])
        dumped = json.dumps(view)
        self.assertNotRegex(dumped, 'private-|manual:|期限切れ手動作業|別ボード期限切れ|ちょうど期限切れ')
        self.assertNotIn(status.encode_title('期限切れ手動作業'), dumped)
        self.assertNotIn(status.encode_title('別ボード期限切れ'), dumped)
        self.assertNotIn(status.encode_title('ちょうど期限切れ'), dumped)
        # Coherently expired ordinary claim on secondary board also does not poison healthy work.
        self.sql(personal, f'''
            INSERT INTO tasks VALUES('private-expired-ord','art','running',3,{self.start-10800},{self.start-11000},
                NULL,{self.start-12000},'期限切れ通常','worker:abc',4242,1,'wf-1',{self.start-10000});
            INSERT INTO task_runs VALUES(3,'private-expired-ord','art','running',{self.start-11700},NULL,
                'worker:abc',{self.start-10800},4242);
        ''')
        view2 = self.sample(456)
        self.assertEqual(view2['state'], 'busy')
        self.assertEqual(view2['rows'], [['task', 456], ['idle', None]])
        self.assertEqual(view2['work'], [[1, [['task', 456, status.encode_title('設計レビュー')]]], [0, []]])
        self.assertEqual(view2['today'], 2)
        self.assertEqual(view2['waiting'], 2)

    def test_expired_claim_only_enters_normal_idle_and_ambient_grace(self):
        self.cfg.update(boards=['personal'], show_titles=True)
        self.reader = status.Collector(self.root, self.cfg)
        self.manual_board(task_id='private-expired-root', started_at=self.start - 11705,
                          task_expires=self.start - 10805, title='期限切れルート')
        personal = self.root/'kanban'/'boards'/'personal'/'kanban.db'
        self.manual_board(path=personal, task_id='private-expired-personal', started_at=self.start - 900,
                          created_at=self.start - 900, task_expires=self.start, title='ちょうど期限切れ')
        for offset in range(0, 62, 2):
            with self.subTest(offset=offset):
                view = self.sample(offset)
                self.assertEqual(view['state'], 'idle')
                self.assertEqual(view['mode'], 'C')
                self.assertEqual(view['rows'], [['idle', None]])
                self.assertEqual(view['work'], [[0, []]])
                self.assertEqual(view['today'], 0)
                self.assertIsNone(view['notice'])
                self.assertNotRegex(json.dumps(view), 'private-|manual:')
        # Missing/corrupt secondary board alongside expired root claim still reports unknown.
        personal.write_bytes(b'corrupt')
        broken = self.sample(62)
        self.assertEqual(broken['state'], 'unknown')
        self.assertEqual(broken['mode'], 'A')
        # Supported absent legacy created_at column preserves expired-claim exclusion.
        for case, drop_task, drop_run in [
            ('absent_created_at_only', ('created_at',), ()),
            ('minimal_legacy_schema',
             ('created_at', 'title', 'claim_lock', 'worker_pid', 'goal_mode',
              'workflow_template_id', 'scheduled_until'),
             ('claim_lock', 'claim_expires', 'worker_pid')),
        ]:
            with self.subTest(case=case):
                self.reader = status.Collector(self.root, self.cfg)
                self.manual_board(task_id='private-legacy-root', started_at=self.start - 11705,
                                  task_expires=self.start - 10805, drop_task_cols=drop_task,
                                  drop_run_cols=drop_run)
                self.manual_board(path=personal, task_id='private-legacy-personal',
                                  started_at=self.start - 900, task_expires=self.start,
                                  drop_task_cols=drop_task, drop_run_cols=drop_run)
                legacy = self.sample(0)
                self.assertEqual(legacy['state'], 'idle')
                self.assertEqual(legacy['mode'], 'C')
                self.assertEqual(legacy['rows'], [['idle', None]])
                self.assertEqual(legacy['today'], 0)

    def test_expired_claim_transition_expiry_and_renewal_recovery(self):
        self.cfg['show_titles'] = True
        self.manual_board(title='手動確認')
        active = self.sample(898)
        self.assertEqual(active['state'], 'busy')
        self.assertEqual(active['mode'], 'A')
        self.assertEqual(active['work'], [[1, [['task', 898, status.encode_title('手動確認')]]]])
        token1 = active['work_keys'][0][0]
        # Transition through exact equality immediately and continuously into Ambient.
        for offset in range(900, 962, 2):
            view = self.sample(offset)
            self.assertEqual((view['state'], view['mode'], view['today']), ('idle', 'C', 0))
            self.assertNotIn(token1, json.dumps(view))
        # In-place lease renewal recovers to busy with a fresh private work token.
        self.sql(self.board, f'''
            UPDATE tasks SET claim_expires={self.start+1860} WHERE id='private-manual-task';
            UPDATE task_runs SET claim_expires={self.start+1860} WHERE id=1;
        ''')
        renewed = self.sample(962)
        self.assertEqual(renewed['state'], 'busy')
        self.assertEqual(renewed['mode'], 'A')
        self.assertEqual(renewed['work'], [[1, [['task', 962, status.encode_title('手動確認')]]]])
        token2 = renewed['work_keys'][0][0]
        self.assertNotEqual(token2, token1)
        self.assertNotRegex(json.dumps(renewed), 'private-manual-task|manual:default')
        # Expire again at exact equality, then recover via a new run.
        expired_again = self.sample(1860)
        self.assertEqual((expired_again['state'], expired_again['mode'], expired_again['today']), ('idle', 'C', 0))
        self.sql(self.board, f'''
            UPDATE task_runs SET status='failed',ended_at={self.start+1861} WHERE id=1;
            INSERT INTO task_runs(id,task_id,profile,status,started_at,ended_at,claim_lock,claim_expires,worker_pid)
                VALUES(2,'private-manual-task','default','running',{self.start+1861},NULL,
                       'manual:default',{self.start+2761},NULL);
            UPDATE tasks SET current_run_id=2,claim_expires={self.start+2761} WHERE id='private-manual-task';
        ''')
        reclaimed = self.sample(2060)
        self.assertEqual(reclaimed['state'], 'busy')
        self.assertEqual(reclaimed['mode'], 'A')
        self.assertEqual(reclaimed['work'], [[1, [['task', 199, status.encode_title('手動確認')]]]])
        self.assertTrue(reclaimed['work_keys'][0][0] not in {token1, token2})
        self.assertNotRegex(json.dumps(reclaimed), 'private-manual-task|manual:default')
        # Renewing a long-lived (>3h) claim stays busy with no new lifetime cap.
        self.reader = status.Collector(self.root, self.cfg)
        self.manual_board(started_at=self.start - 11705, task_expires=self.start + 900, title='長期更新')
        long_renewed = self.sample(454)
        self.assertEqual(long_renewed['state'], 'busy')
        self.assertEqual(long_renewed['mode'], 'A')
        self.assertEqual(long_renewed['work'], [[1, [['task', 12159, status.encode_title('長期更新')]]]])
        self.assertNotRegex(json.dumps(long_renewed), 'private-manual-task|manual:default')

    def test_expired_claim_rejects_incoherent_and_invalid_timestamps(self):
        exp = self.start - 10805
        st = self.start - 11705
        cases = [
            ('mismatched_owner', dict(assignee='default', profile='other',
                                      task_lock='manual:other', run_lock='manual:other')),
            ('empty_owner', dict(assignee='', profile='', task_lock='manual:', run_lock='manual:')),
            ('padded_owner', dict(assignee='default ', profile='default ',
                                  task_lock='manual:default ', run_lock='manual:default ')),
            ('mismatched_locks', dict(task_lock='manual:default', run_lock='manual:other')),
            ('wrong_owner_equal_manual_locks', dict(task_lock='manual:other', run_lock='manual:other')),
            ('uppercase_manual_locks', dict(task_lock='MANUAL:default', run_lock='MANUAL:default')),
            ('null_locks', dict(task_lock=None, run_lock=None)),
            ('mismatched_worker_locks', dict(task_lock='worker:a', run_lock='worker:b', task_pid=42, run_pid=42)),
            ('mismatched_worker_pid', dict(task_lock='worker:a', run_lock='worker:a', task_pid=42, run_pid=99)),
            ('zero_worker_pid', dict(task_lock='worker:a', run_lock='worker:a', task_pid=0, run_pid=0)),
            ('manual_with_worker_pid', dict(task_pid=42, run_pid=42)),
            ('manual_with_goal_mode', dict(goal_mode=1)),
            ('mismatched_run_expiry_both_expired', dict(task_expires=exp, run_expires=exp - 1)),
            ('null_run_expiry', dict(task_expires=exp, run_expires=None)),
            ('expiry_equals_start', dict(started_at=exp, task_expires=exp, run_expires=exp)),
            ('expiry_before_start', dict(started_at=exp + 10, task_expires=exp, run_expires=exp)),
            ('future_start_with_expired_value', dict(started_at=self.start + 10, task_expires=exp, run_expires=exp)),
            ('created_after_start_and_expiry_with_expired_value', dict(created_at=self.start - 3600)),
            ('created_after_start_before_expiry_with_expired_value', dict(created_at=st + 1)),
            ('future_created_at_with_expired_value', dict(created_at=self.start + 10)),
            ('null_created_at_with_expired_value', dict(created_at=None)),
            ('zero_created_at_with_expired_value', dict(created_at=0)),
            ('bad_created_at_type_with_expired_value', dict(created_at='bad')),
            ('ordinary_created_after_start_with_expired_value',
             dict(task_lock='worker:abc', run_lock='worker:abc', task_pid=4242, run_pid=4242,
                  beat=st + 100, created_at=self.start - 3600)),
            ('beat_before_start_with_expired_value', dict(started_at=st, task_expires=exp, run_expires=exp, beat=st - 1)),
            ('beat_after_expiry_with_expired_value', dict(started_at=st, task_expires=exp, run_expires=exp, beat=exp + 1)),
            ('future_beat_with_expired_value', dict(started_at=st, task_expires=exp, run_expires=exp, beat=self.start + 5)),
            ('bad_beat_type_with_expired_value', dict(started_at=st, task_expires=exp, run_expires=exp, beat='bad')),
            ('null_start_with_expired_value', dict(started_at=None, task_expires=exp, run_expires=exp)),
            ('bad_start_type_with_expired_value', dict(started_at='bad', task_expires=exp, run_expires=exp)),
            ('null_expiry', dict(started_at=st, task_expires=None, run_expires=None)),
            ('zero_expiry', dict(started_at=st, task_expires=0, run_expires=0)),
            ('bad_expiry_type', dict(started_at=st, task_expires='bad', run_expires='bad')),
            ('partial_lock_schema', dict(started_at=st, task_expires=exp, run_expires=exp, drop_run_cols=('claim_lock',))),
        ]
        for case, kwargs in cases:
            with self.subTest(case=case):
                self.reader = status.Collector(self.root, self.cfg)
                params = dict(started_at=st, task_expires=exp, run_expires=exp)
                params.update(kwargs)
                self.manual_board(**params)
                view = self.sample(0)
                self.assertEqual(view['state'], 'unknown')
                self.assertEqual(view['mode'], 'A')
                self.assertEqual(view['rows'], [None])
                self.assertNotRegex(json.dumps(view), 'private-manual-task|manual:')
        # Mismatched current_run_id and orphan running run with expired values stay unknown.
        for case, sql in [
            ('mismatched_current_run', "UPDATE tasks SET current_run_id=99 WHERE id='private-manual-task'"),
            ('ended_run_still_running_task', f"UPDATE task_runs SET ended_at={exp} WHERE id=1"),
            ('orphan_running_run', f'''INSERT INTO task_runs(id,task_id,profile,status,started_at,ended_at,
                claim_lock,claim_expires,worker_pid) VALUES(2,'other-task','default','running',{st},NULL,
                'manual:default',{exp},NULL)'''),
        ]:
            with self.subTest(case=case):
                self.reader = status.Collector(self.root, self.cfg)
                self.manual_board(started_at=st, task_expires=exp, run_expires=exp)
                self.sql(self.board, sql)
                view = self.sample(0)
                self.assertEqual(view['state'], 'unknown')
                self.assertEqual(view['mode'], 'A')
        # Stale unexpired ordinary claim remains unknown.
        self.reader = status.Collector(self.root, self.cfg)
        self.manual_board(task_lock='worker:abc', run_lock='worker:abc', task_pid=4242, run_pid=4242,
                          goal_mode=1, workflow='wf-1', scheduled=self.start + 600)
        stale_ordinary = self.sample(454)
        self.assertEqual(stale_ordinary['state'], 'unknown')
        self.assertEqual(stale_ordinary['mode'], 'A')

    def test_expired_manual_claim_corroborated_late_heartbeat_excluded(self):
        exp = self.start - 59100
        st = self.start - 60000
        beat = exp + 57753  # 57753s after expiry, strictly in the past (self.start - 1347).
        # Expired-only: corroborated manual claim is excluded and confirmed idle is immediately Ambient.
        self.cfg['show_titles'] = True
        self.reader = status.Collector(self.root, self.cfg)
        self.manual_board(started_at=st, task_expires=exp, run_expires=exp, beat=beat, title='期限切れ心拍あり')
        self.sql(self.board, f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{beat})")
        view = self.sample(0)
        self.assertEqual(view['state'], 'idle')
        self.assertEqual(view['mode'], 'C')
        self.assertEqual(view['rows'], [['idle', None]])
        self.assertEqual(view['work'], [[0, []]])
        self.assertEqual(view['today'], 0)
        self.assertEqual(view['waiting'], 0)
        self.assertIsNone(view['notice'])
        self.assertEqual(view['events'], [])
        dumped = json.dumps(view)
        self.assertNotRegex(dumped, 'private-manual-task|manual:|期限切れ心拍あり')
        self.assertNotIn(status.encode_title('期限切れ心拍あり'), dumped)

        # Earlier valid heartbeat for the same run alongside the latest matching heartbeat also passes.
        self.sql(self.board, f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{beat - 60})")
        view_multi = self.sample(2)
        self.assertEqual((view_multi['state'], view_multi['mode'], view_multi['work']), ('idle', 'C', [[0, []]]))

        # Exact boundaries: beat == exp + 1 and beat == now (expiry < beat <= now).
        for label, boundary_beat in [('just_after_expiry', exp + 1), ('equal_to_now', self.start)]:
            with self.subTest(boundary=label):
                self.reader = status.Collector(self.root, self.cfg)
                self.manual_board(started_at=st, task_expires=exp, run_expires=exp, beat=boundary_beat)
                self.sql(self.board, f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{boundary_beat})")
                boundary = self.sample(0)
                self.assertEqual((boundary['state'], boundary['mode'], boundary['work']), ('idle', 'C', [[0, []]]))

    def test_expired_manual_claim_corroborated_late_heartbeat_mixed_healthy(self):
        exp = self.start - 59100
        st = self.start - 60000
        beat = exp + 57753  # 57753s after expiry, strictly in the past (self.start - 1347).
        # Mixed healthy work (same-board and cross-board): healthy task/turn/cron preserved, expired claim excluded.
        self.cfg.update(agents={'default': 'Leaf', 'art': 'Sun'}, boards=['personal'], show_titles=True,
                        cron_names={'default': {'private-id': 'Report'}})
        self.gateway['served_profiles'] = ['default', 'art']
        art_home = self.root/'profiles'/'art'
        art_home.mkdir(parents=True)
        self.sql(art_home/'state.db', 'CREATE TABLE session_turn_leases(acquired_at, expires_at)')
        self.reader = status.Collector(self.root, self.cfg)
        self.manual_board(task_id='private-expired-same', assignee='art', profile='art',
                          started_at=st, task_expires=exp, run_expires=exp, beat=beat,
                          task_lock='manual:art', run_lock='manual:art', title='同一ボード期限切れ心拍')
        self.sql(self.board, f'''
            INSERT INTO task_events VALUES('private-expired-same',1,'heartbeat',{beat});
            INSERT INTO tasks VALUES('private-healthy','default','running',2,{self.start+900},NULL,NULL,
                {self.start-3600},'設計レビュー','manual:default',NULL,0,NULL,NULL);
            INSERT INTO task_runs VALUES(2,'private-healthy','default','running',{self.start},NULL,
                'manual:default',{self.start+900},NULL);
            INSERT INTO tasks(id,status) VALUES('private-ready-root','ready');
            INSERT INTO tasks(id,status,completed_at) VALUES('private-done-root','done',{self.start+10});
        ''')
        personal = self.root/'kanban'/'boards'/'personal'/'kanban.db'
        self.manual_board(path=personal, task_id='private-expired-cross', assignee='art', profile='art',
                          started_at=st, task_expires=exp, run_expires=exp, beat=beat,
                          task_lock='manual:art', run_lock='manual:art', title='別ボード期限切れ心拍')
        self.sql(personal, f'''
            INSERT INTO task_events VALUES('private-expired-cross',1,'heartbeat',{beat});
            INSERT INTO tasks(id,status) VALUES('private-ready-personal','ready');
            INSERT INTO tasks(id,status,completed_at) VALUES('private-done-personal','done',{self.start+20});
        ''')
        self.sql(self.state, f"INSERT INTO session_turn_leases VALUES('item',{self.start+440},{self.start+700})")
        self.cron()
        mixed = self.sample(454)
        self.assertEqual(mixed['state'], 'busy')
        self.assertEqual(mixed['mode'], 'A')
        self.assertEqual(mixed['rows'], [['task', 454], ['idle', None]])
        self.assertEqual(mixed['cron'], [1, 0])
        self.assertEqual(mixed['work'], [
            [3, [['task', 454, status.encode_title('設計レビュー')],
                 ['turn', 14, None],
                 ['cron', 454, status.encode_title('Report')]]],
            [0, []],
        ])
        self.assertEqual(mixed['today'], 2)
        self.assertEqual(mixed['waiting'], 2)
        mixed_dump = json.dumps(mixed)
        self.assertNotRegex(mixed_dump, 'private-|manual:|同一ボード期限切れ心拍|別ボード期限切れ心拍')
        self.assertNotIn(status.encode_title('同一ボード期限切れ心拍'), mixed_dump)
        self.assertNotIn(status.encode_title('別ボード期限切れ心拍'), mixed_dump)

    def test_expired_manual_claim_late_heartbeat_negative_controls(self):
        exp = self.start - 59100
        st = self.start - 60000
        beat = exp + 57753
        exact_event = f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{beat})"
        cases = [
            ('uncorroborated_no_event', {}, ''),
            ('ordinary_worker_with_matching_event',
             dict(task_lock='worker:abc', run_lock='worker:abc', task_pid=4242, run_pid=4242), exact_event),
            ('wrong_task_id_event', {}, f"INSERT INTO task_events VALUES('other-task',1,'heartbeat',{beat})"),
            ('wrong_run_id_event', {}, f"INSERT INTO task_events VALUES('private-manual-task',2,'heartbeat',{beat})"),
            ('null_run_id_event', {}, f"INSERT INTO task_events VALUES('private-manual-task',NULL,'heartbeat',{beat})"),
            ('text_run_id_event', {}, f"INSERT INTO task_events VALUES('private-manual-task',CAST('1' AS BLOB),'heartbeat',{beat})"),
            ('wrong_kind_claimed', {}, f"INSERT INTO task_events VALUES('private-manual-task',1,'claimed',{beat})"),
            ('wrong_kind_uppercase', {}, f"INSERT INTO task_events VALUES('private-manual-task',1,'HEARTBEAT',{beat})"),
            ('wrong_kind_padded', {}, f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat ',{beat})"),
            ('wrong_timestamp_before', {}, f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{beat - 1})"),
            ('wrong_timestamp_after', {}, f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{beat + 1})"),
            ('wrong_timestamp_expiry', {}, f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{exp})"),
            ('real_timestamp_event', {}, f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{beat + 0.5})"),
            ('text_timestamp_event', {}, f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',CAST('{beat}' AS BLOB))"),
            ('extra_later_heartbeat_event', {},
             f"{exact_event}; INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{beat + 1})"),
            ('extra_malformed_heartbeat_event', {},
             f"{exact_event}; INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat','bad')"),
            ('extra_prestart_heartbeat_event', {},
             f"{exact_event}; INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{st - 1})"),
            ('float_beat_column', dict(beat=beat + 0.5), f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{beat + 0.5})"),
            ('future_beat_with_matching_event', dict(beat=self.start + 1),
             f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',{self.start + 1})"),
            ('created_after_start_with_matching_event', dict(created_at=st + 1), exact_event),
            ('manual_with_worker_pid_and_matching_event', dict(task_pid=42, run_pid=42), exact_event),
            ('manual_with_goal_mode_and_matching_event', dict(goal_mode=1), exact_event),
            ('manual_with_workflow_and_matching_event', dict(workflow='wf-1'), exact_event),
            ('manual_with_scheduled_and_matching_event', dict(scheduled=self.start + 600), exact_event),
            ('mismatched_run_lock_with_matching_event', dict(run_lock='manual:other'), exact_event),
            ('mismatched_run_expiry_with_matching_event', dict(run_expires=exp - 1), exact_event),
            ('missing_manual_col_with_matching_event', dict(drop_task_cols=('goal_mode',)), exact_event),
            ('orphan_running_run_with_corroborated_claim', {},
             f"""{exact_event}; INSERT INTO task_runs(id,task_id,profile,status,started_at,ended_at,
                 claim_lock,claim_expires,worker_pid) VALUES(2,'other-task','default','running',{st},NULL,
                 'manual:default',{exp},NULL)"""),
        ]
        for case, kwargs, event_sql in cases:
            with self.subTest(case=case):
                self.reader = status.Collector(self.root, self.cfg)
                params = dict(started_at=st, task_expires=exp, run_expires=exp, beat=beat)
                params.update(kwargs)
                self.manual_board(**params)
                if event_sql:
                    self.sql(self.board, event_sql)
                view = self.sample(0)
                self.assertEqual(view['state'], 'unknown')
                self.assertEqual(view['mode'], 'A')
                self.assertEqual(view['rows'], [None])
                self.assertEqual(view['work'], [[0, []]])
                self.assertNotRegex(json.dumps(view), 'private-manual-task|manual:')
        # Untyped task_events table storing whole-number REAL/TEXT values must also be rejected strictly.
        for label, insert_sql in [
            ('untyped_real_created_at', f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat',CAST({beat} AS REAL))"),
            ('untyped_text_created_at', f"INSERT INTO task_events VALUES('private-manual-task',1,'heartbeat','{beat}')"),
            ('untyped_text_run_id', f"INSERT INTO task_events VALUES('private-manual-task','1','heartbeat',{beat})"),
            ('untyped_real_run_id', f"INSERT INTO task_events VALUES('private-manual-task',1.0,'heartbeat',{beat})"),
        ]:
            with self.subTest(case=label):
                self.reader = status.Collector(self.root, self.cfg)
                self.manual_board(started_at=st, task_expires=exp, run_expires=exp, beat=beat)
                self.sql(self.board, f'''
                    DROP TABLE task_events;
                    CREATE TABLE task_events(task_id, run_id, kind, created_at);
                    {insert_sql};
                ''')
                view = self.sample(0)
                self.assertEqual((view['state'], view['mode']), ('unknown', 'A'))

    def test_confirmed_idle_is_immediately_and_continuously_ambient(self):
        # First sample with no work is immediately Ambient without 60s wait.
        first = self.sample(0)
        self.assertEqual((first['state'], first['mode']), ('idle', 'C'))
        self.assertEqual(first['rows'], [['idle', None]])
        # Subsequent continuous and post-gap samples stay continuously Ambient.
        for offset in (2, 4, 14):
            view = self.sample(offset)
            self.assertEqual((view['state'], view['mode']), ('idle', 'C'))
        # Active turn wakes Mission immediately; ending returns immediately to Ambient.
        self.sql(self.state, f"INSERT INTO session_turn_leases VALUES('item',{self.start+15},{self.start+200})")
        busy_turn = self.sample(16)
        self.assertEqual((busy_turn['state'], busy_turn['mode']), ('busy', 'A'))
        self.sql(self.state, 'DELETE FROM session_turn_leases')
        after_turn = self.sample(18)
        self.assertEqual((after_turn['state'], after_turn['mode']), ('idle', 'C'))
        # Active cron wakes Mission immediately; ending returns immediately to Ambient.
        path = self.cron()
        busy_cron = self.sample(20)
        self.assertEqual((busy_cron['state'], busy_cron['mode'], busy_cron['cron']), ('busy', 'A', [1]))
        self.sql(path, "UPDATE executions SET status='completed'")
        after_cron = self.sample(22)
        self.assertEqual((after_cron['state'], after_cron['mode'], after_cron['cron']), ('idle', 'C', [0]))
        # Completing a task returns immediately to Ambient while preserving today count and completion notice.
        self.sql(self.board, f'''
            INSERT INTO tasks VALUES('work','default','running',1,{self.start+600},NULL,NULL);
            INSERT INTO task_runs VALUES(1,'work','default','running',{self.start+22},NULL);
        ''')
        self.assertEqual(self.sample(24)['mode'], 'A')
        self.sql(self.board, f'''
            UPDATE tasks SET status='done',completed_at={self.start+25} WHERE id='work';
            UPDATE task_runs SET status='done',ended_at={self.start+25};
            INSERT INTO task_events VALUES('work',1,'completed',{self.start+25});
        ''')
        completed = self.sample(26)
        self.assertEqual((completed['state'], completed['mode'], completed['today'], completed['notice']),
                         ('idle', 'C', 1, self.start + 25))
        # Stale gateway (>=90s) never enters Ambient.
        stale_gw = self.sample(120, self.start + 30)
        self.assertEqual((stale_gw['state'], stale_gw['mode']), ('unknown', 'A'))
