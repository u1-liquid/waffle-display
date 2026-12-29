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
import secrets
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


def turns(path, now, profile, show_titles):
    with database(path) as db:
        starts = {}
        key = 'conversation_id' if any(c[1] == 'conversation_id' for c in db.execute(
            'pragma table_info(session_turn_leases)')) else 'NULL'
        for conversation, start, end in db.execute(f'''SELECT {key},acquired_at,expires_at
                FROM session_turn_leases ORDER BY acquired_at,1 COLLATE BINARY'''):
            if not timestamp(start) <= now or not start < timestamp(end) <= now+301 or 0 < end-now <= 60:
                raise ValueError
            if end > now:
                if conversation in starts and starts[conversation] != start:
                    raise ValueError
                starts[conversation] = start
                if len(starts) > 9999:
                    raise ValueError
        metadata = {}
        if starts and key != 'NULL':
            try:
                rows = db.execute('''SELECT l.conversation_id,s.source,s.chat_type,s.chat_id,s.thread_id,s.session_key,
                    CASE WHEN ? AND lower(trim(s.source)) <> 'cron'
                         AND length(cast(s.title as blob)) BETWEEN 1 AND 1024 THEN s.title END
                    FROM session_turn_leases l JOIN sessions s ON s.id=l.conversation_id COLLATE BINARY
                    WHERE l.expires_at>? AND s.profile_name=? COLLATE BINARY
                    AND typeof(l.conversation_id)='text' AND typeof(s.id)='text'
                    AND length(trim(l.conversation_id))>0 AND instr(l.conversation_id,char(0))=0
                    AND s.hidden=0 AND s.archived=0 AND s.ended_at IS NULL
                    AND s.auto_archived=0 AND s.expiry_finalized=0 AND s.parent_session_id IS NULL
                    LIMIT 10000''', (show_titles, now, profile)).fetchall()
                if len(rows) < 10000:
                    for conversation, source, kind, chat, thread, session, title in rows:
                        scheduled = isinstance(source, str) and source.strip().lower() == 'cron'
                        if conversation in metadata:
                            # Repeated joins cannot authorize a title, but can agree on cron provenance.
                            metadata[conversation] = (None, False, scheduled and metadata[conversation][2])
                        elif scheduled or not consistent_identity(source, kind, chat, thread, session):
                            metadata[conversation] = (None, False, scheduled)
                        else:
                            metadata[conversation] = (encode_title(title), kind is not None, False)
            except ERRORS:
                metadata.clear()  # A missing title does not invalidate the lease.
        return [(key, start, *metadata.get(key, (None, False, False))) for key, start in starts.items()]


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
                    runs.append((started, job, pid, ticks, claimed))
                except ERRORS:
                    valid = False
        history = [(started, 'cron_started', job) for started, job, *_ in nsmallest(
            3, runs, key=lambda run: (-run[0], run[1])) if started >= now-86400]
        try:
            history.extend(_cron_history(db, now))
        except ERRORS:
            pass  # Optional history must not discard verified live jobs.
    return runs, history, valid


def claim_token(value):
    return (isinstance(value, str) and bool(value) and value.strip() == value
            and not any(unicodedata.category(c) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp') for c in value))


def manual_claim(profile, task_lock, run_lock, task_pid, run_pid, expiry, run_expiry, goal_mode, workflow, scheduled):
    if not claim_token(profile):
        return False
    expected = 'manual:' + profile
    return (isinstance(task_lock, str) and isinstance(run_lock, str)
            and task_lock == expected and run_lock == expected
            and task_pid is None and run_pid is None
            and type(run_expiry) is type(expiry) and run_expiry == expiry
            and type(goal_mode) is int and goal_mode == 0
            and workflow is None and scheduled is None)


def corroborated_late_heartbeat(db, task, run, start, beat):
    if type(task) is not str or not task or type(run) is not int or type(beat) is not int:
        return False
    exact, bad = db.execute('''
        SELECT count(*) FILTER(WHERE typeof(created_at)='integer' AND created_at=?),
               count(*) FILTER(WHERE typeof(created_at)<>'integer' OR created_at<? OR created_at>?)
        FROM task_events
        WHERE typeof(task_id)='text' AND task_id=? COLLATE BINARY
          AND typeof(run_id)='integer' AND run_id=?
          AND typeof(kind)='text' AND kind='heartbeat' COLLATE BINARY''',
        (beat, start, beat, task, run)).fetchone()
    return exact >= 1 and bad == 0


def board(path, now, midnight, roster, other_profiles=(), aliases=None, show_titles=False):
    work = {}
    with database(path) as db:
        valid = not db.execute('''SELECT 1 FROM task_runs r WHERE r.status='running'
              AND r.ended_at IS NULL AND NOT EXISTS (SELECT 1 FROM tasks t
              WHERE t.id=r.task_id AND t.current_run_id=r.id AND t.status='running') LIMIT 1''').fetchone()
        task_cols = {col[1] for col in db.execute('PRAGMA table_info(tasks)')}
        run_cols = {col[1] for col in db.execute('PRAGMA table_info(task_runs)')}
        has_title = show_titles and 'title' in task_cols
        title_col = ("CASE WHEN typeof(t.title)='text' AND length(cast(t.title as blob)) BETWEEN 1 AND 1024 "
                     "THEN cast(t.title as blob) END") if has_title else 'NULL'
        has_created = 'created_at' in task_cols
        has_locks = 'claim_lock' in task_cols and 'claim_lock' in run_cols
        partial_locks = ('claim_lock' in task_cols) != ('claim_lock' in run_cols)
        has_run_expiry = 'claim_expires' in run_cols
        has_pids = 'worker_pid' in task_cols and 'worker_pid' in run_cols
        partial_pids = ('worker_pid' in task_cols) != ('worker_pid' in run_cols)
        has_manual = (has_locks and has_run_expiry and has_pids
                      and {'goal_mode', 'workflow_template_id', 'scheduled_until'} <= task_cols)
        claim_cols = ','.join((
            't.created_at' if has_created else 'NULL',
            't.claim_lock' if 'claim_lock' in task_cols else 'NULL',
            'r.claim_lock' if 'claim_lock' in run_cols else 'NULL',
            't.worker_pid' if 'worker_pid' in task_cols else 'NULL',
            'r.worker_pid' if 'worker_pid' in run_cols else 'NULL',
            'r.claim_expires' if has_run_expiry else 'NULL',
            't.goal_mode' if 'goal_mode' in task_cols else 'NULL',
            't.workflow_template_id' if 'workflow_template_id' in task_cols else 'NULL',
            't.scheduled_until' if 'scheduled_until' in task_cols else 'NULL',
        ))
        for (owner, expiry, beat, profile, start, running, raw_title, task, run,
             created, task_lock, run_lock, task_pid, run_pid, run_expiry, goal_mode, workflow, scheduled) in db.execute(f'''
                SELECT t.assignee,t.claim_expires,t.last_heartbeat_at,r.profile,r.started_at,
                       r.status='running' AND r.ended_at IS NULL AND count(*) OVER (PARTITION BY t.id)=1,
                       {title_col},t.id,r.id,{claim_cols}
                FROM tasks t LEFT JOIN task_runs r ON t.current_run_id=r.id COLLATE BINARY AND t.id=r.task_id COLLATE BINARY
                WHERE t.status='running' ORDER BY r.started_at,t.id,r.id'''):
            if not running or owner != profile or not claim_token(profile):
                valid = False
                continue
            expiry = timestamp(expiry)
            start = timestamp(start)
            last = start if beat is None else timestamp(beat)
            if (not (start < expiry <= now+901 and start <= last <= now)
                    or (has_created and not timestamp(created) <= start)):
                valid = False
                continue
            is_manual = (has_manual
                         and manual_claim(profile, task_lock, run_lock, task_pid, run_pid,
                                          expiry, run_expiry, goal_mode, workflow, scheduled))
            if (partial_locks or partial_pids
                    or (has_run_expiry and not (type(run_expiry) is type(expiry) and run_expiry == expiry))
                    or (has_locks and (not claim_token(task_lock) or task_lock != run_lock
                                       or (task_lock.lower().startswith('manual:') and not is_manual)))
                    or (has_pids and not is_manual and not (
                        task_pid == run_pid and (task_pid is None or (type(task_pid) is int and task_pid > 0))))):
                valid = False
                continue
            if last > expiry:
                if not (is_manual and type(expiry) is int and expiry < beat <= now
                        and corroborated_late_heartbeat(db, task, run, start, beat)):
                    valid = False
                continue
            if expiry <= now:
                continue
            if now-last > 180 and not is_manual:
                valid = False
                continue
            title = encode_title(raw_title.decode('utf-8', 'surrogateescape')) if raw_title and profile in roster else None
            work.setdefault(profile, []).append(('task', min(604800, int(now-start)), title, (path, task, run, start)))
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
        self.previous_net = self.last = self.previous_cpu = None
        self.history = deque(maxlen=301)
        self.active_keys = {}
        self.watermark = self.identity = None
        self.last_stamp = 0.0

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
            self.previous_cpu = None
            self.history.clear()
        self.previous_net, rates = network(self.previous_net, tick-mono if continuous else 0, self.cfg['interfaces'])
        midnight = datetime.fromtimestamp(now, self.zone).replace(hour=0, minute=0, second=0, microsecond=0, fold=0).timestamp()
        work, kanban_events, cron_events, leases = {}, [], [], {}
        other_profiles = set(self.cfg['other_profiles'])
        aliases = self.cfg.get('activity_aliases', {})
        complete = True
        for profile in self.profiles:
            directory = self.root if profile == 'default' else self.root/'profiles'/profile
            try:
                leases[profile] = turns(directory/'state.db', now, profile,
                                        self.cfg['show_titles'] and profile in self.roster)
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
                for owner, items in tasks.items():
                    work.setdefault(owner, []).extend(items)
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
        consistent = aggregate == sum(count for count, _ in scoped.values())
        for profile in self.profiles:
            count, placeholders = scoped.get(profile, (0, []))
            directory = self.root if profile == 'default' else self.root/'profiles'/profile
            try:
                runs, hist, valid = cron_ledger(directory/'cron'/'executions.db', now, wedged)
            except ERRORS:
                runs, hist, valid = [], [], False
            complete &= valid and len(runs) >= len(placeholders)
            who = resolve_owner(profile, self.roster, other_profiles, aliases)
            job_names = self.cfg['cron_names'].get(profile, {}) if self.cfg['show_titles'] else {}
            items = work.get(profile, [])
            has_task = bool(items)
            active = leases.get(profile, [])
            for conversation, start, title, remote, scheduled in active:
                # Cron leases corroborate activity; only the ledger identifies attempts.
                if scheduled and runs:
                    continue
                if has_task or not consistent or (count and not (remote and count == len(active) and not placeholders)):
                    title = None
                items.append(('turn', min(604800, int(now-start)), title, (conversation, start)))
            if not items and count > len(placeholders):
                items.append(('gateway', None, None, self.identity))
            if profile in self.roster:
                i = self.roster.index(profile)
                cron[i] = len(runs)
                for attempt in sorted(runs):
                    start, job = attempt[:2]
                    items.append(('cron', min(604800, int(now-start)), encode_title(job_names.get(job)), attempt))
                if runs and len(items) == 1:
                    cron_titles[i] = items[0][2]
            else:
                other_cron += len(runs)
            if items or runs:
                work[profile] = items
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
        rows, groups, work_keys = [], [], []
        active_keys = {}
        for i, profile in enumerate(self.roster):
            items = work.get(profile, [])
            visible, keys = [], []
            # 照合元は収集側だけに留め、表示中の作業にだけ乱数を割り当てる。
            for kind, seconds, title, identity in items[:3]:
                key = (profile, kind, identity)
                if key in active_keys:
                    key = (key, len(keys))
                token = self.active_keys.get(key) or secrets.token_urlsafe(12)
                active_keys[key] = token
                keys.append(token)
                visible.append([kind, seconds, title if complete else None])
            rows.append(visible[0][:2] if visible else rest)
            if visible and visible[0][0] == 'turn':
                labels[i] = visible[0][2]
            groups.append([len(items), visible])
            work_keys.append(keys)
        self.active_keys = active_keys
        merged = nsmallest(3, kanban_events + cron_events, key=event_sort_key)
        events = [[int(when), who, kind] if title is None else [int(when), who, kind, title]
                  for when, kind, who, title, _, _ in merged]
        self.last = now, tick, until
        self.previous_cpu, cpu, memory = resources(self.previous_cpu)
        while self.history and self.history[0][0] < now-600:
            self.history.popleft()
        self.history.append([int(now), cpu, memory, *rates])
        return dict(state=state, gateway=aggregate, titles=labels, rows=rows, work=groups, work_keys=work_keys,
                    cron=cron, cron_titles=cron_titles, other_cron=other_cron,
                    until=until, at=now, mode='C' if state == 'idle' else 'A', today=today, waiting=waiting,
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
