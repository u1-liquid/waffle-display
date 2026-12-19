"""Start a dedicated local X server and Chrome for the lifetime of the console."""
import base64
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import re
import secrets
import select
import signal
import stat
import subprocess
import tempfile

from dashboard import CONFIG, load, page, revision, unique

RUNTIME = Path('/run/waffle-kiosk')
BROWSER = '/usr/bin/google-chrome-stable'


def verify_mirror(layout, outputs):
    if 'current 1920 x 1080,' not in layout:
        raise ValueError
    rates = {}
    output = None
    for line in layout.splitlines():
        if not line.startswith(' '):
            output = None
            if ' connected ' in line:
                output = line.split()[0]
                if output not in outputs or not re.match(r'^\S+ connected (primary )?1920x1080\+0\+0 ', line):
                    raise ValueError
        elif output and line.strip().startswith('1920x1080 '):
            for rate in line.split()[1:]:
                if '*' in rate:
                    rates[output] = float(rate.split('*')[0])
    if not outputs or rates.keys() != outputs.keys() or any(not abs(rates[k]-v) <= .2 for k, v in outputs.items()):
        raise ValueError


def configure(outputs):
    args = ['/usr/bin/xrandr', '--fb', '1920x1080']
    for name, rate in outputs.items():
        args += ['--output', name, '--mode', '1920x1080', '--rate', str(rate),
                 '--pos', '0x0', '--rotate', 'normal', '--scale', '1x1', '--panning', '0x0']
    subprocess.run(args, check=True, timeout=10)
    verify_mirror(subprocess.check_output(['/usr/bin/xrandr', '--query'], text=True, timeout=5), outputs)
    subprocess.run(['/usr/bin/xset', 's', 'off'], check=True, timeout=5)
    subprocess.run(['/usr/bin/xset', '-dpms'], check=True, timeout=5)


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


def bridge(cfg, status, forecast, target):
    # Only the kiosk writes stylesheets; neither upstream file is executable CSS.
    expected = revision(cfg)
    view = read_feed(status, expected, 24576)
    weather = read_feed(forecast, expected, 256)
    if not (isinstance(weather, list) and len(weather) == 7 and
            all(type(v) in (int, float) and -1e12 < v < 1e12 and math.isfinite(v) for v in weather)):
        weather = None
    data = base64.b64encode(json.dumps([view, weather]).encode()).decode('ascii')
    with tempfile.NamedTemporaryFile(dir=target.parent, mode='w', delete=False) as out:
        try:
            out.write(":root{--feeds:'"+data+"'}")
            out.flush()
            os.replace(out.name, target)
        finally:
            Path(out.name).unlink(missing_ok=True)


def terminate(signum, frame):
    raise SystemExit(0)


def main():
    if os.getuid() == 0 or Path('/sys/class/tty/tty0/active').read_text().strip() != 'tty1':
        raise SystemExit(78)
    cfg = load(CONFIG)
    signal.signal(signal.SIGTERM, terminate)
    auth = RUNTIME/'authority'
    screen = RUNTIME/'display.html'
    display = cfg['display']
    os.environ.update(HOME=str(RUNTIME), XDG_RUNTIME_DIR=str(RUNTIME), DISPLAY=display, XAUTHORITY=str(auth))
    screen.write_text(page(cfg), encoding='utf-8')
    children = []
    auth.touch(mode=0o600, exist_ok=False)
    try:
        subprocess.run(['/usr/bin/xauth', '-f', str(auth), '-q'], check=True, timeout=5,
                       input=f'add {display} MIT-MAGIC-COOKIE-1 {secrets.token_hex(16)}\n', text=True)
        if not auth.stat().st_size:
            raise ValueError
        read, write = os.pipe()
        with os.fdopen(read, 'rb', buffering=0) as ready:
            with os.fdopen(write, 'wb'):
                children.append(subprocess.Popen(['/usr/lib/xorg/Xorg', display, 'vt1', '-keeptty',
                    '-novtswitch', '-nolisten', 'tcp', '-auth', str(auth), '-displayfd', str(write),
                    '-logfile', str(RUNTIME/'Xorg.log'), '-noreset', '-nocursor'], pass_fds=(write,)))
            if not select.select([ready], [], [], 15)[0] or ready.read(8) != (display[1:]+'\n').encode():
                raise RuntimeError
        configure(cfg['outputs'])
        children.append(subprocess.Popen([BROWSER, '--kiosk', '--ozone-platform=x11',
            '--user-data-dir='+str(RUNTIME/'profile'), '--no-first-run', '--no-default-browser-check',
            '--disable-background-networking', '--disable-sync', '--disable-component-update',
            '--disable-extensions', '--noerrdialogs', '--force-device-scale-factor=1',
            '--window-position=0,0', '--window-size=1920,1080', screen.as_uri()], stdin=subprocess.DEVNULL))
        with ExitStack() as stack:
            fds = []
            for child in children:
                fd = os.pidfd_open(child.pid)
                stack.callback(os.close, fd)
                fds.append(fd)
            while True:
                bridge(cfg, Path('/run/waffle-feed/status.json'), Path('/run/waffle-weather/forecast.json'), RUNTIME/'feeds.css')
                if select.select(fds, [], [], 1)[0]:
                    break
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        for child in reversed(children):
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        auth.unlink(missing_ok=True)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('kiosk unavailable') from None
