"""Read local Hermes metadata, never messages or task bodies."""
import base64
from collections import deque
from contextlib import closing, contextmanager
import ctypes
from datetime import datetime, timezone
from heapq import nsmallest
import json
import math
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
import struct
from threading import Event
import time
import unicodedata
from zoneinfo import ZoneInfo

from dashboard import CONFIG, load, publish, unique

ERRORS = (ValueError, TypeError, KeyError, OSError, sqlite3.Error, OverflowError, RecursionError)
NET_DEV = Path('/proc/1/net/dev')
FEED = Path('/run/waffle-feed')
LABEL = re.compile(r'[\w -]{1,18}')
END_KINDS = frozenset({'completed', 'cron_completed', 'cron_failed'})


def restrict_writes(directory):
    # Landlock ABI 3: even SQLite WAL shared memory must remain read-only.
    if os.uname().machine != 'x86_64':
        raise OSError
    libc = ctypes.CDLL(None, use_errno=True)
    rights = ctypes.c_uint64(2 | sum(1 << n for n in range(4, 15)))
    rules = libc.syscall(444, ctypes.byref(rights), 8, 0)
    if rules < 0:
        raise OSError
    try:
        fd = os.open(directory, os.O_PATH | os.O_DIRECTORY)
        try:
            rule = (ctypes.c_uint64 * 2)(2 | 32 | 256 | 16384, fd)
            if (libc.syscall(445, rules, 1, rule, 0) or libc.prctl(38, 1, 0, 0, 0)
                    or libc.syscall(446, rules, 0)):
                raise OSError
        finally:
            os.close(fd)
    finally:
        os.close(rules)


def active_work(root, identity, profile, deadline):
    pid, ticks = identity
    path = root/'gateway.sock'
    info = path.lstat()
    if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise ValueError
    request = {'protocol': 1, 'id': 1, 'verb': 'active-work'}
    if profile is not None:
        request['params'] = {'profile': profile}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(deadline-time.monotonic())
        conn.connect(str(path))
        peer, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if peer != pid or uid != os.getuid():
            raise ValueError
        fields = Path(f'/proc/{peer}/stat').read_bytes().rsplit(b')', 1)[-1].split()
        if len(fields) < 20 or int(fields[19]) != ticks:
            raise ValueError
        conn.settimeout(deadline-time.monotonic())
        conn.sendall(json.dumps(request).encode()+b'\n')
        raw = bytearray()
        while not raw.endswith(b'\n'):
            conn.settimeout(deadline-time.monotonic())
            chunk = conn.recv(65536)
            if not chunk or len(raw)+len(chunk) > 524289:
                raise ValueError
            raw.extend(chunk)
    frame = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
    if (not isinstance(frame, dict) or frame.get('ok') is not True
            or any(type(frame.get(k)) is not int or frame[k] != 1 for k in ('protocol', 'id'))):
        raise ValueError
    result = frame.get('result')
    if (not isinstance(result, dict) or type(result.get('pid')) is not int or result['pid'] != pid
            or result.get('profile') != profile):
        raise ValueError
    count, units = result.get('active_agents'), result.get('active_work')
    if (type(count) is not int or not 0 <= count <= 9999 or not isinstance(units, list)
            or len(units) > 9999 or (profile is not None and count != len(units))
            or any(not isinstance(u, dict) or not isinstance(u.get('kind'), str) or not u['kind'] for u in units)
            or time.monotonic() >= deadline):
        raise ValueError
    return max(count, len(units)), [u for u in units if u['kind'] == 'cron']


@contextmanager
def database(path):
    # Immutable reads miss uncheckpointed WAL changes. Reject ambiguous transitions.
    wal = path.with_name(path.name+'-wal')
    journal = path.with_name(path.name+'-journal')
    before = path.stat()
    live = wal.exists()
    if journal.exists() or (live and not path.with_name(path.name+'-shm').exists()):
        raise ValueError
    uri = path.absolute().as_uri()+'?mode=ro'+('' if live else '&immutable=1')
    with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
        db.execute('pragma query_only=on')
        db.execute('pragma trusted_schema=off')
        db.execute('pragma temp_store=memory')
        db.execute('begin')
        yield db
    after = path.stat()
    if (before.st_ino != after.st_ino or journal.exists() or live != wal.exists()
            or (not live and before.st_ctime_ns != after.st_ctime_ns)):
        raise ValueError


def timestamp(value):
    if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
        raise ValueError
    return value


def encode_title(title):
    if not isinstance(title, str) or not 1 <= len(title) <= 256 or title.strip() != title:
        return None
    if any(unicodedata.category(c) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp') and c != '\u200d' for c in title):
        return None
    if not re.sub('[\u200d\ufe00-\ufe0f]', '', title).strip():
        return None
    return base64.b64encode(title[:48].rstrip().encode()).decode('ascii')


def consistent_identity(source, kind, chat, thread, key):
    if not isinstance(source, str) or not source.strip():
        return False
    if kind is chat is thread is key is None:
        return source != 'slack'
    parts = [source, kind, chat] + ([] if thread is None else [thread])
    if not isinstance(key, str) or not all(isinstance(v, str) and re.fullmatch(r'[^:\s\x00-\x1f]+', v) for v in parts):
        return False
    if source == 'slack' and thread is not None and not re.fullmatch(r'[1-9][0-9]{9}\.[0-9]{6}', thread):
        return False
    fields = key.split(':')
    if fields[:4] != ['agent', 'main', source, kind]:
        return False
    return fields[4:] == parts[2:] or (fields[5:] == parts[2:] and bool(re.fullmatch(r'[^\s\x00-\x1f]+', fields[4])))


def turns(path, now, profile):
    with database(path) as db:
        starts = []
        for start, end in db.execute('select acquired_at,expires_at from session_turn_leases'):
            if not timestamp(start) <= now or not start < timestamp(end) <= now+301 or 0 < end-now <= 60:
                raise ValueError
            if end > now:
                starts.append(start)
        if len(starts) == 1 and profile is not None:
            try:
                rows = db.execute('''SELECT s.source,s.chat_type,s.chat_id,s.thread_id,s.session_key,
                    CASE WHEN lower(trim(s.source)) <> 'cron'
                         AND length(cast(s.title as blob)) BETWEEN 1 AND 1024 THEN s.title END
                    FROM session_turn_leases l JOIN sessions s ON s.id=l.conversation_id COLLATE BINARY
                    WHERE l.expires_at>? AND s.profile_name=? COLLATE BINARY
                    AND typeof(l.conversation_id)='text' AND typeof(s.id)='text'
                    AND length(trim(l.conversation_id))>0 AND instr(l.conversation_id,char(0))=0
                    AND s.hidden=0 AND s.archived=0 AND s.ended_at IS NULL
                    AND s.auto_archived=0 AND s.expiry_finalized=0 AND s.parent_session_id IS NULL
                    LIMIT 2''', (now, profile)).fetchall()
                if len(rows) == 1 and consistent_identity(*rows[0][:5]):
                    return starts[0], (encode_title(rows[0][5]), rows[0][1] is not None)
            except ERRORS:
                pass  # A missing title does not invalidate the lease.
        return min(starts, default=None), None


def resolve_owner(profile, roster, other_profiles=(), aliases=None):
    if not isinstance(profile, str) or not profile:
        return None
    if profile in roster:
        return roster.index(profile)
    if profile in other_profiles:
        alias = (aliases or {}).get(profile)
        if isinstance(alias, str) and LABEL.fullmatch(alias) and alias.strip():
            return alias
        return -1
    return None


def event_sort_key(item):
    when, kind, _, _, tie_a, tie_b = item
    return (-when, kind not in END_KINDS, kind, tie_a, tie_b)


def cron_time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError
    return timestamp(stamp.timestamp())


def _cron_history(db, now):
    # Filter by calendar date with room for UTC offsets. SQLite date functions
    # round fractional seconds, so rank the actual instants before limiting.
    floor = datetime.fromtimestamp(now - 2*86400, timezone.utc).date().isoformat()

    def event_time(claim, start, finish, ending):
        try:
            claimed = cron_time(claim) if claim is not None else 0
            started = cron_time(start) if start is not None else None
            finished = cron_time(finish) if finish is not None else None
        except ERRORS:
            return None
        if not claimed <= (started or claimed) <= (finished or now) <= now:
            return None
        return finished if ending else started

    db.create_function('event_time', 4, event_time)
    return db.execute('''
        WITH phases(ending) AS (VALUES(0),(1))
        SELECT event_time(claimed_at, started_at, finished_at, ending) AS instant,
               CASE WHEN ending THEN 'cron_' || status ELSE 'cron_started' END AS kind, job_id
        FROM executions CROSS JOIN phases
        WHERE handoff_pending=0 AND typeof(job_id)='text' AND trim(job_id)<>''
          AND (started_at>=:floor OR finished_at>=:floor)
          AND status IN ('completed','failed','cancelled','unknown')
          AND ((ending=0 AND started_at>=:floor) OR (ending=1 AND finished_at>=:floor
               AND (status='failed' OR (status='completed' AND started_at IS NOT NULL))))
          AND instant BETWEEN :since AND :now
        ORDER BY instant DESC, ending DESC, kind, job_id LIMIT 3''',
        dict(floor=floor, since=now-86400, now=now)).fetchall()


def cron_ledger(path, now, wedged):
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError
    except FileNotFoundError:
        return [], [], True  # Homes without cron history have no ledger.
    runs = []
    valid = wedged is not None
    with database(path) as db:
        if wedged is not None:
            for job, pid, ticks, claim, start, progress, finished, pending, state in db.execute('''
                    SELECT job_id,pid,process_started_at,claimed_at,started_at,progress_at,
                           finished_at,handoff_pending,status FROM executions
                    WHERE status IS NULL OR status NOT IN ('claimed','completed','failed','unknown','cancelled','missed')
                    LIMIT 10000'''):
                if len(runs) >= 9999:
                    raise ValueError
                try:
                    if (state != 'running' or pending != 0 or finished is not None
                            or not isinstance(job, str) or not job.strip() or (job, pid) in wedged
                            or type(pid) is not int or pid <= 0 or type(ticks) is not int or ticks <= 0):
                        raise ValueError
                    claimed, started = cron_time(claim), cron_time(start)
                    last = claimed if progress is None else cron_time(progress)
                    if not (claimed <= started <= now and claimed <= last <= now and now-last < 7200):
                        raise ValueError
                    fields = Path(f'/proc/{pid}/stat').read_bytes().rsplit(b')', 1)[-1].split()
                    if len(fields) < 20 or fields[0] not in (b'R', b'S', b'D', b'I') or int(fields[19]) != ticks:
                        raise ValueError
                    runs.append((started, job))
                except ERRORS:
                    valid = False
        history = [(started, 'cron_started', job) for started, job in nsmallest(
            3, runs, key=lambda run: (-run[0], run[1])) if started >= now-86400]
        try:
            history.extend(_cron_history(db, now))
        except ERRORS:
            pass  # Optional history must not discard verified live jobs.
    return runs, history, valid


def board(path, now, midnight, roster, other_profiles=(), aliases=None, show_titles=False):
    work = {}
    with database(path) as db:
        valid = not db.execute('''SELECT 1 FROM task_runs r WHERE r.status='running'
              AND r.ended_at IS NULL AND NOT EXISTS (SELECT 1 FROM tasks t
              WHERE t.id=r.task_id AND t.current_run_id=r.id AND t.status='running') LIMIT 1''').fetchone()
        for owner, expiry, beat, profile, start, running in db.execute('''
                SELECT t.assignee,t.claim_expires,t.last_heartbeat_at,r.profile,r.started_at,
                       r.status='running' AND r.ended_at IS NULL
                FROM tasks t LEFT JOIN task_runs r ON t.current_run_id=r.id AND t.id=r.task_id
                WHERE t.status='running' '''):
            if (not running or owner != profile or not profile or not now < timestamp(expiry) <= now+901
                    or not timestamp(start) <= now or not start <= timestamp(start if beat is None else beat) <= now
                    or now-(start if beat is None else beat) > 180):
                valid = False
                continue
            work[profile] = ['task', min(604800, int(now-start))]
        waiting, invalid = db.execute('''SELECT count(*) FILTER(WHERE status IN ('todo','ready','blocked')),
            count(*) FILTER(WHERE status IS NULL OR status NOT IN
              ('running','done','archived','todo','ready','blocked','review','triage','scheduled')
              OR (status='done' AND (completed_at IS NULL OR completed_at>?))) FROM tasks''', (now,)).fetchone()
        if invalid:
            raise ValueError
        done, = db.execute('''SELECT count(*) FROM tasks
            WHERE status IN ('done','archived') AND completed_at BETWEEN ? AND ?''', (midnight, now)).fetchone()
        latest, = db.execute('''SELECT max(t.completed_at) FROM tasks t
            JOIN task_events e ON e.task_id=t.id AND e.created_at=t.completed_at
            WHERE e.kind='completed' AND t.status IN ('done','archived')
            AND t.completed_at BETWEEN ? AND ?''', (now-5, now)).fetchone()
        has_title = show_titles and any(col[1] == 'title' for col in db.execute('PRAGMA table_info(tasks)'))
        title_col = ("CASE WHEN typeof(t.title)='text' AND length(cast(t.title as blob)) BETWEEN 1 AND 1024 "
                     "THEN cast(t.title as blob) END") if has_title else 'NULL'
        events = []
        for when, profile, kind, task_id, run_id, raw_title in db.execute(f'''
                SELECT DISTINCT e.created_at,r.profile,e.kind,e.task_id,e.run_id,{title_col}
                FROM task_events e JOIN tasks t ON t.id=e.task_id
                LEFT JOIN task_runs r ON r.task_id=t.id AND r.id=e.run_id
                WHERE typeof(e.created_at) IN ('integer','real')
                  AND e.created_at BETWEEN ? AND ? AND (e.kind='claimed' OR
                    (e.kind='completed' AND t.status IN ('done','archived') AND t.completed_at=e.created_at))
                ORDER BY e.created_at DESC, CASE e.kind WHEN 'completed' THEN 0 ELSE 1 END,
                         e.task_id, e.run_id
                LIMIT 3''', (now-86400, now)):
            when = timestamp(when)
            who = resolve_owner(profile, roster, other_profiles, aliases)
            title = encode_title(raw_title.decode('utf-8', 'surrogateescape')) if raw_title else None
            events.append((when, kind, who, title, str(task_id), '' if run_id is None else str(run_id)))
    return work, valid, waiting, done, latest, events


def resources(previous):
    cpu = memory = current = None
    try:
        with open('/proc/stat') as f:
            counters = list(map(int, f.readline().split()[1:9]))
        if len(counters) != 8 or min(counters) < 0:
            raise ValueError
        current = sum(counters), sum(counters[3:5])
        if previous and current[0] > previous[0]:
            fraction = (current[1]-previous[1])/(current[0]-previous[0])
            if 0 <= fraction <= 1:
                cpu = round(100*(1-fraction))
    except ERRORS:
        pass
    try:
        with open('/proc/meminfo') as f:
            mem = {k: int(v) for k, v, *_ in map(str.split, f) if k in ('MemTotal:', 'MemAvailable:')}
        if 0 <= mem['MemAvailable:'] <= mem['MemTotal:'] and mem['MemTotal:']:
            memory = round(100*(1-mem['MemAvailable:']/mem['MemTotal:']))
    except ERRORS:
        pass
    return current, cpu, memory


def network(previous, elapsed, interfaces):
    counters = {}
    unknown = [None, None]
    try:
        for line in NET_DEV.read_text(encoding='ascii').splitlines():
            name, _, data = line.partition(':')
            name = name.strip()
            if name not in interfaces:
                continue
            fields = data.split()
            if (name in counters or len(fields) != 16 or
                    any(not v.isdecimal() or int(v) >= 2**64 for v in fields)):
                return None, unknown
            counters[name] = int(fields[0]), int(fields[8])
    except ERRORS:
        return None, unknown
    if counters.keys() != set(interfaces):
        return None, unknown
    if not previous or not 0 < elapsed <= 4:
        return counters, unknown
    rates = []
    for i in (0, 1):
        deltas = [counters[n][i]-previous[n][i] for n in interfaces]
        rate = sum(deltas)/elapsed
        if min(deltas) < 0 or rate > 99999999999:
            return counters, unknown
        rates.append(max(1, round(rate)) if rate else 0)
    return counters, rates


class Collector:
    def __init__(self, root, cfg):
        self.root, self.cfg = root, cfg
        self.roster = list(cfg['agents'])
        self.profiles = self.roster + cfg['other_profiles']
        self.zone = ZoneInfo(cfg['timezone'])
        self.previous_net = self.last = self.idle_since = self.previous_cpu = None
        self.history = deque(maxlen=301)
        self.watermark = self.identity = None
        self.idle_stamp = self.last_stamp = 0.0

    def gateway(self, now):
        with (self.root/'gateway_state.json').open('rb') as f:
            raw = f.read(262145)
        data = json.loads(raw, object_pairs_hook=unique) if len(raw) <= 262144 else {}
        stamp = datetime.fromisoformat(data['updated_at'])
        active, served = data['active_agents'], data['served_profiles']
        identity = data['pid'], data['start_time']
        if not (stamp.tzinfo and 0 <= now-stamp.timestamp() < 90 and data['gateway_state'] == 'running'
                and type(active) is int and 0 <= active <= 9999 and isinstance(served, list)
                and sorted(served) == sorted(self.profiles) and all(type(n) is int and n > 0 for n in identity)):
            raise ValueError
        deadline = time.monotonic()+1.5
        scoped = {p: active_work(self.root, identity, p, deadline) for p in self.profiles}
        aggregate, crons = active_work(self.root, identity, None, deadline)
        wedged = set()
        for unit in crons:
            if (not isinstance(unit.get('job_id'), str) or not unit['job_id'].strip()
                    or type(unit.get('pid')) is not int or unit['pid'] <= 0 or type(unit.get('wedged')) is not bool):
                raise ValueError
            if unit['wedged']:
                wedged.add((unit['job_id'], unit['pid']))
        if self.identity != identity:
            self.idle_since = None
            self.last_stamp = 0.0
            self.identity = identity
        if stamp.timestamp() < self.last_stamp:
            raise ValueError
        self.last_stamp = stamp.timestamp()
        return aggregate, scoped, wedged

    def sample(self, now, tick):
        wall, mono, deadline = self.last or (0, 0, 0)
        continuous = (0 < tick-mono <= 4 and wall < now <= deadline and abs((now-wall)-(tick-mono)) < 1)
        if not continuous:
            self.idle_since = self.previous_cpu = None
            self.history.clear()
        self.previous_net, rates = network(self.previous_net, tick-mono if continuous else 0, self.cfg['interfaces'])
        midnight = datetime.fromtimestamp(now, self.zone).replace(hour=0, minute=0, second=0, microsecond=0, fold=0).timestamp()
        work, kanban_events, cron_events, titles = {}, [], [], {}
        other_profiles = set(self.cfg['other_profiles'])
        aliases = self.cfg.get('activity_aliases', {})
        complete = True
        for profile in self.profiles:
            directory = self.root if profile == 'default' else self.root/'profiles'/profile
            try:
                label = profile if self.cfg['show_titles'] and profile in self.roster else None
                start, titles[profile] = turns(directory/'state.db', now, label)
                if start:
                    work[profile] = ['turn', min(604800, int(now-start))]
            except ERRORS:
                complete = False
        today = waiting = latest = 0
        notice = None
        try:
            boards = self.root/'kanban'/'boards'
            if boards.exists() and any(entry.name not in self.cfg['boards'] and (entry/'kanban.db').exists()
                                       for entry in boards.iterdir()):
                raise ValueError
            for directory in [self.root, *(boards/name for name in self.cfg['boards'])]:
                tasks, valid, pending, count, end, recent = board(
                    directory/'kanban.db', now, midnight, self.roster, other_profiles, aliases, self.cfg['show_titles'])
                complete &= valid
                work.update(tasks)
                today += count
                waiting += pending
                latest = max(latest, timestamp(end) if end is not None else 0)
                kanban_events.extend(recent)
            if max(today, waiting) > 999999:
                raise ValueError
            if continuous and self.watermark is not None and latest > self.watermark and int(wall) <= latest <= now:
                notice = int(latest)
            self.watermark = max(latest, self.watermark or 0)
        except ERRORS:
            complete = False
            today = waiting = self.watermark = None
            kanban_events.clear()
        until = now+5
        aggregate, scoped, wedged = None, {}, None
        cron = [0]*len(self.roster)
        other_cron = 0
        cron_titles = [None]*len(self.roster)
        try:
            aggregate, scoped, wedged = self.gateway(now)
            until = min(until, self.last_stamp+90)
        except ERRORS:
            complete = False
        for profile in self.profiles:
            placeholders = None
            if profile in scoped:
                count, placeholders = scoped[profile]
                if count > len(placeholders):
                    work.setdefault(profile, ['gateway', None])
            directory = self.root if profile == 'default' else self.root/'profiles'/profile
            try:
                runs, hist, valid = cron_ledger(directory/'cron'/'executions.db', now, wedged)
            except ERRORS:
                complete = False
                continue
            if placeholders is not None:
                complete &= valid and len(runs) >= len(placeholders)
                if runs:
                    start, job = min(runs)
                    work.setdefault(profile, ['cron', min(604800, int(now-start))])
                    if profile in self.roster:
                        i = self.roster.index(profile)
                        cron[i] = len(runs)
                        if self.cfg['show_titles']:
                            cron_titles[i] = encode_title(self.cfg['cron_names'].get(profile, {}).get(job))
                    else:
                        other_cron += len(runs)
            who = resolve_owner(profile, self.roster, other_profiles, aliases)
            job_names = self.cfg['cron_names'].get(profile, {}) if self.cfg['show_titles'] else {}
            for when, kind, job in hist:
                title = encode_title(job_names.get(job))
                cron_events.append((when, kind, who, title, profile, job))
        if other_cron > 999999:
            other_cron = 0
            complete = False
        if not complete:
            cron_titles = [None]*len(self.roster)
        state = ('busy' if aggregate or work else 'idle') if complete else 'unknown'
        rest = ['idle', None] if complete and not aggregate else None
        labels = [None]*len(self.roster)
        if state == 'busy' and aggregate == sum(count for count, _ in scoped.values()):
            for i, profile in enumerate(self.roster):
                if titles[profile] and work[profile][0] == 'turn':
                    title, remote = titles[profile]
                    count, placeholders = scoped[profile]
                    if not count or (remote and count == 1 and not placeholders):
                        labels[i] = title
        merged = nsmallest(3, kanban_events + cron_events, key=event_sort_key)
        events = [[int(when), who, kind] if title is None else [int(when), who, kind, title]
                  for when, kind, who, title, _, _ in merged]
        self.last = now, tick, until
        if state != 'idle' or notice or (continuous and any(e[0] >= int(wall) for e in kanban_events)):
            self.idle_since = None
        elif self.idle_since is None:
            self.idle_since, self.idle_stamp = tick, self.last_stamp
        idle = self.idle_since is not None and tick-self.idle_since >= 60 and self.last_stamp > self.idle_stamp
        self.previous_cpu, cpu, memory = resources(self.previous_cpu)
        while self.history and self.history[0][0] < now-600:
            self.history.popleft()
        self.history.append([int(now), cpu, memory, *rates])
        return dict(state=state, gateway=aggregate, titles=labels, rows=[work.get(p, rest) for p in self.roster],
                    cron=cron, cron_titles=cron_titles, other_cron=other_cron,
                    until=until, at=now, mode='C' if idle else 'A', today=today, waiting=waiting,
                    notice=notice, events=events, history=list(self.history))


if __name__ == '__main__':
    try:
        restrict_writes(FEED)
        cfg = load(CONFIG)
        reader = Collector(Path.home()/'.hermes', cfg)
        stop = Event()
        while True:
            publish(FEED/'status.json', cfg, reader.sample(time.time(), time.monotonic()))
            stop.wait(2)
    except Exception:
        raise SystemExit('collector unavailable') from None
