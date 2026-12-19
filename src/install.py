"""Install console definitions without provisioning or enabling services."""
import grp
import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys
import tempfile

import dashboard


UNITS = ('waffle-collector@.service', 'waffle-display.service',
         'waffle-weather.service', 'waffle-weather.timer')


def install():
    root = Path(os.environ.get('DESTDIR', '/')).resolve(strict=True)
    repo = root/'opt/waffle'
    live = root == Path('/')
    if Path.cwd() != repo or dashboard.HERE != repo/'src' or (live and os.geteuid() != 0):
        sys.exit('Run sudo make install in the root-owned /opt/waffle checkout')
    manager = root/'usr/bin/systemctl'
    if not live and manager.resolve(strict=True) != manager:
        sys.exit('Staged installs require a local service manager fixture')

    def private(path, group, mode):
        info = path.lstat()
        if (info.st_mode != mode or info.st_uid != os.geteuid()
                or live and info.st_gid != grp.getgrnam(group).gr_gid
                or {'system.posix_acl_access', 'system.posix_acl_default'}.intersection(os.listxattr(path))):
            sys.exit(f'Check ownership, permissions and ACLs: {path}')

    settings = root/'etc/waffle'
    private(settings, 'waffle-config', stat.S_IFDIR | 0o750)
    private(settings/'config.json', 'waffle-config', stat.S_IFREG | 0o640)
    cfg = dashboard.load(settings/'config.json')
    portraits = settings/'avatars'
    if portraits.exists() or portraits.is_symlink():
        private(portraits, 'waffle-kiosk', stat.S_IFDIR | 0o750)
        for path in portraits.iterdir():
            private(path, 'waffle-kiosk', stat.S_IFREG | 0o640)

    targets = {repo/'deploy'/name: root/'etc/systemd/system'/name for name in UNITS}
    targets[repo/'deploy/waffle-display.pam'] = root/'etc/pam.d/waffle-display'
    scripts = ('dashboard.py', 'kiosk.py', 'status.py', 'weather.py')
    runtime = [repo/'src'/name for name in (*scripts, 'display.html', 'display.css', 'landscape.html')]
    directories = (repo.parent, repo, repo/'src', repo/'deploy')
    for path in (*directories, *runtime, *targets, repo/'Makefile', repo/'src/install.py'):
        info = path.lstat()
        if path in directories:
            accessible = stat.S_ISDIR(info.st_mode) and info.st_mode & 0o055 == 0o055
        else:
            accessible = stat.S_ISREG(info.st_mode) and info.st_mode & 0o044 == 0o044 and info.st_size > 0
        if (not accessible or info.st_uid != os.geteuid() or info.st_mode & 0o022
                or 'system.posix_acl_access' in os.listxattr(path)):
            sys.exit(f'Check checkout ownership, permissions and ACLs: {path}')
    for source, target in targets.items():
        if not source.read_text().strip():
            sys.exit(f'Invalid definition: {source}')
        if target.resolve() != target or target.is_symlink() or (target.exists() and not target.is_file()):
            sys.exit(f'Check existing unit, mask or PAM file: {target}')
        if not target.parent.is_dir():
            sys.exit(f'Missing directory: {target.parent}')
    for name in scripts:
        path = repo/'src'/name
        compile(path.read_bytes(), str(path), 'exec')
    dashboard.page(cfg)
    subprocess.run(['/usr/bin/systemd-analyze', 'verify', '--generators=no', '--man=no',
                    *(repo/'deploy'/name for name in UNITS)], check=True)

    listing = subprocess.check_output([manager, 'list-units', '--state=active', '--plain', '--full',
                                       '--no-legend', '--no-pager', 'waffle-*.service', 'waffle-weather.timer'], text=True)
    active = {line.split()[0] for line in listing.splitlines() if line.strip()}
    collectors = [name for name in active if name.startswith('waffle-collector@')]
    if 'waffle-collector.service' in active or len(collectors) > 1:
        sys.exit('Migrate the old collector or resolve duplicate collectors first')
    if live:
        for executable in ('/usr/bin/google-chrome-stable', '/usr/lib/xorg/Xorg',
                           '/usr/bin/xauth', '/usr/bin/xrandr', '/usr/bin/xset'):
            if not os.access(executable, os.X_OK):
                sys.exit(f'Missing executable: {executable}')
        readers = grp.getgrnam('waffle-config').gr_gid
        feed = grp.getgrnam('waffle-read').gr_gid
        kiosk = grp.getgrnam('waffle-kiosk').gr_gid
        grp.getgrnam('waffle-weather')
        users = ['waffle-kiosk', 'waffle-weather']
        if collectors:
            users.append(collectors[0].removeprefix('waffle-collector@').removesuffix('.service'))
        for user in users:
            account = pwd.getpwnam(user)
            groups = os.getgrouplist(user, account.pw_gid)
            if (not account.pw_uid or readers not in groups or user != 'waffle-kiosk' and kiosk in groups
                    or user == 'waffle-weather' and feed in groups):
                sys.exit(f'Check service account and group membership: {user}')

    for source, target in targets.items():
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
            try:
                out.write(source.read_bytes())
                out.flush()
                os.fchmod(out.fileno(), 0o644)
                os.replace(out.name, target)
            finally:
                Path(out.name).unlink(missing_ok=True)
    subprocess.run([manager, 'daemon-reload'], check=True)
    for unit in [*collectors, 'waffle-display.service', 'waffle-weather.timer']:
        if unit in active:
            subprocess.run([manager, 'try-restart', unit], check=True)


if __name__ == '__main__':
    install()
