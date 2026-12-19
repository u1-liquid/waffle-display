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

    def test_cron_only_resets_idle(self):
        for i in range(0, 62, 2):
            view = self.sample(i)
        self.assertEqual(view['mode'], 'C')
        path = self.cron()
        view = self.sample(62)
        self.assertEqual(view['state'], 'busy')
        self.assertEqual(view['mode'], 'A')
        self.assertEqual(view['rows'], [['cron', 62]])
        self.assertEqual(view['cron'], [1])
        self.assertNotIn('private-id', json.dumps(view))
        self.sql(path, "UPDATE executions SET status='completed'")
        for i in range(64, 124, 2):
            view = self.sample(i)
            self.assertEqual(view['cron'], [0])
            self.assertEqual(view['mode'], 'A')
        self.assertEqual(self.sample(124)['mode'], 'C')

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
        self.assertEqual(view['rows'], [['turn', 12]])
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
        self.assertEqual(view['cron'], [2])
        self.assertEqual(view['cron_titles'], [None])

    def test_cron_gateway_overlap(self):
        self.cron()
        scoped = {'kind': 'cron', 'job_id': '?', 'pid': 23}
        unit = {'kind': 'cron', 'job_id': 'private-id', 'pid': 42, 'wedged': False}
        self.work.side_effect = [(1, [scoped]), (1, [unit]), (2, [scoped]), (2, [unit])]
        view = self.sample(0)
        self.assertEqual(view['rows'], [['cron', 0]])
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
        self.cron()
        self.sql(path, 'INSERT INTO executions SELECT * FROM executions')
        placeholder = {'kind': 'cron', 'job_id': '?', 'pid': 23}
        unit = {'kind': 'cron', 'job_id': 'private-id', 'pid': 42, 'wedged': False}
        self.work.side_effect = [(0, []), (1, [placeholder]), (1, [unit])]
        view = self.sample(2)
        self.assertEqual(view['cron'], [1])
        self.assertEqual(view['other_cron'], 2)
        self.assertEqual(view['gateway'], 1)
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
        for i in range(0, 60, 2):
            self.assertEqual(self.sample(i)['mode'], 'A')
        self.assertEqual(self.sample(60)['mode'], 'C')
        self.work.return_value = (1, [])
        self.assertEqual(self.sample(62)['rows'], [['gateway', None]])
        self.assertEqual(self.sample(64)['mode'], 'A')
        self.work.side_effect = OSError
        self.assertEqual(self.sample(66)['state'], 'unknown')

    def test_frozen_gap_and_incomplete(self):
        for i in range(0, 62, 2):
            self.assertEqual(self.sample(i, self.start)['mode'], 'A')
        self.assertEqual(self.sample(70)['mode'], 'A')
        self.gateway['served_profiles'].append('extra')
        self.assertEqual(self.sample(72)['state'], 'unknown')
        self.gateway['served_profiles'].pop()
        folder = self.root/'kanban'/'boards'/'extra'
        folder.mkdir(parents=True)
        (folder/'kanban.db').touch()
        self.assertEqual(self.sample(74)['state'], 'unknown')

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
