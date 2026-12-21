"""Run against a fresh Chrome profile and synthetic pages only."""
import argparse
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import dashboard
import kiosk
import status


class Browser(unittest.TestCase):
    headless = '--headless'

    def setUp(self):
        self.cfg = dashboard.load(dashboard.EXAMPLE)

    def render(self, mode, check='', *, unsupported=False, view=None, code=300,
               reduced=False, capture=None, reference=None, missing=None, setup='', window='1920,1080',
               weather_age=0, feed=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).absolute()
            page = root / 'screen.html'
            images = root/'avatars'
            images.mkdir()
            pixel = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
            for filename in self.cfg['avatars'].values():
                if filename != missing:
                    (images/filename).write_bytes(pixel)
            if mode is None:
                if view is None:
                    view = dashboard.demo(self.cfg, 'idle')
                dashboard.publish(root/'state', self.cfg, view)
                if feed is not None:
                    (root/'weather').write_bytes(feed)
                elif weather_age is not None:
                    dashboard.publish(root/'weather', dashboard.weather_key(self.cfg),
                                      [view['at']-weather_age, 12, 89, code, 15, 10, 80, False])
                kiosk.bridge(self.cfg, root/'state', root/'weather', root/'feeds.css')
                check = f"Date.now=()=>{view['at']}000;" + check
            if reference:
                html = reference.read_text(encoding='utf-8')
                self.assertEqual(html.count('/*SETTINGS*/'), 1)
                data = {k: self.cfg[k] for k in ('host', 'location', 'timezone', 'show_titles')}
                data.update(names=list(self.cfg['agents'].values()), demo=None)
                html = html.replace('/*SETTINGS*/', json.dumps(data).replace('<', r'\u003c'))
            else:
                html = dashboard.page(self.cfg, mode)
                self.assertEqual(html.count('file:///etc/waffle/avatars/'), 1)
            html = html.replace('file:///etc/waffle/avatars/', images.as_uri()+'/')
            self.assertNotIn('file:///etc/', html)
            self.assertNotIn('file:///opt/', html)
            if unsupported:
                # Exercise a missing browser zone even once newer browsers support it.
                html = html.replace(self.cfg['timezone'], 'Test/Unsupported')
            if setup:
                html = html.replace("'use strict';", "'use strict';\n"+setup+'\n')
            page.write_text(html.replace('</script>', check+'\n</script>'))
            profile = root/'profile'
            profile.mkdir(mode=0o700)
            result = subprocess.run([os.environ.get('CHROME', 'google-chrome'), self.headless,
                '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
                '--disable-extensions', '--disable-sync', '--disable-component-update',
                '--host-resolver-rules=MAP * ~NOTFOUND', '--user-data-dir='+str(root/'profile'),
                '--window-size='+window,
                *(['--force-prefers-reduced-motion'] if reduced else []),
                '--screenshot='+str(capture) if capture else '--dump-dom', page.as_uri()],
                env=dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(root/'config'), XDG_CACHE_HOME=str(root/'cache')),
                capture_output=True, text=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stderr[-700:])
            self.assertTrue((profile/'Default').is_dir(), result.stderr[-700:])
            if capture:
                self.assertTrue(capture.is_file(), result.stderr[-700:])
                return
            dom = result.stdout.split('<script>')[0].partition('<body')[2]
            start, _, rest = dom.partition('<svg id="sky"')
            dom = start + rest.partition('</svg>')[2]
            if not unsupported:
                self.assertIn('data-scene=', dom, dom[-400:] or result.stderr[-1200:])
            return dom

    def assert_weather(self, dom, condition, high, low, humidity, chance):
        self.assertIn(f'id="condition">{condition}</div>', dom)
        for label, field, value in [('最高', 'high', high), ('最低', 'low', low),
                                    ('湿度', 'humidity', humidity), ('降水確率', 'chance', chance)]:
            self.assertIn(f'<label>{label}</label><span id="{field}">{value}</span>', dom)

    def test_jma_retention(self):
        from tests.test_feeds import daily, jma, outage
        view = dashboard.demo(self.cfg, 'idle')
        stamp = view['at'] + 6*3600 - 120
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'forecast.json'
            for stage, shift in [('fresh', 0), ('failure', 5400), ('recovery', 6000)]:
                with self.subTest(stage=stage):
                    now = stamp+shift
                    view.update(at=now, until=now+5, history=[], events=[])
                    if stage == 'failure':
                        for failure in [now-900, now]:
                            with self.assertRaises(TimeoutError):
                                outage(path, self.cfg, failure)
                            self.assertEqual(dashboard.read_weather(path, self.cfg),
                                             [stamp, 12.5, 89, 300, 21, 1, 70, True])
                    elif stage == 'fresh':
                        jma(path, self.cfg, now, high=daily('高', '2026,05,12,22,00,21.4,5,13,00,5'),
                            low=daily('低', '2026,05,12,22,00,1.2,5,04,20,5'))
                    else:
                        jma(path, self.cfg, now, 14)
                    dom = self.render(None, view=view, feed=path.read_bytes() if path.exists() else b'')
                    if destination := os.environ.get('WAFFLE_TEST_CAPTURES'):
                        self.render(None, view=view, feed=path.read_bytes(), reduced=True,
                                    capture=Path(destination)/f'{stage}.png')
                    self.assertIn('>14</span>' if stage == 'recovery' else '>12.5</span>', dom)
                    high, low = ('16°', '—') if stage == 'recovery' else ('21°', '1°')
                    self.assert_weather(dom, '雨', high, low, '89%', '70%')
                    self.assertIn('data-sky="rain"', dom)
                    self.assertIn('data-scene="night"', dom)
                    self.assertIn('M21 48l-4 9M34 48l-4 9M47 48l-4 9', dom)
                    self.assertNotIn('前回の情報', dom)
                    if stage == 'failure':
                        self.assertIn('id="updated">2026/05/12 23:40 JST 更新<', dom)
                        self.assertNotIn('今日の', dom)
                    else:
                        stamp_text = '01:20' if shift else '23:40'
                        self.assertIn(f'id="updated">{stamp_text} JST 更新<', dom)

    def test_weather_at_display_new_year(self):
        self.cfg['timezone'] = 'Pacific/Auckland'
        view = dashboard.demo(self.cfg, 'idle')
        before = int(datetime.fromisoformat('2026-12-31T23:59:59+13:00').timestamp())
        view.update(at=before, until=before+5, history=[], events=[])
        dom = self.render(None, '''
          window.addEventListener('load', () => {
            const result = document.body.dataset;
            result.before = $('updated').textContent;
            render(snapshot.at + 1);
            result.after = $('updated').textContent;
          });
        ''', view=view)
        self.assertIn('data-mode="C"', dom)
        self.assertIn('data-before="19:59 JST 更新"', dom)
        self.assertIn('data-after="2026/12/31 19:59 JST 更新"', dom)
        self.assertIn('>1 月 1 日　金曜日<', dom)
        self.assertIn('>00:00<', dom)

    def test_weather_panel(self):
        for mode, age, update in [(None, 0, '17:42 JST 更新'),
                                  (None, 1200, '17:22 JST 更新'),
                                  (None, None, ''), ('idle', 0, '17:40 JST 更新　 /　 デモ')]:
            with self.subTest(mode=mode, age=age):
                dom = self.render(mode, """
                  window.addEventListener('load', () => {
                    const result = document.body.dataset, panel = $('weather');
                    result.update = $('updated').textContent;
                    const box = panel.getBoundingClientRect();
                    const screen = document.querySelector('section').getBoundingClientRect();
                    result.fit = screen.width === 1920 && screen.height === 1080 && box.right <= screen.right &&
                      box.bottom <= document.querySelector('footer').getBoundingClientRect().top &&
                      [...panel.children].every(el => el.scrollWidth <= el.clientWidth);
                  });
                """, weather_age=age, window='1920,1280')
                self.assertIn('data-mode="C"', dom)
                self.assertIn(f'data-update="{update}"', dom.partition('<section')[0])
                self.assertNotRegex(dom, 'Open-Meteo|気象庁|JMA|<a ')
                self.assertIn('data-fit="true"', dom)
                if age is None:
                    self.assertIn('>天気を取得できません<', dom)
                    self.assertIn('>17:42<', dom)
                elif mode is None:
                    self.assert_weather(dom, '雨', '15°', '10°', '89%', '80%')

    def test_japanese(self):
        self.cfg.update(brand='Studio Inc.', agents={'default': 'Leaf', 'art': 'Sun'},
                        avatars={'default': 'leaf.png', 'art': 'missing.png'})
        dom = self.render('busy', missing='missing.png', setup='Math.random=()=>0;')
        for label in ['>💭 お返事を考え中<', '>🔥 タスクと格闘中<', '>Studio Inc.<', 'id="now">17:42:00<',
                      '/leaf.png"></i><b>Leaf<', '<i>S</i><b>Sun<', '本日完了　14 件', '>受信<', '>送信<']:
            self.assertIn(label, dom)
        dom = self.render(None)
        for label in ['>雨<', '>5 月 12 日　火曜日<', '17:42 JST 更新', '>降水確率<']:
            self.assertIn(label, dom)
        self.cfg['timezone'] = 'Pacific/Auckland'
        dom = self.render('idle')
        self.assertIn('>5 月 12 日　火曜日<', dom)
        self.assertIn('17:40 Pacific/Auckland 更新', dom)

    def test_japanese_activity_choices_and_fit(self):
        self.cfg['show_titles'] = True
        dom = self.render('busy', '''
          delete snapshot.work;
          const result=document.body.dataset, at=snapshot.at;
          const states=['turn','task','gateway','cron','idle','notice'];
          const samples=states.map(()=>[]), overflow=[];
          const range=document.createRange();
          snapshot.titles[0]=btoa('Plan');snapshot.cron_titles.fill(btoa('Garden'));
          for(let i=0;i<10;i++){
            snapshot.rows.fill(null);snapshot.cron.fill(0);snapshot.notice=null;
            render(snapshot.at);
            Math.random=()=>i/10;
            snapshot.at=at+i;snapshot.until=snapshot.at+5;snapshot.notice=snapshot.at;
            snapshot.rows=[['turn',604799],['task',604799],['gateway',null],['cron',604799],['idle',null]];
            snapshot.cron=[9999,9999,9999,9999,0];render(snapshot.at);
            const labels=rows.map(row=>row.querySelector('span')).concat($('notice'));
            labels.forEach((label,j)=>{
              samples[j].push(label.textContent);
              range.selectNodeContents(label);
              const end=j<rows.length?rows[j].querySelector('time').getBoundingClientRect().left:
                label.getBoundingClientRect().right;
              if(range.getClientRects().length!==1||range.getBoundingClientRect().right>end+0.5
                 ||label.parentElement.scrollWidth>label.parentElement.clientWidth) overflow.push(label.textContent);
            });
          }
          states.forEach((key,j)=>result[key]=samples[j].join('|'));
          const screenRect=document.querySelector('section').getBoundingClientRect();
          result.overflow=overflow.join('|');result.size=[screenRect.width,screenRect.height].join('x');
          result.detail=[rows[0].querySelector('time').textContent,rows[0].lastChild.textContent,$('notice').hidden].join('|');
        ''', window='1920,1280').partition('<section')[0]
        for state, first, suffix in [('turn', '💭 お返事を考え中', ' + CRON ×9999'),
                                     ('task', '🔥 タスクと格闘中', ' + CRON ×9999'),
                                     ('gateway', '⚙️ 裏でごそごそ作業中', ' + CRON ×9999'),
                                     ('cron', '⏰ 定期便のお仕事中', ' CRON ×9999'),
                                     ('idle', '☕ のんびり待機中', ''), ('notice', '✅ 一丁あがり！', '')]:
            with self.subTest(state=state):
                labels = dom.partition(f'data-{state}="')[2].partition('"')[0].split('|')
                self.assertEqual(labels[0], first+suffix)
                self.assertEqual(len(set(labels)), 10)
                prefix = first.split()[0]+' '
                for label in labels:
                    self.assertTrue(label.startswith(prefix) and label.endswith(suffix), label)
                    self.assertNotIn(label.removeprefix(prefix).removesuffix(suffix), ('', '待機中'))
                    self.assertNotIn('✓', label)
                    self.assertEqual(label.count(prefix.strip()), 1)
        self.assertIn('data-detail="167:59:59|Plan · Garden|false"', dom)
        self.assertIn('data-overflow=""', dom)
        self.assertIn('data-size="1920x1080"', dom)

    def test_japanese_roster_reservations(self):
        dom = self.render('busy', '''
          delete snapshot.work;snapshot.cron.fill(0);
          const result=document.body.dataset, at=snapshot.at;
          function record(key,now=at){
            render(now);
            result[key]=rows.map(r=>r.querySelector('span').textContent.split(' + CRON')[0]).join('|');
          }
          snapshot.rows=[['task',1],['turn',2],null,null,null];record('before');
          snapshot.rows[0]=['turn',3];record('joined');
          snapshot.rows.fill(['turn',4]);snapshot.cron=[1,2,0,3,9999];record('all');
          snapshot.cron.fill(0);record('again',at+1);
          snapshot.rows.fill(null,1);record('mixed');
          snapshot.rows[2]=['idle',null];record('idle');
          record('expired',at+5);record('later',at+6);
        ''', setup='Math.random=()=>0;').partition('<section')[0]
        def labels(key):
            values = dom.partition(f'data-{key}="')[2].partition('"')[0].split('|')
            self.assertEqual(len({v.split(' ', 1)[-1] for v in values}), 5, values)
            return values
        before, joined, roster = labels('before'), labels('joined'), labels('all')
        self.assertEqual(joined[1:], before[1:])
        self.assertEqual(roster[:2], joined[:2])
        self.assertTrue(all(v.startswith('💭 ') for v in roster))
        self.assertEqual(labels('again'), roster)
        mixed, idle, expired = labels('mixed'), labels('idle'), labels('expired')
        self.assertEqual(mixed[:2], [roster[0], '☕ 待機中'])
        self.assertEqual(idle, mixed[:2]+['☕ のんびり待機中']+mixed[3:])
        self.assertEqual(expired[1], mixed[1])
        self.assertEqual(expired[3:], mixed[3:])
        self.assertTrue(all(v.startswith('☕ ') for v in expired))
        self.assertNotIn(idle[2], expired)
        self.assertEqual(labels('later'), expired)

    def test_japanese_activity_lifetime(self):
        self.cfg.update(agents={'default': 'Leaf', 'art': 'Sun'})
        view = dashboard.demo(self.cfg, 'busy')
        view['rows'][1] = ['turn', 20]
        view['notice'] = view['at']
        dom = self.render(None, '''
          const result=document.body.dataset;
          const read=()=>[...rows.map(r=>r.querySelector('span').textContent),$('notice').textContent,draws].join('|');
          pending.addEventListener('load',()=>{
            result.start=read();render(snapshot.at+1);result.tick=read();refresh();
            pending.addEventListener('load',()=>{
              result.refresh=read();const at=snapshot.at;
              snapshot.rows[0]=['task',0];render(at);result.taskrow=read();
              snapshot.rows[0]=['turn',1];render(at);result.back=read();
              snapshot.rows[0]=null;render(at);result.missing=read();
              snapshot.rows[0]=['turn',2];render(at);result.returned=read();
              render(at+4);result.hidden=$('notice').hidden;
              render(at+5);result.stale=read();
              snapshot.at=at+5;snapshot.until=at+10;snapshot.notice=at+5;
              render(at+5);render(at+6);result.next=read();
            });
          });
        ''', view=view, setup='let draws=0;Math.random=()=>draws++/10;').partition('<section')[0]
        def values(key):
            return dom.partition(f'data-{key}="')[2].partition('"')[0].split('|')
        start = values('start')
        self.assertEqual(start[-1], '3')
        self.assertNotEqual(start[0], start[1])
        self.assertEqual(values('tick'), start)
        self.assertEqual(values('refresh'), start)
        for key, count in [('taskrow', '4'), ('back', '5'), ('missing', '5'), ('returned', '6')]:
            self.assertEqual(values(key)[1:], start[1:3]+[count])
        self.assertNotEqual(values('back')[0], start[0])
        self.assertEqual(values('missing')[0], '☕ 待機中')
        self.assertNotEqual(values('returned')[0], values('back')[0])
        self.assertIn('data-hidden="true"', dom)
        self.assertEqual(values('stale'), ['☕ 待機中', '☕ 情報待ち', start[2], '6'])
        self.assertEqual(values('next')[-1], '9')
        self.assertNotEqual(values('next')[2], start[2])

    def test_unsupported_zone(self):
        for mode in ('idle', None):
            with self.subTest(mode=mode):
                dom = self.render(mode, unsupported=True)
                self.assertIn('role="alert"', dom, dom[-400:])
                self.assertIn('未対応のタイムゾーン: Test/Unsupported', dom)
                self.assertIn('ブラウザを更新', dom)
                self.assertNotIn('id="clock"', dom)
                self.assertNotIn('data-scene=', dom)

    def test_local_midnight(self):
        self.cfg['timezone'] = 'Pacific/Auckland'
        dom = self.render('idle', '''
          const before=Date.parse('2026-05-12T11:59:59Z')/1000;
          snapshot.at=before;snapshot.until=before+5;
          receiveWeather([before,12,70,101,14,7,20,false],before);render(before);
          document.body.dataset.before=$('date').textContent+' '+$('clock').textContent;
          document.body.dataset.forecast=$('temp').parentNode.textContent;
          render(before+1);
        ''')
        self.assertIn('data-before="5 月 12 日　火曜日 23:59"', dom)
        self.assertIn('data-forecast="12°C"', dom)
        self.assertIn('>5 月 13 日　水曜日<', dom)
        self.assertIn('>00:00<', dom)
        self.assertIn('>12</span>', dom)
        self.assertIn('本日完了　— 件', dom)

    def test_local_stylesheet(self):
        dom = self.render(None)
        for text in ['data-mode="C"', 'data-sky="rain"', '>12</span><sup>°C<', '>17:42<', '>雨<']:
            self.assertIn(text, dom)

    def test_busy(self):
        self.cfg.update(host='Studio', timezone='Pacific/Auckland', agents={'default': 'Leaf'})
        dom = self.render('busy')
        for text in ['data-mode="A"', '>Studio<', '>Leaf<', 'id="now">17:42:00<', '>04:12<']:
            self.assertIn(text, dom)

    def test_title_as_plain_text(self):
        self.cfg['show_titles'] = True
        view = dashboard.demo(self.cfg, 'busy')
        view.pop('work', None)
        view['titles'][0] = status.encode_title('JST 認証コード <b>token</b>')
        dom = self.render(None, view=view)
        self.assertIn('>JST 認証コード &lt;b&gt;token&lt;/b&gt;<', dom)
        self.assertIn('id="now">17:42:00<', dom)

    def test_missing_row_during_work_and_expiry(self):
        self.cfg['show_titles'] = True
        dom = self.render('busy', '''
          delete snapshot.work;snapshot.cron.fill(0);
          const at=snapshot.at;
          const row=i=>[rows[i].querySelector('span').textContent,rows[i].lastChild.textContent].join(':');
          snapshot.rows[0]=['cron',1];snapshot.cron[0]=1;snapshot.cron_titles[0]=btoa('Garden');
          snapshot.rows[1]=null;render(at);
          document.body.dataset.live=[row(0),row(1),document.body.dataset.mode].join('|');
          snapshot.state='unknown';render(at);
          document.body.dataset.unknown=[row(1),$('signal').textContent,document.body.dataset.mode].join('|');
          snapshot.state='busy';render(at);
          render(at+5);
          document.body.dataset.after=[row(0),$('signal').textContent,document.body.dataset.mode].join('|');
        ''', setup='Math.random=()=>0;')
        body = dom.partition('<section')[0]
        self.assertIn('data-live="⏰ 定期便のお仕事中 CRON:Garden|☕ 待機中:|A"', body)
        self.assertIn('data-unknown="☕ 待機中:|確認不可|A"', body)
        self.assertIn('data-after="☕ 情報待ち:|確認不可|A"', body)

    def test_recent_activity_from_ledgers(self):
        from tests import test_status

        source = test_status.CollectorTest()
        self.addCleanup(source.doCleanups)
        source.setUp()
        self.cfg.update(other_profiles=['outside'], activity_aliases={'outside': 'Helper'})
        source.cfg = self.cfg
        source.gateway['served_profiles'] = [*self.cfg['agents'], 'outside']
        for profile in source.gateway['served_profiles'][1:]:
            home = source.root/'profiles'/profile
            home.mkdir(parents=True)
            source.sql(home/'state.db', 'CREATE TABLE session_turn_leases(acquired_at, expires_at)')
        source.reader = status.Collector(source.root, self.cfg)
        source.sql(source.board, '''
            ALTER TABLE tasks ADD COLUMN title;
            INSERT INTO tasks(id,status,assignee) VALUES('private-task','ready','editor');
            INSERT INTO task_runs VALUES(1,'private-task','default','done',1800000000,1800000001);
            INSERT INTO task_events VALUES('private-task',1,'claimed',1800000000);
        ''')
        ledger = source.root/'profiles'/'outside'/'cron'/'executions.db'
        ledger.parent.mkdir()
        source.sql(ledger, '''
            CREATE TABLE executions(job_id,status,pid,process_started_at,claimed_at,started_at,
                                    progress_at,finished_at,handoff_pending,error);
            INSERT INTO executions VALUES('private-one','completed',NULL,NULL,NULL,'2027-01-15T16:59:00+09:00',
                                          NULL,'2027-01-15T17:00:01+09:00',0,NULL),
                                         ('private-two','failed',NULL,NULL,NULL,'2027-01-15T16:59:00+09:00',
                                          NULL,'2027-01-15T17:00:02+09:00',0,'private-error');
        ''')
        actions = ['失敗', '完了', '作業を受領']
        for long in ('W'*50, '庭'*50):
            with self.subTest(title=long):
                self.cfg.update(show_titles=True,
                                cron_names={'outside': {'private-one': 'A'+long, 'private-two': 'B'+long}})
                source.sql(source.board, f"UPDATE tasks SET title='<b>{long}'")
                view = source.sample(4)
                self.assertNotIn('private-', json.dumps(view))
                self.assertNotIn('outside', json.dumps(view))
                dom = self.render(None, '''
                  window.addEventListener('load',()=>{
                    const panel=document.querySelector('aside'),rect=e=>e.getBoundingClientRect();
                    const screen=rect(document.querySelector('section'));
                    document.body.dataset.fit=screen.width===1920 && screen.height===1080 &&
                      panel.scrollHeight<=panel.clientHeight &&
                      rect(panel).bottom<=rect(document.querySelector('footer')).top &&
                      [...$('events').children].every(p=>{
                        const w=p.querySelector('.work'),line=p.firstChild;
                        return line.scrollWidth<=line.clientWidth && w.clientWidth>300 &&
                          w.scrollWidth>w.clientWidth && getComputedStyle(w).textOverflow==='ellipsis' &&
                          rect(w).bottom<=rect(panel).bottom && rect(w).top>=rect(line).bottom;
                      });
                  });
                ''', view=view, window='1920,1280')
                self.assertIn('data-fit="true"', dom.partition('<section')[0])
                entries = dom.partition('id="events">')[2].partition('</aside>')[0].split('<p>')[1:]
                self.assertEqual(len(entries), 3)
                for i, (owner, title) in enumerate([('Helper', 'B'), ('Helper', 'A'), ('そら', '&lt;b&gt;')]):
                    self.assertIn('17:00', entries[i])
                    self.assertEqual('>CRON<' in entries[i], i < 2)
                    self.assertIn(f'>{owner}<', entries[i])
                    self.assertIn(f'>{actions[i]}<', entries[i])
                    self.assertIn(f'class="work">{title}{long[:45]}', entries[i])
                self.cfg['show_titles'] = False
                hidden = self.render(None, view=view)
                self.assertNotIn('class="work"', hidden)
                self.assertIn('>Helper<', hidden)
                self.cfg['activity_aliases'] = {}
                anonymous = source.sample(6)
                self.assertTrue(all(len(event) == 3 for event in anonymous['events']))
                self.assertIn('>他のメンバー<', self.render(None, view=anonymous))
                self.cfg['activity_aliases'] = {'outside': 'Helper'}

    def test_other_cron_summary(self):
        dom = self.render('idle', '''
                  const at=snapshot.at, total=$('total'), heading=total.parentElement;
                  snapshot.state='busy';snapshot.mode='A';snapshot.other_cron=2;render(at);
                  document.body.dataset.summary=[$('active').textContent,total.textContent,
                                                 $('roster').childElementCount,document.body.dataset.mode].join('|');
                  snapshot.other_cron=999999;render(at);
                  const range=document.createRange();range.selectNodeContents(total);
                  document.body.dataset.fits=total.textContent.endsWith('×999999')&&range.getClientRects().length===1
                    &&total.getBoundingClientRect().top<$('active').getBoundingClientRect().bottom
                    &&total.getBoundingClientRect().right<=heading.getBoundingClientRect().right
                    &&heading.scrollWidth<=heading.clientWidth&&heading.clientWidth===1100;
                  snapshot.other_cron=1000000;render(at);
                  document.body.dataset.invalid=total.textContent;
                  snapshot.other_cron=1;render(at);
                  snapshot.other_cron=0;snapshot.state='idle';render(at);
                  document.body.dataset.cleared=total.textContent;
                  snapshot.other_cron=1;snapshot.state='busy';render(at);render(at+5);
                  document.body.dataset.expired=total.textContent;
        ''')
        body = dom.partition('<section')[0]
        self.assertIn('data-summary="0| / 5 人 · 表示外のCRON ×2|5|A"', body)
        self.assertIn('data-fits="true"', body)
        self.assertIn('data-invalid=" / 5 人"', body)
        self.assertIn('data-cleared=" / 5 人"', body)
        self.assertIn('data-expired=" / 5 人"', body)

    def test_busy_demo_shows_parallel_work(self):
        dom = self.render('busy')
        self.assertIn('id="active">2</em><small id="total"> / 5 人 · 5 件実行中<', dom.partition('</h1>')[0])

    def test_cron_phrases_survive_parallel_count_changes(self):
        self.cfg.update(agents={'default': 'Leaf', 'art': 'Sun'})
        dom = self.render('idle', '''
          const data=document.body.dataset, at=snapshot.at;
          snapshot.mode='A';snapshot.state='busy';
          function record(key,n){
            snapshot.rows=[n?['cron',2]:['idle',null],['cron',3]];
            snapshot.cron=[n,1];
            snapshot.work=[[n,[['cron',2,null],['cron',1,null]].slice(0,n)],[1,[['cron',3,null]]]];
            render(at);render(at+1);
            data[key]=rows.map(r=>r.querySelector('span').textContent.split(/ CRON| ×/)[0]).join('|')+'|'+draws;
          }
          record('start',1);record('many',2);record('single',1);record('exit',0);record('again',1);
        ''', setup='let draws=0; Math.random=()=>{draws++;return 0.5};').partition('<section')[0]
        def read(key):
            return dom.partition(f'data-{key}="')[2].partition('"')[0].split('|')
        start = read('start')
        self.assertEqual(start[0], '⏰ 定期の仕事を実行中')
        self.assertTrue(start[1].startswith('⏰ '))
        self.assertNotEqual(start[0], start[1])
        self.assertEqual(read('many'), start)
        self.assertEqual(read('single'), start)
        self.assertTrue(read('exit')[0].startswith('☕ '))
        self.assertEqual(read('again')[1], start[1])
        self.assertEqual(int(read('again')[2]), int(start[2])+2)

    def test_parallel_roster_from_sqlite(self):
        from tests import test_status

        source = test_status.CollectorTest()
        self.addCleanup(source.doCleanups)
        source.setUp()
        source.parallel()
        self.cfg.update(show_titles=True, cron_names=source.cfg['cron_names'],
                        agents=source.cfg['agents'] | {'oak': 'Oak', 'ash': 'Ash', 'elm': 'Elm'})
        source.cfg = self.cfg
        source.gateway['served_profiles'] = list(self.cfg['agents'])
        for profile in list(self.cfg['agents'])[2:]:
            home = source.root/'profiles'/profile
            home.mkdir(parents=True)
            source.sql(home/'state.db', 'CREATE TABLE session_turn_leases(acquired_at,expires_at)')
        source.reader = status.Collector(source.root, self.cfg)
        source.sql(source.state, "UPDATE sessions SET title='"+'庭'*48+"' WHERE id='twin'")
        view = source.sample(4)
        source.sql(source.state, "DELETE FROM session_turn_leases WHERE conversation_id='item'")
        two = source.sample(6)
        source.sql(source.state, 'DELETE FROM session_turn_leases')
        one = source.sample(8)
        for home in (source.root, source.root/'profiles'/'art'):
            source.sql(home/'cron'/'executions.db', "UPDATE executions SET status='completed'")
        idle = source.sample(10)
        for offset in range(12, 71, 2):
            ambient = source.sample(offset)
        dom = self.render(None, '''
          pending.addEventListener('load',()=>{
            const data=document.body.dataset, rect=e=>e.getBoundingClientRect();
            const read=()=>rows.slice(0,2).map(r=>r.innerText.replaceAll(/\\s+/g,' ')).join('|');
            data.heading=$('active').textContent+$('total').textContent;
            data.start=read();render(snapshot.at+1);data.tick=read();
            data.fit=rect(rows[4]).bottom<=rect(document.querySelector('footer')).top &&
              rect(rows[2]).height<rect(rows[0]).height && rows.every(r=>r.scrollWidth<=r.clientWidth
                && r.scrollHeight<=r.clientHeight) && [...rows[0].querySelectorAll('time')]
                .filter(t=>t.offsetWidth).length===3;
            snapshot.work[0][0]=17;render(snapshot.at);data.overflow=read();
            cfg.show_titles=false;render(snapshot.at);data.mask=read();cfg.show_titles=true;
            for(const [key,value] of Object.entries('''+json.dumps(dict(two=two,one=one,idle=idle,ambient=ambient))+''')){
              snapshot=value;render(value.at);data[key]=document.body.dataset.mode+'|'+read();
            }
          });
        ''', view=view, window='1920,1280', setup='Math.random=()=>0;').partition('<section')[0]
        def value(key):
            return dom.partition(f'data-{key}="')[2].partition('"')[0]
        self.assertEqual(value('heading'), '2 / 5 人 · 5 件実行中')
        self.assertRegex(value('start'), r'×3.*Redraw the garden\s*00:14.*庭+\s*00:14.*⏰.*Report\s*00:04.*×2.*Morning\s*00:04.*Evening\s*00:02')
        self.assertRegex(value('tick'), r'Report\s*00:05.*Evening\s*00:03')
        self.assertEqual(value('fit'), 'true')
        self.assertIn('ほか14件', value('overflow'))
        self.assertNotRegex(value('mask'), 'Redraw|庭|Report|Morning|Evening')
        self.assertNotIn('Redraw', value('two'))
        self.assertRegex(value('two'), r'×2.*庭+\s*00:16.*Report\s*00:06')
        self.assertNotIn('庭', value('one'))
        self.assertRegex(value('one'), r'⏰ .*00:08.*Report')
        self.assertTrue(value('idle').startswith('A|'))
        self.assertNotIn('⏰', value('idle'))
        self.assertTrue(value('ambient').startswith('C|'))

    def test_cron_roster(self):
        view = dashboard.demo(self.cfg, 'busy')
        view.pop('work', None)
        view['rows'][2] = ['gateway', None]
        view['rows'][0] = ['cron', 62]
        view['cron'][:3] = [1, 2, 1]
        view['cron_titles'][0] = status.encode_title('Garden <b>report</b>')
        dom = self.render(None, view=view, setup='Math.random=()=>0;')
        self.assertNotIn('Garden', dom)
        self.assertIn('>⏰ 定期便のお仕事中 CRON<', dom)
        self.assertIn('>🔥 タスクと格闘中 + CRON ×2<', dom)
        self.assertIn('>⚙️ 裏でごそごそ作業中 + CRON<', dom)
        self.cfg['show_titles'] = True
        dom = self.render(None, view=view, setup='Math.random=()=>0;')
        self.assertIn('>Garden &lt;b&gt;report&lt;/b&gt;<', dom)
        self.assertIn('>🔥 タスクと格闘中 + CRON ×2<', dom)

    def test_cron_returns_from_ambient_and_expires(self):
        self.cfg['show_titles'] = True
        dom = self.render('idle', '''
          const at=snapshot.at;
          snapshot.state='busy';snapshot.mode='A';snapshot.rows[0]=['cron',0];
          snapshot.cron[0]=1;snapshot.cron_titles[0]=btoa('Garden');render(at);
          document.body.dataset.started=[document.body.dataset.mode,rows[0].querySelector('span').textContent,
                                         rows[0].lastChild.textContent].join(':');
          snapshot.cron[0]=10000;render(at);
          document.body.dataset.invalid=rows[0].lastChild.textContent;
          snapshot.cron[0]=1;render(at);render(at+5);
          document.body.dataset.expired=rows[0].lastChild.textContent;
        ''', setup='Math.random=()=>0;')
        self.assertIn('data-started="A:⏰ 定期便のお仕事中 CRON:Garden"', dom)
        self.assertIn('data-invalid=""', dom)
        self.assertIn('data-expired=""', dom)
        self.assertIn('>確認不可<', dom)

    def test_titles_and_expiry(self):
        self.cfg['show_titles'] = True
        dom = self.render('busy', '''
          delete snapshot.work;
          const at=snapshot.at;
          snapshot.titles[0]=btoa('Garden plan');render(at);
          document.body.dataset.safe=rows[0].lastChild.textContent;
          snapshot.titles[0]=btoa('line\\nbreak');render(at);
          document.body.dataset.hidden=rows[0].lastChild.textContent;
          snapshot.titles[0]=btoa('Garden plan');render(at+5);
          document.body.dataset.expired=rows[0].lastChild.textContent;
        ''')
        for text in ['data-safe="Garden plan"', 'data-hidden=""', 'data-expired=""', '>確認不可<']:
            self.assertIn(text, dom)

    def test_weather_transitions(self):
        dom = self.render('idle', '''
          const at=snapshot.at;
          for(const [code,kind] of [[300,'rain'],[400,'snow']]){
            receiveWeather([at,2,90,code,4,0,70,false],at);render(at);
            document.body.dataset[kind]=$(kind).getAnimations({subtree:true}).length;
          }
          receiveWeather(null,at);render(at);
          document.body.dataset.last=$('updated').textContent;
          weather[0]=at-3600;render(at);
          document.body.dataset.retained=$('condition').textContent;
          receiveWeather([at,16,60,100,19,null,0,false],at);render(at);
          document.body.dataset.recovered=[$('temp').textContent,$('updated').textContent].join('|');
        ''')
        self.assert_weather(dom, '晴れ', '19°', '—', '60%', '0%')
        for text in ['data-rain="3"', 'data-snow="3"', 'data-last="17:42 JST 更新　 /　 デモ"', 'data-retained="雪"',
                     'data-recovered="16|17:42 JST 更新']:
            self.assertIn(text, dom)

    def test_japanese_reduced_motion(self):
        dom = self.render('idle', '''
          const at=snapshot.at;
          for(const [code,kind] of [[200,'clouds'],[300,'rain'],[400,'snow']]){
            receiveWeather([at,2,90,code,4,0,70,false],at);render(at);
            document.body.dataset[kind]=$(kind).getAnimations({subtree:true}).length;
          }
          receiveWeather(null,at);render(at);
        ''', reduced=True)
        for label in ['data-clouds="0"', 'data-rain="0"', 'data-snow="0"', '>雪<', 'id="updated">17:42 JST 更新　 /　 デモ<']:
            self.assertIn(label, dom)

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
        ''', setup='Math.random=()=>0;')
        self.assertIn('data-phases="dawn,day,dusk,night"', dom)
        self.assertIn('data-mode="A"', dom)
        self.assertIn('>💭 お返事を考え中<', dom)
        self.assertNotIn('Garden plan', dom)

    def test_idle(self):
        dom = self.render('idle')
        for text in ['data-mode="C"', 'data-scene="dusk"', '>東京<', '>17:42<', 'data-sky="part"',
                     '5 月 12 日　火曜日<', '17:40 JST 更新', '>18.5</span><sup>°C<']:
            self.assertIn(text, dom)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Capture synthetic demos or compare a trusted compatible HTML template.')
    parser.add_argument('output', type=Path)
    parser.add_argument('--config', type=Path, default=dashboard.EXAMPLE)
    parser.add_argument('--reference', type=Path)
    parser.add_argument('--legacy-headless', action='store_true', help='use the original headless viewport on Chrome before 132')
    args = parser.parse_args()
    browser = Browser()
    if args.legacy_headless:
        browser.headless = '--headless=old'
    browser.cfg = dashboard.load(args.config)
    output = args.output.resolve()
    output.mkdir(mode=0o700)
    if not args.reference:
        for mode in ('busy', 'idle'):
            browser.render(mode, capture=output/f'{mode}.png', reduced=True, setup='Math.random=()=>0;')
        for label, age in [('live', 0), ('stale', 1200), ('absent', None)]:
            browser.render(None, capture=output/f'{label}.png', reduced=True, weather_age=age)
    else:
        mismatches = []
        for label, code in [('busy', 101), ('fair', 101), ('rain', 300), ('snow', 400)]:
            view = dashboard.demo(browser.cfg, 'busy' if label == 'busy' else 'idle')
            actual, expected = output/f'{label}.png', output/f'reference-{label}.png'
            browser.render(None, view=view, code=code, reduced=True, capture=actual)
            browser.render(None, view=view, code=code, reduced=True, capture=expected, reference=args.reference)
            if actual.read_bytes() != expected.read_bytes():
                mismatches.append(label)
        if mismatches:
            raise SystemExit('Different captures: '+', '.join(mismatches))
