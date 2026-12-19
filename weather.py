"""Isolated, one-shot Open-Meteo client. Only numeric weather reaches the kiosk."""
from datetime import datetime
import http.client
import json
from pathlib import Path
import time
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from dashboard import CONFIG, load, publish, unique


def fetch(cfg):
    query = urlencode(dict(latitude=cfg['latitude'], longitude=cfg['longitude'],
                           current='temperature_2m,relative_humidity_2m,weather_code',
                           daily='temperature_2m_max,temperature_2m_min,precipitation_probability_max',
                           timezone=cfg['timezone'], forecast_days=1))
    connection = http.client.HTTPSConnection('api.open-meteo.com', timeout=6)
    try:
        connection.request('GET', '/v1/forecast?'+query)
        with connection.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != 'application/json':
                raise ValueError('unexpected response')
            raw = response.read(16385)
            if len(raw) > 16384:
                raise ValueError('oversized forecast')
            return raw
    finally:
        connection.close()


def update(path, cfg, stamp=None):
    data = json.loads(fetch(cfg), object_pairs_hook=unique)
    if stamp is None:
        stamp = int(time.time())
    zone = ZoneInfo(cfg['timezone'])
    now = datetime.fromtimestamp(stamp, zone)
    current, daily = data['current'], data['daily']
    observed = datetime.strptime(current['time'], '%Y-%m-%dT%H:%M').replace(tzinfo=zone, fold=now.fold)
    offset = now.utcoffset()
    if (data['timezone'] != cfg['timezone'] or type(data['utc_offset_seconds']) is not int
            or offset is None or data['utc_offset_seconds'] != offset.total_seconds()
            or daily['time'] != [now.date().isoformat()] or observed.date() != now.date()
            or not 0 <= stamp-observed.timestamp() < 1200):
        raise ValueError('forecast date')
    temp, humidity, code = current['temperature_2m'], current['relative_humidity_2m'], current['weather_code']
    values = [daily[k] for k in ('temperature_2m_max', 'temperature_2m_min', 'precipitation_probability_max')]
    if not all(isinstance(v, list) and len(v) == 1 for v in values):
        raise ValueError('daily shape')
    high, low, rain = (v[0] for v in values)
    if (not all(type(v) in (int, float) and -90 <= v <= 65 for v in (temp, high, low)) or low > high
            or not all(type(v) is int and 0 <= v <= 100 for v in (humidity, rain))
            or type(code) is not int or code not in (0,1,2,3,45,48,51,53,55,56,57,61,63,65,66,67,71,73,75,77,80,81,82,85,86,95,96,99)):
        raise ValueError('forecast value')
    publish(path, cfg, [stamp, temp, humidity, code, high, low, rain])


if __name__ == '__main__':
    try:
        update(Path('/run/waffle-weather/forecast.json'), load(CONFIG))
    except Exception:
        raise SystemExit('forecast unavailable') from None
