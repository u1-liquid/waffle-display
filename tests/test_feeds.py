import base64
import json
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import dashboard
import kiosk
import status
import weather


class Feeds(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/'source.json'
        self.cfg = dashboard.load(dashboard.EXAMPLE)
        self.cfg.update(timezone='Pacific/Auckland', latitude=-36.85, longitude=174.76)
        self.now = int(datetime(2026, 7, 1, 1, 5, tzinfo=ZoneInfo('Pacific/Auckland')).timestamp())
        self.data = dict(timezone='Pacific/Auckland', utc_offset_seconds=43200,
                         current=dict(time='2026-07-01T01:00', temperature_2m=8, relative_humidity_2m=90, weather_code=61),
                         daily=dict(time=['2026-07-01'], temperature_2m_max=[11], temperature_2m_min=[3],
                                    precipitation_probability_max=[75]))

    @patch('weather.http.client.HTTPSConnection')
    def test_forecast(self, connection):
        client = connection.return_value
        response = client.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.headers.get_content_type.return_value = 'application/json'
        response.read.return_value = json.dumps(self.data).encode()
        weather.update(self.path, self.cfg, self.now)
        query = client.request.call_args.args[1]
        self.assertIn('timezone=Pacific%2FAuckland', query)
        self.assertIn('latitude=-36.85&longitude=174.76', query)
        self.assertEqual(json.loads(self.path.read_text())[1], [self.now, 8, 90, 61, 11, 3, 75])
        client.close.assert_called_once()
        original = self.path.read_bytes()
        for bad in [b'{"current":{},'+json.dumps(self.data).encode()[1:], b'{}'*9000,
                    original, json.dumps(self.data).replace('01:00', '00:00').encode(),
                    json.dumps(self.data).replace('90,', 'true,').encode()]:
            response.read.return_value = bad
            with self.assertRaises((ValueError, TypeError, KeyError)):
                weather.update(self.path, self.cfg, self.now)
            self.assertEqual(self.path.read_bytes(), original)

    def test_bridge(self):
        target = self.root/'feeds.css'
        status = self.root/'state.json'
        view = dashboard.demo(self.cfg, 'busy')
        dashboard.publish(status, self.cfg, view)
        dashboard.publish(self.path, self.cfg, [self.now, 8, 90, 61, 11, 3, 75])
        def read():
            kiosk.bridge(self.cfg, status, self.path, target)
            return json.loads(base64.b64decode(target.read_text().split("'")[1]))
        self.assertEqual(read(), [view, [self.now, 8, 90, 61, 11, 3, 75]])
        dashboard.publish(self.path, self.cfg, ["';}body{display:none}"]*7)
        self.assertEqual(read(), [view, None])
        self.cfg['agents'] = {'default': 'Elm'}
        self.assertEqual(read(), [None, None])
        self.path.unlink()
        self.path.symlink_to(status)
        self.assertEqual(read(), [None, None])

    def test_full_activity_feed_fits_bridge(self):
        view = dashboard.demo(self.cfg, 'busy')
        title = status.encode_title('🌳'*48)
        view.update(titles=[title]*5, cron_titles=[title]*5,
                    events=[[self.now, '林'*18, 'cron_completed', title]]*3,
                    history=[[self.now-i, 100, 100, 99999999999, 99999999999] for i in range(301)])
        dashboard.publish(self.path, self.cfg, view)
        self.assertEqual(kiosk.read_feed(self.path, dashboard.revision(self.cfg), 24576), view)

    @patch('kiosk.subprocess.run')
    @patch('kiosk.subprocess.check_output')
    def test_configured_mirror(self, query, run):
        query.return_value = ('Screen 0: current 1920 x 1080, maximum 8192 x 8192\n'
                              'DP-3 connected 1920x1080+0+0 (normal)\n   1920x1080 75.00*+\n'
                              'DP-4 connected 1920x1080+0+0 (normal)\n   1920x1080 59.94*+\n')
        self.path.write_text(json.dumps(self.cfg | {'outputs': {'DP-3': 75, 'DP-4': 59.94}}))
        kiosk.configure(dashboard.load(self.path)['outputs'])
        args = run.call_args_list[0].args[0]
        for name, rate in [('DP-3', '75'), ('DP-4', '59.94')]:
            start = args.index(name)
            self.assertEqual(args[start:start+5], [name, '--mode', '1920x1080', '--rate', rate])

    def test_outputs(self):
        layout = 'Screen 0: current 1920 x 1080, maximum 8192 x 8192\nDP-1 connected 1920x1080+0+0 (normal)\n   1920x1080 60.00*+\n'
        kiosk.verify_mirror(layout, {'DP-1': 60})
        for bad in [layout.replace('60.00', '59.00'), layout.replace('+0+0', '+0+2'),
                    layout+'DP-2 connected 1920x1080+0+0 (normal)\n']:
            with self.assertRaises(ValueError):
                kiosk.verify_mirror(bad, {'DP-1': 60})
