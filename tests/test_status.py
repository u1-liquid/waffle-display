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
        frame = dict(protocol=1, id=1, ok=True, result=dict(pid=23, profile='default',
                     active_agents=1, active_work=[{'kind': 'turn'}]))
        def read():
            return status.active_work(Path('synthetic'), (23, 48), 'default', 2)
        raw = json.dumps(frame).encode()+b'\n'
        conn.recv.return_value = raw
        self.assertEqual(read(), 1)
        self.assertEqual(json.loads(conn.sendall.call_args.args[0])['params'], {'profile': 'default'})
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
        self.work = self.enterContext(patch('status.active_work', return_value=0))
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

    def test_confirmed_idle_and_busy(self):
        for i in range(0, 60, 2):
            self.assertEqual(self.sample(i)['mode'], 'A')
        self.assertEqual(self.sample(60)['mode'], 'C')
        self.work.return_value = 1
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
        self.work.return_value = 1
        self.assertIsNotNone(self.sample(6)['titles'][0])
        self.work.return_value = 2
        self.assertEqual(self.sample(8)['titles'], [None])
        self.work.return_value = 1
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
