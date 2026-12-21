"""Validate settings and render a self-contained demo or local kiosk page."""
import argparse
import hashlib
import json
import os
import random
import re
import stat
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

HERE = Path(__file__).resolve().parent
EXAMPLE = HERE.parent / 'examples' / 'config.example.json'
CONFIG = Path('/etc/waffle/config.json')


def revision(cfg):
    # Roster order matters: never display a sample under a different agent.
    return hashlib.sha256(json.dumps(cfg).encode()).hexdigest()


def publish(path, cfg, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w') as out:
        try:
            json.dump([revision(cfg), data], out, allow_nan=False, separators=(',', ':'))
            out.flush()
            os.fchmod(out.fileno(), 0o640)
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate key')
    return obj


def read_feed(source, expected, limit):
    try:
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return None
            raw = f.read(limit+1)
        if len(raw) <= limit:
            frame = json.loads(raw, object_pairs_hook=unique)
            if isinstance(frame, list) and len(frame) == 2 and frame[0] == expected:
                json.dumps(frame[1], allow_nan=False)
                return frame[1]
    except (OSError, ValueError, OverflowError, RecursionError):
        pass
    return None


def weather_key(cfg):
    return ['jma-v1', cfg['location'], cfg['jma_station'], cfg['jma_office'],
            cfg['jma_area'], cfg['jma_temp_station']]


def valid_weather(data):
    if not isinstance(data, list) or len(data) != 8:
        return False
    at, temp, humidity, code, high, low, rain, stale = data
    return (type(at) is int and 0 < at < 253402214400 and type(stale) is bool
            and type(temp) in (int, float) and -90 <= temp <= 65
            and all(v is None or type(v) is int and -90 <= v <= 65 for v in (high, low))
            and (high is None or low is None or low <= high)
            and all(type(v) is int and 0 <= v <= 100 for v in (humidity, rain))
            and type(code) is int and code in JMA_CODES)


JMA_CODES = frozenset({
    100, 101, 102, 103, 104, 105, 106, 107, 108, 110, 111, 112, 113, 114, 115, 116, 117, 118, 119,
    120, 121, 122, 123, 124, 125, 126, 127, 128, 130, 131, 132, 140, 160, 170, 181,
    200, 201, 202, 203, 204, 205, 206, 207, 208, 209, 210, 211, 212, 213, 214, 215, 216, 217, 218, 219,
    220, 221, 222, 223, 224, 225, 226, 228, 229, 230, 231, 240, 250, 260, 270, 281,
    300, 301, 302, 303, 304, 306, 308, 309, 311, 313, 314, 315, 316, 317, 320, 321, 322, 323, 324,
    325, 326, 327, 328, 329, 340, 350, 361, 371,
    400, 401, 402, 403, 405, 406, 407, 409, 411, 413, 414, 420, 421, 422, 423, 425, 426, 427, 450,
})


def read_weather(source, cfg):
    data = read_feed(source, revision(weather_key(cfg)), 256)
    return data if valid_weather(data) else None


def load(path):
    cfg = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique)
    keys = {'host', 'location', 'jma_station', 'jma_office', 'jma_area', 'jma_temp_station', 'timezone', 'agents',
            'other_profiles', 'boards', 'interfaces', 'show_titles'}
    if isinstance(cfg, dict) and 'locale' in cfg and cfg.pop('locale') not in ('en', 'ja'):
        raise ValueError('locale')
    defaults: dict = dict(brand='Waffle Display', avatars={}, display=':90', outputs={'DP-1': 60},
                          cron_names={}, activity_aliases={})
    if (not isinstance(cfg, dict) or cfg.keys() - defaults.keys() != keys
            or type(cfg['show_titles']) is not bool):
        raise ValueError('settings')
    cfg = defaults | cfg
    if (not isinstance(cfg['brand'], str) or not cfg['brand'].strip()
            or not re.fullmatch(r'[\w .&-]{1,24}', cfg['brand'])):
        raise ValueError('brand')
    if not isinstance(cfg['display'], str) or not re.fullmatch(r':(?:0|[1-9][0-9]{0,2})', cfg['display']):
        raise ValueError('display')
    outputs = cfg['outputs']
    if not isinstance(outputs, dict) or not outputs or any(
            not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', name)
            or type(rate) not in (int, float) or not 1 <= rate <= 1000 for name, rate in outputs.items()):
        raise ValueError('outputs')
    for key, digits in [('jma_station', 5), ('jma_office', 6), ('jma_area', 6), ('jma_temp_station', 5)]:
        if not isinstance(cfg[key], str) or not re.fullmatch('[0-9]'*digits, cfg[key]):
            raise ValueError(key)
    try:
        if not isinstance(cfg['timezone'], str) or not re.fullmatch(r'[A-Za-z0-9_+/-]+', cfg['timezone']):
            raise ValueError('timezone')
        ZoneInfo(cfg['timezone'])
    except ZoneInfoNotFoundError:
        raise ValueError('timezone') from None
    agents = cfg['agents']
    if not isinstance(agents, dict) or not 1 <= len(agents) <= 5 or not cfg['interfaces']:
        raise ValueError('roster or interfaces')
    for group in [list(agents), cfg['other_profiles'], cfg['boards'], cfg['interfaces']]:
        if (not isinstance(group, list) or any(not isinstance(s, str) or not re.fullmatch(
                r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}', s) for s in group) or len(set(group)) != len(group)):
            raise ValueError('identifier')
    if set(agents).intersection(cfg['other_profiles']):
        raise ValueError('duplicate profile')
    names = cfg['cron_names']
    profiles = agents.keys() | set(cfg['other_profiles'])
    if not isinstance(names, dict) or not names.keys() <= profiles or any(
            not isinstance(jobs, dict) or any(not job.strip() or not isinstance(name, str)
                                              for job, name in jobs.items()) for jobs in names.values()):
        raise ValueError('cron_names')
    aliases = cfg['activity_aliases']
    if not isinstance(aliases, dict) or not aliases.keys() <= set(cfg['other_profiles']):
        raise ValueError('activity_aliases')
    avatars = cfg['avatars']
    if not isinstance(avatars, dict) or not avatars.keys() <= agents.keys() or any(
            not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,62}\.png', name)
            for name in avatars.values()):
        raise ValueError('avatars')
    for label in [cfg['host'], cfg['location'], *agents.values(), *aliases.values()]:
        if not isinstance(label, str) or not re.fullmatch(r'[\w -]{1,18}', label) or not label.strip():
            raise ValueError('label')
    return cfg


def demo(cfg, mode):
    at = int(datetime(2026, 5, 12, 17, 42, tzinfo=ZoneInfo(cfg['timezone'])).timestamp())
    rng = random.Random(27)
    rows: list[list[str | int | None]] = [['idle', None] for _ in cfg['agents']]
    if mode == 'busy':
        active: list[list[str | int | None]] = [['turn', 252], ['task', 1536]]
        rows[:2] = active[:len(rows)]
    view = dict(at=at, until=at+5, state=mode, mode='A' if mode == 'busy' else 'C',
                rows=rows, titles=[None]*len(rows), gateway=int(mode == 'busy'),
                cron=[0]*len(rows), cron_titles=[None]*len(rows),
                today=14, waiting=3, notice=None,
                events=[[at-130, 0, 'claimed'], [at-610, len(rows)-1, 'completed'],
                        [at-990, 0, 'completed']],
                history=[[at-i, rng.randrange(14, 53), 57+i//90, rng.randrange(200000, 2300000),
                          rng.randrange(9000, 480000)] for i in range(600, -1, -2)])
    if mode == 'busy' and len(rows) >= 3:
        view['cron'][:2] = [1, 1]
        view['work'] = [[3, [['turn', 252, None], ['turn', 125, None], ['cron', 48, None]]],
                        [2, [['task', 1536, None], ['cron', 360, None]]],
                        *[[0, []] for _ in rows[2:]]]
    return view


def page(cfg, mode=None):
    data = {k: cfg[k] for k in ('host', 'location', 'timezone', 'show_titles', 'brand')}
    data['codes'] = sorted(JMA_CODES)
    data['names'] = list(cfg['agents'].values())
    data['avatars'] = [cfg['avatars'].get(profile) for profile in cfg['agents']]
    data['demo'] = demo(cfg, mode) if mode else None
    template = (HERE / 'display.html').read_text(encoding='utf-8')
    template = template.replace('/*STYLE*/', (HERE / 'display.css').read_text(encoding='utf-8'))
    template = template.replace('<!--LANDSCAPE-->', (HERE / 'landscape.html').read_text(encoding='utf-8'))
    return template.replace('/*SETTINGS*/', json.dumps(data).replace('<', r'\u003c'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['busy', 'idle'])
    parser.add_argument('output', type=Path)
    parser.add_argument('--config', type=Path, default=EXAMPLE)
    args = parser.parse_args()
    try:
        html = page(load(args.config), args.mode)
        with args.output.open('x', encoding='utf-8') as out:
            out.write(html)
    except (OSError, ValueError, RecursionError):
        parser.error('check settings and supply a new output path')