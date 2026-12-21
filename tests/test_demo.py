import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dashboard


class Demo(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'settings.json'
        self.settings = json.loads(dashboard.EXAMPLE.read_text(encoding='utf-8'))

    def load(self, **changes):
        self.path.write_text(json.dumps(self.settings | changes))
        return dashboard.load(self.path)

    @patch('socket.socket', side_effect=AssertionError('network'))
    @patch('sqlite3.connect', side_effect=AssertionError('database'))
    def test_offline(self, db, sock):
        cfg = self.load(host='Studio', agents={'default': 'Leaf'}, timezone='Pacific/Auckland')
        self.assertFalse(cfg['show_titles'])
        for mode in ('busy', 'idle'):
            view = dashboard.demo(cfg, mode)
            self.assertEqual(view['state'], mode)
            self.assertEqual(len(view['rows']), 1)
            self.assertEqual(view['titles'], [None])
            page = dashboard.page(cfg, mode)
            self.assertIn('Studio', page)
            self.assertIn('Leaf', page)
            self.assertIn('Pacific/Auckland', page)
            self.assertNotIn('latitude', page)

    def test_seven_members(self):
        names = ['花山春乃', '森川夏樹', '海原秋音', '雪谷冬香', '星空光', '月丘明里', '朝野小鳥']
        agents = {f'person{i}': name for i, name in enumerate(names)}
        cfg = self.load(agents=agents)
        self.assertEqual(list(cfg['agents'].values()), names)
        self.assertEqual(len(dashboard.demo(cfg, 'busy')['work']), 7)
        for extra in [agents | {'extra': '青山空'}, agents | {'person6': '朝野\u202e小鳥'}]:
            with self.assertRaises(ValueError):
                self.load(agents=extra)

    def test_legacy_settings(self):
        for key in ('locale', 'brand', 'avatars', 'display', 'outputs'):
            self.settings.pop(key, None)
        cfg = self.load()
        self.assertIn('<html lang="ja">', dashboard.page(cfg, 'idle'))
        for locale in ('en', 'ja'):
            with self.subTest(locale=locale):
                legacy = self.load(locale=locale)
                self.assertEqual(dashboard.revision(legacy), dashboard.revision(cfg))
                self.assertIn('<html lang="ja">', dashboard.page(legacy))
        self.assertEqual((cfg['display'], cfg['outputs'], cfg['avatars']), (':90', {'DP-1': 60}, {}))

    def test_japanese_page(self):
        cfg = self.load(locale='ja', brand='Studio Inc.', avatars={'default': 'leaf.png'},
                        agents={'default': 'Leaf'}, display=':23', outputs={'DP-2': 75})
        page = dashboard.page(cfg, 'busy')
        self.assertIn('<html lang="ja">', page)
        self.assertIn('Studio Inc.', page)
        self.assertIn('leaf.png', page)
        self.assertNotIn('DP-2', page)

    def test_private_cron_mapping(self):
        cfg = self.load(show_titles=True, other_profiles=['hidden'], activity_aliases={'hidden': 'Helper'},
                        cron_names={'hidden': {'private-id': 'Private name'}})
        for mode in (None, 'busy'):
            page = dashboard.page(cfg, mode)
            self.assertNotIn('private-id', page)
            self.assertNotIn('Private name', page)
            self.assertNotIn('Helper', page)
        for aliases in [[], {'default': 'Leaf'}, {'unknown': 'Leaf'}, {'hidden': ' '},
                        {'hidden': '<i>'}, {'hidden': 1}, {'hidden': 'x'*19}]:
            with self.subTest(aliases=aliases), self.assertRaises(ValueError):
                self.load(other_profiles=['hidden'], activity_aliases=aliases)

    def test_invalid(self):
        for key, value in [('latitude', 35), ('longitude', 139), ('jma_station', 44132),
                           ('jma_office', '../123'), ('jma_area', '１30010'), ('jma_temp_station', '1234'),
                           ('timezone', 'Unknown/Zone'), ('agents', {}), ('agents', {'..': 'Leaf'}),
                           ('host', '</script>'), ('show_titles', 'yes'), ('extra', 1),
                           ('interfaces', ['../dev']), ('boards', ['a', 'a']),
                           ('locale', 'de'), ('locale', None), ('locale', False), ('locale', []),
                           ('locale', {}), ('brand', '</script>'), ('brand', '  '),
                           ('avatars', []), ('avatars', {'unknown': 'leaf.png'}),
                           ('cron_names', {'unknown': {}}), ('cron_names', {'default': {'id': 1}}),
                           ('avatars', {'default': '../leaf.png'}), ('avatars', {'default': 'a.svg'}),
                           ('avatars', {'default': 'https://example.org/a.png'}),
                           ('display', 'host:1'), ('display', ':01'), ('display', 1),
                           ('outputs', {}), ('outputs', {'--help': 60}), ('outputs', {'DP-1': True}),
                           ('outputs', {'DP-1': 0}), ('outputs', {'DP-1': float('inf')})]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.load(**{key: value})
        self.path.write_text('{"host":"x",' + json.dumps(self.settings)[1:])
        with self.assertRaises(ValueError):
            dashboard.load(self.path)
