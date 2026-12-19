"""Run against a fresh Chrome profile and synthetic pages only."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import dashboard
import kiosk
import status


class Browser(unittest.TestCase):
    def setUp(self):
        self.cfg = dashboard.load(dashboard.EXAMPLE)

    def render(self, mode, check='', *, unsupported=False, view=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).absolute()
            page = root / 'screen.html'
            if mode is None:
                if view is None:
                    view = dashboard.demo(self.cfg, 'idle')
                dashboard.publish(root/'state', self.cfg, view)
                dashboard.publish(root/'weather', self.cfg, [view['at'], 12, 89, 61, 15, 10, 80])
                kiosk.bridge(self.cfg, root/'state', root/'weather', root/'feeds.css')
                check = f"Date.now=()=>{view['at']}000;"
            html = dashboard.page(self.cfg, mode)
            if unsupported:
                # Exercise a missing browser zone even once newer browsers support it.
                html = html.replace(self.cfg['timezone'], 'Test/Unsupported')
            page.write_text(html.replace('</script>', check+'\n</script>'))
            profile = root/'profile'
            profile.mkdir(mode=0o700)
            result = subprocess.run([os.environ.get('CHROME', 'google-chrome'), '--headless',
                '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
                '--disable-extensions', '--disable-sync', '--disable-component-update',
                '--host-resolver-rules=MAP * ~NOTFOUND', '--user-data-dir='+str(root/'profile'),
                '--window-size=1920,1080', '--dump-dom', page.as_uri()],
                env=dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(root/'config'), XDG_CACHE_HOME=str(root/'cache')),
                capture_output=True, text=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stderr[-700:])
            self.assertTrue((profile/'Default').is_dir(), result.stderr[-700:])
            dom = result.stdout.split('<script>')[0].partition('<body')[2]
            if not unsupported:
                self.assertIn('data-scene=', dom, dom[-400:] or result.stderr[-1200:])
            return dom

    def test_unsupported_zone(self):
        for mode in ('idle', None):
            with self.subTest(mode=mode):
                dom = self.render(mode, unsupported=True)
                self.assertIn('role="alert"', dom, dom[-400:])
                self.assertIn('Unsupported time zone: Test/Unsupported', dom)
                self.assertIn('Update the browser', dom)
                self.assertNotIn('id="clock"', dom)
                self.assertNotIn('data-scene=', dom)

    def test_local_midnight(self):
        self.cfg['timezone'] = 'Pacific/Auckland'
        dom = self.render('idle', '''
          const before=Date.parse('2026-05-12T11:59:59Z')/1000;
          snapshot.at=before;snapshot.until=before+5;
          receiveWeather([before,12,70,2,14,7,20],before);render(before);
          document.body.dataset.before=$('date').textContent+' '+$('clock').textContent;
          document.body.dataset.forecast=$('temp').textContent;
          render(before+1);
        ''')
        self.assertRegex(dom, 'data-before="Tuesday,? 12 May 2026　 /　 Pacific/Auckland 23:59"')
        self.assertIn('data-forecast="12°C"', dom)
        self.assertRegex(dom, '>Wednesday,? 13 May 2026　 /　 Pacific/Auckland<')
        self.assertIn('>00:00<', dom)
        self.assertIn('>Forecast unavailable<', dom)
        self.assertIn('Done today —', dom)

    def test_local_stylesheet(self):
        dom = self.render(None)
        for text in ['data-mode="C"', 'data-sky="rain"', '>12°C<', '>17:42<']:
            self.assertIn(text, dom)

    def test_busy(self):
        self.cfg.update(host='Studio', timezone='Pacific/Auckland', agents={'default': 'Leaf'})
        dom = self.render('busy')
        for text in ['data-mode="A"', '>Studio<', '>Leaf<', '17:42:00 Pacific/Auckland', '>04:12<']:
            self.assertIn(text, dom)

    def test_title_as_plain_text(self):
        self.cfg['show_titles'] = True
        view = dashboard.demo(self.cfg, 'busy')
        view['titles'][0] = status.encode_title('認証コード <b>token</b>')
        dom = self.render(None, view=view)
        self.assertIn('>認証コード &lt;b&gt;token&lt;/b&gt;<', dom)

    def test_titles_and_expiry(self):
        self.cfg['show_titles'] = True
        dom = self.render('busy', '''
          const at=snapshot.at;
          snapshot.titles[0]=btoa('Garden plan');render(at);
          document.body.dataset.safe=rows[0].lastChild.textContent;
          snapshot.titles[0]=btoa('line\\nbreak');render(at);
          document.body.dataset.hidden=rows[0].lastChild.textContent;
          snapshot.titles[0]=btoa('Garden plan');render(at+5);
          document.body.dataset.expired=rows[0].lastChild.textContent;
        ''')
        for text in ['data-safe="Garden plan"', 'data-hidden=""', 'data-expired=""', '>Unavailable<']:
            self.assertIn(text, dom)

    def test_weather_transitions(self):
        dom = self.render('idle', '''
          const at=snapshot.at;
          for(const [code,kind] of [[61,'rain'],[71,'snow']]){
            receiveWeather([at,2,90,code,4,0,70],at);render(at);
            document.body.dataset[kind]=$(kind).getAnimations({subtree:true}).length;
          }
          receiveWeather(null,at);render(at);
          document.body.dataset.last=$('updated').textContent;
          weather[0]=at-3600;render(at);
        ''')
        for text in ['data-rain="3"', 'data-snow="3"', 'data-last="Last known', '>Forecast unavailable<']:
            self.assertIn(text, dom)

    def test_phases_and_busy_return(self):
        dom = self.render('idle', '''
          const at=snapshot.at;
          const phases=[];
          for(const shift of [-12,-8,0,3]){
            render(at+shift*3600);phases.push(document.body.dataset.scene);
          }
          document.body.dataset.phases=phases.join(',');
          snapshot.state='busy';snapshot.rows[0]=['turn',0];snapshot.mode='A';
          snapshot.titles[0]=btoa('Garden plan');render(at);
        ''')
        self.assertIn('data-phases="dawn,day,dusk,night"', dom)
        self.assertIn('data-mode="A"', dom)
        self.assertIn('>Active turn<', dom)
        self.assertNotIn('Garden plan', dom)

    def test_idle(self):
        dom = self.render('idle')
        for text in ['data-mode="C"', 'data-scene="dusk"', '>東京<', '>17:42<', 'data-sky="part"',
                     '12 May 2026　 /　 Asia/Tokyo', '17:40 Asia/Tokyo', '>18.5°C<']:
            self.assertIn(text, dom)
