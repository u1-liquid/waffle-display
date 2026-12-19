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

    def test_invalid(self):
        for key, value in [('latitude', True), ('longitude', 181), ('latitude', float('nan')),
                           ('timezone', 'Unknown/Zone'), ('agents', {}), ('agents', {'..': 'Leaf'}),
                           ('host', '</script>'), ('show_titles', 'yes'), ('extra', 1),
                           ('interfaces', ['../dev']), ('boards', ['a', 'a'])]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.load(**{key: value})
        self.path.write_text('{"host":"x",' + json.dumps(self.settings)[1:])
        with self.assertRaises(ValueError):
            dashboard.load(self.path)
