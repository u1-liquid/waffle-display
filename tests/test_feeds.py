import base64
import json
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import dashboard
import kiosk
import status
import weather


def daily(side, fields, day='12', station='44132'):
    name = f'{day}日の最{side}気温'
    return (f'観測所番号,都道府県,地点,国際地点番号,現在時刻(年),現在時刻(月),現在時刻(日),現在時刻(時),現在時刻(分),'
            f'{name}(℃),{name}の品質情報,{name}起時（時）,{name}起時（分）,{name}起時の品質情報,平年差（℃）\r\n'
            f'00002,県,別地点,44132,2026,05,{day},09,00,32.0,8,09,00,8,\r\n'
            f'{station},都,地点,47662,{fields},\r\n').encode('shift_jis')


def jma(path, cfg, stamp, temp=12.5, *, status=200, station=None, bulletin=None, latest=None,
        high=b'', low=b''):
    now = datetime.fromtimestamp(stamp, ZoneInfo('Asia/Tokyo'))
    slot = now.replace(hour=now.hour//6*6, minute=0)
    midnight = now.replace(hour=0, minute=0)
    issued = midnight + timedelta(hours=17 if now.hour >= 17 else 11 if now.hour >= 11 else 5 if now.hour >= 5 else -7)
    def series(code, field, value, start):
        return dict(timeDefines=[start.isoformat()], areas=[{'area': {'code': code}, field: [value]}])
    forecast = [dict(reportDatetime=issued.isoformat(), timeSeries=[
        series('130010', 'weatherCodes', '300', max(issued, midnight)),
        series('130010', 'pops', '70', slot),
        series('44132', 'temps', '16', midnight+timedelta(hours=24 if now.hour >= 17 else 9))])]
    observations = {'44132': dict(temp=[temp, 0], humidity=[89, 0])}
    with patch('weather.http.client.HTTPSConnection') as connection:
        client = connection.return_value
        def reply(body, mime='text/csv', code=200):
            if isinstance(body, tuple):
                body, mime, code = body
            context = MagicMock()
            response = context.__enter__.return_value
            response.status = code
            response.length = 0
            response.headers.get_content_type.return_value = mime
            if isinstance(body, Exception):
                response.read.side_effect = body
            else:
                response.read.return_value = body
            return context
        client.getresponse.side_effect = [reply(latest or now.isoformat().encode(), 'text/plain', status),
            reply(station or json.dumps(observations).encode()+b' '*20000, 'application/json'),
            reply(bulletin or json.dumps(forecast).encode(), 'application/json'), reply(high), reply(low)]
        weather.update(path, cfg, stamp)
        hosts = ['www.jma.go.jp']*3 + ['www.data.jma.go.jp']*2
        assert [c.args[0] for c in connection.call_args_list] == hosts[:connection.call_count]
        assert all(0 < c.kwargs['timeout'] <= 1 for c in connection.call_args_list[3:])
        assert client.close.call_count == connection.call_count
        return client.request.call_args_list


def outage(path, cfg, stamp):
    with patch('weather.http.client.HTTPSConnection', side_effect=TimeoutError):
        weather.update(path, cfg, stamp)


class Feeds(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/'source.json'
        self.cfg = dashboard.load(dashboard.EXAMPLE)
        self.now = int(datetime.fromisoformat('2026-05-12T12:00:00+09:00').timestamp())

    def test_cold_start_includes_extremes_before_boot(self):
        stamp = int(datetime.fromisoformat('2026-05-12T10:28:00+09:00').timestamp())
        cfg = self.cfg | {'jma_temp_station': '00002'}
        report = dict(reportDatetime='2026-05-12T08:00:00+09:00', timeSeries=[
            dict(timeDefines=['2026-05-12T08:00:00+09:00'], areas=[dict(area=dict(code='130010'), weatherCodes=['300'])]),
            dict(timeDefines=['2026-05-12T06:00:00+09:00'], areas=[dict(area=dict(code='130010'), pops=['70'])]),
            dict(timeDefines=['2026-05-12T09:00:00+09:00', '2026-05-12T00:00:00+09:00',
                              '2026-05-13T00:00:00+09:00', '2026-05-13T09:00:00+09:00'],
                 areas=[dict(area=dict(code='00002'), temps=['6','10','1','6'])])])
        jma(self.path, cfg, stamp, 6.3, latest=b'2026-05-12T10:20:00+09:00', bulletin=json.dumps([report]).encode(),
            high=daily('高', '2026,05,12,09,00,9.8,4,00,04,4'), low=daily('低', '2026,05,12,09,00,6.7,4,09,00,4'))
        self.assertEqual(dashboard.read_weather(self.path, cfg), [stamp, 6.3, 89, 300, 10, 7, 70, False])

    def test_extremes_compare_before_rounding(self):
        for forecast, observed, expected in [
                ((6, None), (9.8, 6.7), (9.8, 6.7)), ((18, 3), (21.4, 1.2), (21.4, 1.2)),
                ((18, 3), (16, 5), (18, 3)), ((18, 3), (19.1, 5), (19.1, 3)),
                ((18, 3), (18, 0), (18, 0)), ((None, -2), (0, None), (0, -2)),
                ((None, None), (None, -3.2), (None, -3.2)), ((None, 0), (None, None), (None, 0))]:
            with self.subTest(forecast=forecast, observed=observed):
                self.assertEqual(weather.extremes(*forecast, *observed), expected)
        evening = self.now+6*3600
        high = daily('高', '2026,05,12,16,00,20.5,5,00,01,5')
        low = daily('低', '2026,05,12,17,00,-3.5,8,17,00,8')
        jma(self.path, self.cfg, evening, high=high, low=low)
        self.assertEqual(dashboard.read_weather(self.path, self.cfg)[4:6], [20, -4])
        with self.assertRaises(ValueError):
            jma(self.path, self.cfg, evening+600, high=high.replace(b'20.5', b'1.1'), low=low.replace(b'-3.5', b'1.2'))
        self.assertEqual(dashboard.read_weather(self.path, self.cfg), [evening, 12.5, 89, 300, 20, -4, 70, True])
        jma(self.path, self.cfg, evening+1200, high=high.replace(b'20.5', b'0.0'))
        self.assertEqual(dashboard.read_weather(self.path, self.cfg), [evening+1200, 12.5, 89, 300, 0, None, 70, False])

    def test_daily_rejects_unusable_rows(self):
        now = datetime.fromtimestamp(self.now, weather.JST)
        good = daily('高', '2026,05,12,09,00,21.4,4,00,01,4')
        for old, bad in [(b'2026,05,12', [b'2025,05,12', b'2026,02,30', b'2026,05,11', b'2026,05,13']),
                         (b'09,00,21.4', [b'13,00,21.4', b'24,00,21.4', b'00,00,21.4', b'09,01,21.4']),
                         (b'21.4', [b'', b'NaN', b'inf', b'21', b'1.00', b'1e1', b'65.1', b'-90.1']),
                         (b'4,00,01,4', [b'4,00,00,4', b'4,09,01,4', b'4,00,60,4', b'4,,,4', b'4,00,01,8',
                                        b'8,00,01,4', b',00,01,4', b'4,00,01,',
                                        *[f'{q},00,01,{q}'.encode() for q in '0123679']])]:
            for replacement in bad:
                with self.subTest(replacement=replacement):
                    text = good.replace(old, replacement).decode('shift_jis')
                    self.assertIsNone(weather.daily_value(text, '44132', now, '高'))
        for raw in [good+good.splitlines(keepends=True)[-1], good[:-3], good.replace(b'44132,', b'99999,'),
                    daily('低', '2026,05,12,09,00,21.4,4,00,01,4'), daily('高', '2026,05,12,09,00,21.4,4,00,01,4', '11')]:
            self.assertIsNone(weather.daily_value(raw.decode('shift_jis'), '44132', now, '高'))

    def test_daily_failures_are_independent(self):
        high = daily('高', '2026,05,12,09,00,21.4,4,00,01,4')
        low = daily('低', '2026,05,12,09,00,1.2,5,00,01,5')
        for side in ['high', 'low']:
            good = high if side == 'high' else low
            for bad in [TimeoutError(), (good, 'text/csv', 301), (good, 'text/csv', 503), (good, 'text/plain', 200),
                        good+b'\x81', good+b'"', good+b' '*524288]:
                with self.subTest(side=side, failure=type(bad)):
                    jma(self.path, self.cfg, self.now, **({'high': high, 'low': low} | {side: bad}))
                    expected = [16, 1] if side == 'high' else [21, None]
                    self.assertEqual(dashboard.read_weather(self.path, self.cfg)[4:], [*expected, 70, False])
        with patch('weather.time.monotonic', side_effect=[0, 18, 19]):
            self.assertEqual(len(jma(self.path, self.cfg, self.now, high=high, low=low)), 3)
        self.assertEqual(dashboard.read_weather(self.path, self.cfg)[4:], [16, None, 70, False])

    def test_midnight_uses_only_new_day_bounds(self):
        midnight = self.now+12*3600
        with self.assertRaises(TimeoutError):
            outage(self.path, self.cfg, midnight)
        self.assertFalse(self.path.exists())
        jma(self.path, self.cfg, midnight, latest=b'2026-05-12T23:50:00+09:00',
            high=daily('高', '2026,05,12,24,00,28.4,8,17,33,8'), low=daily('低', '2026,05,12,24,00,-2.0,8,02,00,8'))
        self.assertEqual(dashboard.read_weather(self.path, self.cfg)[4:6], [16, None])
        jma(self.path, self.cfg, midnight+6600, high=daily('高', '2026,05,13,01,00,17.7,4,00,01,4', '13'),
            low=daily('低', '2026,05,13,01,00,4.3,4,00,59,4', '13'))
        self.assertEqual(dashboard.read_weather(self.path, self.cfg)[4:6], [18, 4])

    def test_jma_retention(self):
        cfg = dashboard.load(dashboard.EXAMPLE)
        stamp = int(datetime.fromisoformat('2026-05-12T23:40:00+09:00').timestamp())
        with self.subTest(stage='fresh'):
            requests = jma(self.path, cfg, stamp)
            self.assertEqual([c.args for c in requests], [('GET', '/bosai/amedas/data/latest_time.txt'),
                ('GET', '/bosai/amedas/data/map/20260512234000.json'),
                ('GET', '/bosai/forecast/data/forecast/130000.json'),
                ('GET', '/stats/data/mdrr/tem_rct/alltable/mxtemsadext00_rct.csv'),
                ('GET', '/stats/data/mdrr/tem_rct/alltable/mntemsadext00_rct.csv')])
        with self.assertRaises(TimeoutError):
            outage(self.path, cfg, stamp+5400)
        self.assertTrue(self.path.exists(), 'last good JMA frame missing')
        self.assertEqual(json.loads(self.path.read_text())[1][:7], [stamp, 12.5, 89, 300, None, None, 70])

    def test_forecast_timeout_keeps_original_extremes_until_recovery(self):
        stamp = self.now+11*3600+2400
        jma(self.path, self.cfg, stamp, high=daily('高', '2026,05,12,22,00,21.4,5,13,00,5'),
            low=daily('低', '2026,05,12,22,00,1.2,5,04,20,5'))
        for offset in (1800, 5400):
            with self.assertRaises(TimeoutError):
                jma(self.path, self.cfg, stamp+offset, bulletin=TimeoutError())
            self.assertEqual(dashboard.read_weather(self.path, self.cfg), [stamp, 12.5, 89, 300, 21, 1, 70, True])
        jma(self.path, self.cfg, stamp+6000, 14)
        self.assertEqual(dashboard.read_weather(self.path, self.cfg), [stamp+6000, 14, 89, 300, 16, None, 70, False])

    def test_partial_failures(self):
        jma(self.path, self.cfg, self.now)
        for bad in [dict(status=503), dict(station=b'{'), dict(station=b'{}'),
                    dict(station=b'{"44132":{"temp":[5,1],"humidity":[50,0]}}'),
                    dict(station=b'{"44132":{"temp":[5,0],"humidity":[50,false]}}'),
                    dict(station=b'{"44132":{},"44132":{"temp":[5,0],"humidity":[50,0]}}'),
                    dict(station=b'{"44132":{"temp":[],"temp":[5,0],"humidity":[50,0]}}'),
                    dict(bulletin=b'[]'), dict(bulletin=b' '*600000), dict(temp=True),
                    dict(latest=b'2026-05-12T11:50:00+09:00'), dict(latest=b'2026-05-12T13:00:00+09:00')]:
            with self.subTest(kind=list(bad)):
                with self.assertRaises((ValueError, LookupError, TypeError)):
                    jma(self.path, self.cfg, self.now+600, **bad)
                self.assertEqual(dashboard.read_weather(self.path, self.cfg),
                                 [self.now, 12.5, 89, 300, 16, None, 70, True])

    def test_invalid_temperature_schedule_retains_last_good_until_recovery(self):
        cfg = self.cfg | {'jma_station': '00001', 'jma_temp_station': '00002'}
        def refresh(offset, times, temp):
            observations = {'00001': dict(temp=[temp, 0], humidity=[89, 0]),
                            '00002': dict(temp=[-4, 0], humidity=[10, 0])}
            report = dict(reportDatetime='2026-05-12T11:00:00+09:00', timeSeries=[
                dict(timeDefines=['2026-05-12T11:00:00+09:00'],
                     areas=[dict(area=dict(code='130010'), weatherCodes=['300'])]),
                dict(timeDefines=['2026-05-12T12:00:00+09:00'],
                     areas=[dict(area=dict(code='130010'), pops=['70'])]),
                dict(timeDefines=times, areas=[dict(area=dict(code='00001'), temps=['30']*len(times)),
                                              dict(area=dict(code='00002'), temps=['16']*len(times))])])
            jma(self.path, cfg, self.now+offset, station=json.dumps(observations).encode(),
                bulletin=json.dumps([report]).encode())

        high = '2026-05-12T09:00:00+09:00'
        for times in [['2026-05-12T09:30:00+09:00'], ['2026-05-12T08:00:00+09:00'],
                      ['2026-05-11T09:00:00+09:00'], ['2027-01-01T00:00:00+09:00'],
                      [high, '2026-05-13T08:00:00+09:00']]:
            with self.subTest(times=times):
                refresh(0, [high], 12.5)
                self.assertEqual(dashboard.read_weather(self.path, cfg),
                                 [self.now, 12.5, 89, 300, 16, None, 70, False])
                with self.subTest(stage='reject'), self.assertRaises(ValueError):
                    refresh(600, times, 13)
                self.assertEqual(dashboard.read_weather(self.path, cfg),
                                 [self.now, 12.5, 89, 300, 16, None, 70, True])
                refresh(1200, [high, '2026-05-13T00:00:00+09:00'], 14)
                self.assertEqual(dashboard.read_weather(self.path, cfg),
                                 [self.now+1200, 14, 89, 300, 16, None, 70, False])

    def test_morning_temperature_pairs(self):
        cfg = self.cfg | {'jma_station': '00001', 'jma_temp_station': '00002'}
        def at(hour, day=12):
            return f'2026-05-{day}T{hour:02}:00:00+09:00'

        def refresh(stamp, pairs, *, sky=None, rain=None, issue=5):
            times, values = zip(*pairs)
            report = dict(reportDatetime=at(issue), timeSeries=[
                dict(timeDefines=sky or [at(issue), at(0, 13)],
                     areas=[dict(area=dict(code='130010'), weatherCodes=['304', '361'])]),
                dict(timeDefines=rain or [at(6), at(12), at(18), at(0, 13)],
                     areas=[dict(area=dict(code='130010'), pops=['80', '70', '60', '50'])]),
                dict(timeDefines=times, areas=[dict(area=dict(code='00002'), temps=values)])])
            jma(self.path, cfg, stamp, station=b'{"00001":{"temp":[5,0],"humidity":[89,0]}}',
                bulletin=json.dumps([report]).encode())
            return dashboard.read_weather(self.path, cfg)

        morning = self.now - 7*3600
        pairs = [(at(9), '7'), (at(0), '9'), (at(0, 13), '1'), (at(9, 13), '6')]
        self.assertEqual(refresh(morning, pairs), [morning, 5, 89, 304, 7, None, 80, False])
        self.assertEqual(refresh(morning, pairs[::-1])[4:6], [7, None])
        self.assertEqual(refresh(morning, [(at(9), ''), (at(0), '9')])[4:6], [None, None])
        self.assertEqual(refresh(self.now, pairs, issue=11)[4:7], [7, None, 70])
        midnight = self.now + 12*3600
        self.assertEqual(refresh(midnight, pairs)[3:7], [361, 6, 1, 50])
        self.assertEqual(refresh(midnight, [(at(0, 13), '6'), (at(9, 13), '6')], issue=17)[4:6], [6, 6])
        for bad in [dict(pairs=pairs+[pairs[0]]), dict(pairs=pairs+[(at(8), '')]),
                    dict(pairs=pairs, sky=[at(0, 13), at(5)]),
                    dict(pairs=pairs, rain=[at(12), at(6), at(18), at(0, 13)])]:
            with self.subTest(bad=bad):
                refresh(morning, pairs)
                with self.assertRaises(ValueError):
                    refresh(morning+600, **bad)
                self.assertEqual(dashboard.read_weather(self.path, cfg),
                                 [morning, 5, 89, 304, 7, None, 80, True])
                self.assertEqual(refresh(morning+1200, pairs),
                                 [morning+1200, 5, 89, 304, 7, None, 80, False])

    def test_bulletin_slots(self):
        def at(hour, day=12):
            return f'2026-05-{day}T{hour:02}:00:00+09:00'
        def series(code, field, times, values):
            return dict(timeDefines=times, areas=[{'area': {'code': '00000'}, field: ['0']*len(times)},
                                                  {'area': {'code': code}, field: values}])
        for issued, values, expected in [(at(17, 11), ['3','18'], [18,3]), (at(5), ['18','18'], [18,None]),
                                         (at(11), ['', '17'], [17,None]), (at(17), ['2','20'], [None,None])]:
            with self.subTest(issued=issued):
                evening = issued == at(17)
                day = 13 if evening else 12
                stamp = self.now + (6*3600 if evening else 0)
                report = dict(reportDatetime=issued, timeSeries=[
                    series('130010','weatherCodes',[at(17,11),at(0),at(0,13)],['100','200','400']),
                    series('130010','pops',[at(6),at(12),at(18),at(0,13)],['90','20','40','100']),
                    series('44132','temps',[at(0,day),at(9,day)],values)])
                jma(self.path, self.cfg, stamp, bulletin=json.dumps([report]).encode())
                self.assertEqual(dashboard.read_weather(self.path, self.cfg)[3:7],
                                 [200, *expected, 40 if evening else 20])

    def test_bridge(self):
        target = self.root/'feeds.css'
        status = self.root/'state.json'
        view = dashboard.demo(self.cfg, 'busy')
        dashboard.publish(status, self.cfg, view)
        key = dashboard.weather_key(self.cfg)
        data = [self.now, 8, 90, 300, 11, 3, 70, False]
        dashboard.publish(self.path, key, data)
        def read():
            kiosk.bridge(self.cfg, status, self.path, target)
            return json.loads(base64.b64decode(target.read_text().split("'")[1]))
        self.assertEqual(read(), [view, data])
        for name in ('jma_station', 'jma_office', 'jma_area', 'jma_temp_station', 'location'):
            self.assertIsNone(dashboard.read_weather(self.path, self.cfg | {name: '00000'}))
        for bad in [data[:3]+[61]+data[4:], data[:2]+[True]+data[3:], data[:-1], data[:4]+[2,7,60,False]]:
            dashboard.publish(self.path, key, bad)
            self.assertEqual(read(), [view, None])
        self.path.write_text('["'+dashboard.revision(key)+'",{"v":1,"v":2}]')
        self.assertIsNone(kiosk.read_feed(self.path, dashboard.revision(key), 256))
        self.assertEqual(read(), [view, None])
        dashboard.publish(self.path, self.cfg, [self.now, 8, 90, 61, 11, 3, 75])
        self.assertEqual(read(), [view, None])
        dashboard.publish(self.path, self.cfg, ["';}body{display:none}"]*7)
        self.assertEqual(read(), [view, None])
        self.cfg['agents'] = {'default': 'Elm'}
        self.assertEqual(read(), [None, None])
        self.path.unlink()
        self.path.symlink_to(status)
        self.assertEqual(read(), [None, None])

    def test_full_activity_feed_fits_bridge(self):
        from tests import test_status

        source = test_status.CollectorTest()
        self.addCleanup(source.doCleanups)
        source.setUp()
        source.parallel()
        self.assertEqual([n for n, _ in source.sample(4).get('work', [])], [3, 2])
        view = dashboard.demo(self.cfg, 'busy')
        title = status.encode_title('🌳'*48)
        view.update(titles=[title]*5, cron_titles=[title]*5,
                    work=[[19998, [['turn', 604800, title]]*3]]*5,
                    events=[[self.now, '林'*18, 'cron_completed', title]]*3,
                    history=[[self.now-i, 100, 100, 99999999999, 99999999999] for i in range(301)])
        dashboard.publish(self.path, self.cfg, view)
        self.assertEqual(kiosk.read_feed(self.path, dashboard.revision(self.cfg), 24576), view)
        self.cfg['agents'].update(birch='白木春子', cedar='杉山秋人')
        view.update(titles=[title]*7, cron_titles=[None]*7, cron=[9999]*7,
                    rows=[['turn', 604800]]*7, work=[[19998, [['turn', 604800, title]]*3]]*7)
        dashboard.publish(self.path, self.cfg, view)
        self.assertLessEqual(self.path.stat().st_size, 24576)
        self.assertEqual(kiosk.read_feed(self.path, dashboard.revision(self.cfg), 24576), view)
        view['work_keys'] = [[f'{i}-{j:014}' for j in range(3)] for i in range(7)]
        dashboard.publish(self.path, self.cfg, view)
        self.assertLessEqual(self.path.stat().st_size, 24576)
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
