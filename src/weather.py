"""One-shot JMA client. Publish only validated numeric readings and forecast values."""
from datetime import datetime, timedelta, timezone
import http.client
import json
from pathlib import Path
import re
import time

from dashboard import CONFIG, load, publish, read_weather, unique, valid_weather, weather_key

JST = timezone(timedelta(hours=9))


def fetch(path, limit, content_type='application/json'):
    connection = http.client.HTTPSConnection('www.jma.go.jp', timeout=5)
    try:
        connection.request('GET', '/bosai/'+path)
        with connection.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != content_type:
                raise ValueError('unexpected response')
            raw = response.read(limit+1)
            if len(raw) > limit:
                raise ValueError('oversized response')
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


def update(path, cfg, stamp=None):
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
