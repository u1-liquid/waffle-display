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
CONFIG = Path('/etc/waffle/config.json')
SENSITIVE = (
    r'@|[<>]|://|www\.|(?:https?|file|mailto|data|javascript):|[a-z0-9-]+\.[a-z]{2,}(?![a-z])|'
    r'(?:[0-9][ ().+-]*){9}|(?:[0-9]{1,3}\.){3}[0-9]{1,3}|〒|[0-9]{3}-[0-9]{4}|'
    r'password|passwd|passphrase|secret|token|credential|bearer|authorization|cookie|private[ _-]?key|api[ _-]?key|'
    r'(?:認証|ログイン|ワンタイム|確認)\s*コード|(?:pass|log[ _-]?in|one[ _-]?time|verification|auth)[ _-]?code|'
    r'basic\s+[a-z0-9+/]{2}[a-z0-9+/=]{2}|(?:pin|otp)\s*[0-9]|(?:pwd|key|auth|pin|otp|鍵)\s*[:=]|'
    r'(?:^|[^a-z0-9])sk-|xox[a-z]-|gh[pousr]_|github_pat_|AKIA|AIza|eyJ[\w-]+\.|[a-z0-9_/-]{32,}|'
    r'[0-9]+丁目|[0-9]+番地|[都道府県][一-龯]{1,8}[市区郡]|'
    r'秘密|認証情報|暗証|パスワード|トークン|個人情報|氏名|住所|電話番号|連絡先|生年月日|マイナンバー|家族|通院|'
    r'[一-龯]{1,5}(?:さん|様|太郎|花子)|(?:^|[^a-z])dm(?![a-z])'
)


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
    if not isinstance(cfg, dict) or cfg.keys() != keys or type(cfg['show_titles']) is not bool:
        raise ValueError('settings')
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
    for label in [cfg['host'], cfg['location'], *agents.values()]:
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
                today=14, waiting=3, notice=None,
                events=[[at-130, 0, 'claimed'], [at-610, len(rows)-1, 'completed'],
                        [at-990, 0, 'completed']],
                history=[[at-i, rng.randrange(14, 53), 57+i//90, rng.randrange(200000, 2300000),
                          rng.randrange(9000, 480000)] for i in range(600, -1, -2)])


def page(cfg, mode=None):
    data = {k: cfg[k] for k in ('host', 'location', 'timezone', 'show_titles')}
    data['names'] = list(cfg['agents'].values())
    data['sensitive'] = SENSITIVE
    data['demo'] = demo(cfg, mode) if mode else None
    template = (HERE / 'display.html').read_text(encoding='utf-8')
    return template.replace('/*SETTINGS*/', json.dumps(data).replace('<', r'\u003c'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['busy', 'idle'])
    parser.add_argument('output', type=Path)
    parser.add_argument('--config', type=Path, default=HERE / 'config.example.json')
    args = parser.parse_args()
    try:
        html = page(load(args.config), args.mode)
        with args.output.open('x', encoding='utf-8') as out:
            out.write(html)
    except (OSError, ValueError, RecursionError):
        parser.error('check settings and supply a new output path')