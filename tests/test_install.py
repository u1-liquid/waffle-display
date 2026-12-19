#!/usr/bin/python3 -B
"""Exercise make install in a disposable filesystem with a recording systemctl."""
from fnmatch import fnmatchcase
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]
COLLECTOR = 'waffle-collector@studio.service'
DISPLAY = 'waffle-display.service'
TIMER = 'waffle-weather.timer'


class Install(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root/'opt/waffle'
        for directory in ('deploy', 'src'):
            shutil.copytree(PROJECT/directory, self.repo/directory)
        shutil.copyfile(PROJECT/'Makefile', self.repo/'Makefile')
        self.repo.parent.chmod(0o755)
        (self.repo/'Makefile').chmod(0o644)
        for path in (self.repo, self.repo/'src', self.repo/'deploy', *self.repo.glob('src/*'), *self.repo.glob('deploy/*')):
            path.chmod(0o755 if path.is_dir() else 0o644)
        self.units = self.root/'etc/systemd/system'
        self.units.mkdir(parents=True)
        self.pam = self.root/'etc/pam.d/waffle-display'
        self.pam.parent.mkdir()
        self.config = self.root/'etc/waffle/config.json'
        self.config.parent.mkdir(mode=0o750)
        settings = json.loads((PROJECT/'examples/config.example.json').read_text())
        settings.update(display=':77', avatars={'editor': 'leaf.png'})
        self.config.write_text(json.dumps(settings))
        self.config.chmod(0o640)
        self.image = self.config.parent/'avatars/leaf.png'
        self.image.parent.mkdir(mode=0o750)
        self.image.write_bytes(b'private fixture')
        self.image.chmod(0o640)
        manager = self.root/'usr/bin/systemctl'
        manager.parent.mkdir(parents=True)
        shutil.copyfile(__file__, manager)
        manager.chmod(0o755)
        self.log = self.root/'actions'

    def install(self, *active, success=True):
        (self.root/'active').write_text('\n'.join(active))
        self.log.write_text('')
        result = subprocess.run(['/usr/bin/make', 'install'], cwd=self.repo,
                                env={'DESTDIR': str(self.root), 'PATH': str(self.root/'usr/bin')},
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return self.log.read_text().splitlines()

    def test_repeat_preserves_private_inputs_and_refreshes_only_running_units(self):
        before = [(p.read_bytes(), p.stat()) for p in (self.config, self.image)]
        for _ in range(2):
            actions = self.install(COLLECTOR, DISPLAY)
            self.assertEqual(actions, ['daemon-reload', 'try-restart '+COLLECTOR, 'try-restart '+DISPLAY])
            for source in (self.repo/'deploy').iterdir():
                target = self.pam if source.suffix == '.pam' else self.units/source.name
                self.assertEqual(target.read_bytes(), source.read_bytes())
                self.assertEqual(target.stat().st_mode & 0o777, 0o644)
            for path, (data, metadata) in zip((self.config, self.image), before):
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual(path.stat().st_ctime_ns, metadata.st_ctime_ns)

    def test_first_install_and_timer_only(self):
        self.assertEqual(self.install(), ['daemon-reload'])
        self.assertEqual(self.install(TIMER), ['daemon-reload', 'try-restart '+TIMER])

    def test_effective_entry_points(self):
        self.install()
        for name, script in [('waffle-collector@.service', 'status.py'), (DISPLAY, 'kiosk.py'),
                             ('waffle-weather.service', 'weather.py')]:
            unit = (self.units/name).read_text().splitlines()
            self.assertIn('ExecStart=/usr/bin/python3 -EsB /opt/waffle/src/'+script, unit)
            self.assertIn('ProtectSystem=strict', unit)
            if script == 'status.py':
                self.assertIn('User=%i', unit)
            else:
                self.assertIn('ProtectHome=yes', unit)
                self.assertIn('InaccessiblePaths=-/workspace -/media -/mnt -/srv', unit)

    def test_reject_before_replacing_definitions_or_refreshing(self):
        self.install()
        self.pam.write_text('previous')
        (self.units/DISPLAY).write_text('previous')
        for active in [(COLLECTOR, 'waffle-collector@other.service'), ('waffle-collector.service',)]:
            self.assertEqual(self.install(*active, success=False), [])
        for path, invalid in [(self.config, '{}'), (self.repo/'src/status.py', 'syntax error'),
                              (self.repo/'deploy'/TIMER, '')]:
            original = path.read_bytes()
            path.write_text(invalid)
            self.assertEqual(self.install(COLLECTOR, success=False), [])
            path.write_bytes(original)
        self.image.chmod(0o644)
        self.assertEqual(self.install(DISPLAY, success=False), [])
        self.assertEqual(self.pam.read_text(), 'previous')
        self.assertEqual((self.units/DISPLAY).read_text(), 'previous')

    def test_runtime_must_be_readable_outside_the_owner_account(self):
        (self.repo/'src/kiosk.py').chmod(0o600)
        self.assertEqual(self.install(DISPLAY, success=False), [])
        self.assertFalse(self.pam.exists())

    def test_checkout_access_before_refresh(self):
        self.assertEqual(self.install(COLLECTOR), ['daemon-reload', 'try-restart '+COLLECTOR])
        definitions = [self.pam, *self.units.iterdir()]
        status = self.repo/'src/status.py'
        for path, mode in [(self.repo.parent, 0o700), (self.repo/'src', 0o745),
                           (status, 0o604), (status, None)]:
            with self.subTest(path=path, mode=mode):
                for target in definitions:
                    target.write_text('previous')
                if mode is None:
                    subprocess.run(['setfacl', '-m', 'u:49123:---', status], check=True)
                else:
                    path.chmod(mode)
                try:
                    self.assertEqual(self.install(COLLECTOR, success=False), [])
                    for target in definitions:
                        self.assertEqual(target.read_text(), 'previous')
                finally:
                    if mode is None:
                        subprocess.run(['setfacl', '-b', status], check=True)
                    else:
                        path.chmod(0o755 if path.is_dir() else 0o644)

    def test_reinstall_previous_revision_after_failed_reload(self):
        self.install(COLLECTOR)
        previous = (self.units/DISPLAY).read_bytes()
        source = self.repo/'deploy'/DISPLAY
        source.write_bytes(previous+b'\n# update\n')
        (self.root/'fail').touch()
        self.assertEqual(self.install(COLLECTOR, success=False), ['daemon-reload'])
        self.assertEqual((self.units/DISPLAY).read_bytes(), source.read_bytes())
        (self.root/'fail').unlink()
        source.write_bytes(previous)
        self.assertEqual(self.install(COLLECTOR), ['daemon-reload', 'try-restart '+COLLECTOR])
        self.assertEqual((self.units/DISPLAY).read_bytes(), previous)


if __name__ == '__main__' and Path(__file__).name == 'systemctl':
    root = Path(__file__).parents[2]
    if sys.argv[1] == 'list-units':
        assert '--state=active' in sys.argv and '--plain' in sys.argv
        for unit in (root/'active').read_text().splitlines():
            if any(fnmatchcase(unit, pattern) for pattern in sys.argv[2:]):
                print(unit, 'loaded active running Example')
    else:
        with (root/'actions').open('a') as log:
            print(*sys.argv[1:], file=log)
        sys.exit(int((root/'fail').exists()))
