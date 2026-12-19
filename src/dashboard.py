"""Validate settings and render a self-contained demo or local kiosk page."""
import argparse
import hashlib
import json
import os
import random
import re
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


def load(path):
    cfg = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique)
    keys = {'host', 'location', 'latitude', 'longitude', 'timezone', 'agents',
            'other_profiles', 'boards', 'interfaces', 'show_titles'}
    defaults: dict = dict(locale='en', brand='Waffle Display', avatars={}, display=':90', outputs={'DP-1': 60},
                          cron_names={}, activity_aliases={})
    if (not isinstance(cfg, dict) or cfg.keys() - defaults.keys() != keys
            or type(cfg['show_titles']) is not bool):
        raise ValueError('settings')
    cfg = defaults | cfg
    if cfg['locale'] not in ('en', 'ja'):
        raise ValueError('locale')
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
    for key, limit in [('latitude', 90), ('longitude', 180)]:
        if type(cfg[key]) not in (int, float) or not -limit <= cfg[key] <= limit:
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
        active: list[list[str | int | None]] = [['turn', 252], ['task', 1536], ['gateway', None]]
        rows[:3] = active[:len(rows)]
    return dict(at=at, until=at+5, state=mode, mode='A' if mode == 'busy' else 'C',
                rows=rows, titles=[None]*len(rows), gateway=int(mode == 'busy'),
                cron=[0]*len(rows), cron_titles=[None]*len(rows),
                today=14, waiting=3, notice=None,
                events=[[at-130, 0, 'claimed'], [at-610, len(rows)-1, 'completed'],
                        [at-990, 0, 'completed']],
                history=[[at-i, rng.randrange(14, 53), 57+i//90, rng.randrange(200000, 2300000),
                          rng.randrange(9000, 480000)] for i in range(600, -1, -2)])


def page(cfg, mode=None):
    data = {k: cfg[k] for k in ('host', 'location', 'timezone', 'show_titles', 'brand')}
    data['names'] = list(cfg['agents'].values())
    data['avatars'] = [cfg['avatars'].get(profile) for profile in cfg['agents']]
    data['demo'] = demo(cfg, mode) if mode else None
    template = (HERE / 'display.html').read_text(encoding='utf-8')
    template = template.replace('/*STYLE*/', (HERE / 'display.css').read_text(encoding='utf-8'))
    template = template.replace('LANGUAGE', cfg['locale']).replace(
        '<!--LANDSCAPE-->', (HERE / 'landscape.html').read_text(encoding='utf-8'))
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