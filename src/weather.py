"""One-shot JMA client. Publish only validated numeric readings and forecast values."""
import csv
from datetime import datetime, timedelta, timezone
import http.client
import io
import json
from pathlib import Path
import re
import time

from dashboard import CONFIG, load, publish, read_weather, unique, valid_weather, weather_key

JST = timezone(timedelta(hours=9))


def fetch(path, limit, content_type='application/json', *, timeout=5):
    daily = content_type == 'text/csv'
    host = 'www.data.jma.go.jp' if daily else 'www.jma.go.jp'
    prefix = '/stats/data/mdrr/tem_rct/alltable/' if daily else '/bosai/'
    connection = http.client.HTTPSConnection(host, timeout=timeout)
    try:
        connection.request('GET', prefix+path)
        with connection.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != content_type:
                raise ValueError('unexpected response')
            raw = response.read(limit+1)
            if len(raw) > limit or response.length:
                raise ValueError('invalid response size')
            if daily:
                return raw.decode('shift_jis')
            if content_type == 'text/plain':
                return raw.decode('ascii').strip()
            return json.loads(raw, object_pairs_hook=unique)
    finally:
        connection.close()


def jst(value):
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:00[+]09:00', value):
        raise ValueError('JST time')
    return datetime.fromisoformat(value)


def measurement(pair):
    if not isinstance(pair, list) or len(pair) != 2 or type(pair[1]) is not int or pair[1] != 0:
        raise ValueError('observation quality')
    return pair[0]


def slots(series, area, field):
    times = series['timeDefines']
    row, = [item for item in series['areas'] if item['area']['code'] == area]
    values = row[field]
    if not isinstance(times, list) or not isinstance(values, list) or not times or len(times) != len(values):
        raise ValueError('forecast shape')
    dates = [jst(t) for t in times]
    if len(set(dates)) != len(dates) or any(t.minute for t in dates):
        raise ValueError('forecast times')
    # VPFD51 groups temperature slots by meaning, not chronological order.
    if field != 'temps' and dates != sorted(dates):
        raise ValueError('forecast order')
    return list(zip(dates, values))


def number(value):
    if not re.fullmatch(r'-?(?:0|[1-9][0-9]{0,2})', value):
        raise ValueError('forecast number')
    return int(value)


def forecast(cfg, now):
    reports = fetch('forecast/data/forecast/'+cfg['jma_office']+'.json', 512*1024)
    report = reports[0]  # short-range bulletin, not the weekly outlook
    issued = jst(report['reportDatetime'])
    if not timedelta(0) <= now-issued < timedelta(hours=24):
        raise ValueError('forecast issue time')
    sky, rain, temperatures = report['timeSeries']
    code, = [number(v) for t, v in slots(sky, cfg['jma_area'], 'weatherCodes')
             if t.date() == now.date() and t <= now]
    # A new bulletin can begin with the next interval (e.g. 17:00 for 18:00).
    periods = slots(rain, cfg['jma_area'], 'pops')
    applicable = [(t, v) for t, v in periods if t.date() == now.date() and t+timedelta(hours=6) > now]
    if not applicable:
        raise ValueError('missing precipitation period')
    start, pop = applicable[0]
    if start.hour % 6 or start-now > timedelta(hours=1):
        raise ValueError('precipitation period')
    extrema = {}
    for t, value in slots(temperatures, cfg['jma_temp_station'], 'temps'):
        # Slots are anchored to the bulletin day, even when read after midnight.
        if t.hour not in (0, 9) or (t.date() - issued.date()).days not in (0, 1):
            raise ValueError('temperature period')
        if t.date() == now.date() and value != '':
            degrees = number(value)
            if not -90 <= degrees <= 65:
                raise ValueError('forecast temperature')
            extrema[t.hour] = degrees
    # Issue-day 00:00 is a full-day high; only next-day 00:00 is a morning low.
    if issued.date() == now.date():
        high = extrema.get(9) if 5 <= issued.hour < 17 else None
        low = None
    else:
        high, low = extrema.get(9), extrema.get(0)
    return code, high, low, number(pop)


def daily_value(text, station, now, side):
    rows = csv.reader(io.StringIO(text, newline=''), strict=True)
    header = next(rows, [])
    if header[:9] != ['観測所番号', '都道府県', '地点', '国際地点番号',
                      '現在時刻(年)', '現在時刻(月)', '現在時刻(日)', '現在時刻(時)', '現在時刻(分)']:
        return None
    suffixes = ['(℃)', 'の品質情報', '起時（時）', '起時（分）', '起時の品質情報']
    if not any(header[9:14] == [f'{day}日の最{side}気温'+s for s in suffixes]
               for day in (str(now.day), f'{now.day:02}')):
        return None
    match = None
    for row in rows:
        if len(row) != len(header):
            return None
        if row[0] == station:
            if match is not None:
                return None
            match = row
    if match is None or match[4:7] != [f'{now:%Y}', f'{now:%m}', f'{now:%d}']:
        return None
    hour, minute, value, quality, at_hour, at_minute, at_quality = match[7:14]
    # The closing 24:00 row belongs to its printed date, never the next day.
    if not all(re.fullmatch('[0-9]{2}', field) for field in (hour, at_hour, at_minute)):
        return None
    if minute != '00' or not 1 <= int(hour) <= now.hour or int(at_minute) >= 60:
        return None
    if not 0 < int(at_hour)*60 + int(at_minute) <= int(hour)*60:
        return None
    # Quality 4 can establish a one-sided bound, not a complete daily record.
    if quality not in ('4', '5', '8') or at_quality != quality or not re.fullmatch(r'[+-]?[0-9]{1,2}\.[0-9]', value):
        return None
    degrees = float(value)
    return degrees if -90 <= degrees <= 65 else None


def daily_extreme(station, now, side, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    filename = 'mxtemsadext00_rct.csv' if side == '高' else 'mntemsadext00_rct.csv'
    try:
        text = fetch(filename, 512*1024, 'text/csv', timeout=min(1, remaining))
        return daily_value(text, station, now, side)
    except (OSError, http.client.HTTPException, ValueError, csv.Error):
        return None


def extremes(high, low, observed_high, observed_low):
    high = max((v for v in (high, observed_high) if v is not None), default=None)
    low = min((v for v in (low, observed_low) if v is not None), default=None)
    if high is not None and low is not None and low > high:
        raise ValueError('weather extremes')
    return high, low


def update(path, cfg, stamp=None):
    deadline = time.monotonic() + 18  # Reserve publication time within the 20 s service limit.
    if stamp is None:
        stamp = int(time.time())
    now = datetime.fromtimestamp(stamp, JST)
    previous = read_weather(path, cfg)
    try:
        observed = jst(fetch('amedas/data/latest_time.txt', 128, 'text/plain'))
        if observed.minute % 10 or not 0 <= stamp-observed.timestamp() < 1200:
            raise ValueError('observation time')
        station = fetch(f'amedas/data/map/{observed:%Y%m%d%H%M%S}.json', 8*1024*1024)[cfg['jma_station']]
        data = [stamp, measurement(station['temp']), measurement(station['humidity']), *forecast(cfg, now), False]
        if not valid_weather(data):
            raise ValueError('weather values')
        high, low = extremes(data[4], data[5], daily_extreme(cfg['jma_station'], now, '高', deadline),
                             daily_extreme(cfg['jma_station'], now, '低', deadline))
        data[4:6] = [round(v) if v is not None else None for v in (high, low)]
    except (OSError, http.client.HTTPException, ValueError, TypeError, LookupError, OverflowError, RecursionError):
        if previous and previous[0] <= stamp and not previous[-1]:
            publish(path, weather_key(cfg), previous[:-1]+[True])
        raise
    publish(path, weather_key(cfg), data)


if __name__ == '__main__':
    try:
        update(Path('/run/waffle-weather/forecast.json'), load(CONFIG))
    except Exception:
        raise SystemExit('forecast unavailable') from None
