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
                                     ('cron', '⏰ 定期便のお仕事中', ' ×9999'),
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
        self.assertIn('data-live="⏰ 定期便のお仕事中:Garden|☕ 待機中:|A"', body)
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
        source.sql(source.state, "INSERT INTO session_turn_leases VALUES('item',1800000050,1800000300)")
        actions = ['失敗', '完了', '作業を受領']
        for long in ('W'*50, '庭'*50):
            with self.subTest(title=long):
                self.cfg.update(show_titles=True,
                                cron_names={'outside': {'private-one': 'A'+long, 'private-two': 'B'+long}})
                source.sql(source.board, f"UPDATE tasks SET title='<b>{long}'")
                view = source.sample(64)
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
                anonymous = source.sample(66)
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
        self.assertNotIn('>💭 応答<', dom)
        self.assertNotIn('>🔥 タスク<', dom)
        self.assertNotIn('>⏰ CRON<', dom)

    def test_active_survivors_from_sqlite(self):
        from tests import test_status

        for case, starts in [('equal', (-10, -10)), ('capped', (-604810, -604805)), ('near', (-7.5, -6.5))]:
            for ended in (0, 1):
                with self.subTest(case=case, ended=ended):
                    source = test_status.CollectorTest()
                    source.setUp()
                    try:
                        source.cfg.update(agents={'default': '花山春乃'}, show_titles=True,
                                          cron_names={'default': {'private-id': 'Garden'}})
                        self.cfg = source.cfg
                        source.cron()
                        source.sql(source.state, f'''
                            UPDATE sessions SET id='private-a',title=NULL;
                            INSERT INTO sessions SELECT 'private-b',profile_name,source,NULL,NULL,NULL,NULL,NULL,
                                0,0,NULL,0,0,NULL FROM sessions;
                            INSERT INTO session_turn_leases VALUES('private-a',{source.start+starts[0]},1800000300),
                                ('private-b',{source.start+starts[1]},1800000300);
                        ''')
                        before = source.sample(4)
                        refreshed = source.sample(5)
                        sibling = ('private-a', 'private-b')[ended]
                        source.sql(source.state, f"UPDATE sessions SET title='Letter' WHERE id='{sibling}'")
                        named = source.sample(6)
                        source.sql(source.state, f"DELETE FROM session_turn_leases WHERE conversation_id='{sibling}'")
                        after = source.sample(6.8)
                        source.sql(source.state, "UPDATE sessions SET title='Letter'")
                        late = source.sample(8)
                    finally:
                        source.doCleanups()
                    self.assertNotIn('private-', json.dumps([before, refreshed, after, late]))
                    check = '''
                      pending.addEventListener('load',()=>{
                        const data=document.body.dataset, row=rows[0];
                        function record(key){
                          data[key]=[row.children[2].textContent,...[...row.querySelectorAll('small>span')]
                            .flatMap(line=>[line.firstChild.textContent,line.lastChild.textContent])].join('|');
                        }
                        record('initial');Math.random=()=>0.99;
                        snapshot='''+json.dumps(refreshed)+''';render(snapshot.at);record('refresh');
                        function swap(){
                          for(const list of [snapshot.work[0][1],snapshot.work_keys?.[0]]){
                            if(list) [list[0],list[1]]=[list[1],list[0]];
                          }
                          snapshot.rows[0]=snapshot.work[0][1][0].slice(0,2);render(snapshot.at);
                        }
                        swap();record('reverse');swap();
                        snapshot='''+json.dumps(after)+''';render(snapshot.at);record('survivor');
                        render(snapshot.at+1);record('tick');
                        snapshot='''+json.dumps(late)+''';render(snapshot.at);record('late');
                        cfg.show_titles=false;render(snapshot.at);record('masked');
                        render(snapshot.until);cfg.show_titles=true;
                        snapshot='''+json.dumps(refreshed)+''';render(snapshot.at);record('pair');
                        snapshot='''+json.dumps(named)+''';render(snapshot.at);record('named');
                      });
                    '''
                    options = dict(view=before, setup='Math.random=()=>0;')
                    dom = self.render(None, check, **options)
                    def read(key):
                        return dom.partition(f'data-{key}="')[2].partition('"')[0].split('|')
                    stages = {key: read(key) for key in ('initial','refresh','reverse','survivor','tick','late','masked','pair','named')}
                    if destination := os.environ.get('WAFFLE_TEST_CAPTURES'):
                        path = Path(destination)/f'{case}-end-{ended}'
                        path.with_suffix('.json').write_text(json.dumps(stages, ensure_ascii=False, indent=2))
                        self.render(None, check.partition("record('survivor');")[0]+'});',
                                    capture=path.with_suffix('.png'), **options)
                    first = read('initial')
                    header = first[0].removesuffix(' ×3')
                    self.assertEqual(len({header, first[1], first[3]}), 3)
                    self.assertEqual(first[5:], ['⏰ Garden', '00:04'])
                    self.assertEqual(read('refresh')[0], first[0])
                    self.assertEqual(read('refresh')[1::2], first[1::2])
                    with self.subTest(update='reverse'):
                        self.assertEqual(read('reverse')[1::2], [first[3], first[1], first[5]])
                    with self.subTest(update='late sibling title'):
                        expected = read('pair')[1::2]
                        expected[ended] = '💭 Letter'
                        self.assertEqual(read('named')[1::2], expected)
                    survivor = first[3 if ended == 0 else 1]
                    seconds = int(6.8-starts[1-ended])
                    elapsed = '7日以上' if case=='capped' else f'00:{seconds:02}'
                    tick = '7日以上' if case=='capped' else f'00:{seconds+1:02}'
                    self.assertEqual(read('survivor'), [header+' ×2', survivor, elapsed, '⏰ Garden', '00:06'])
                    self.assertEqual(read('tick'), [header+' ×2', survivor, tick, '⏰ Garden', '00:07'])
                    self.assertEqual(read('late')[1::2], ['💭 Letter', '⏰ Garden'])
                    self.assertNotRegex('|'.join(read('masked')), 'Letter|Garden|private-')

    def test_keyed_detail_survives_singleton(self):
        self.cfg.update(agents={'default': '花山春乃', 'art': '森野秋人'}, show_titles=True)
        for survivor in ('A', 'B'):
            with self.subTest(survivor=survivor):
                check = f"const keep='{survivor}';" + '''
                  const stages={}, row=rows[0];
                  let draws=0, choice=0;
                  Math.random=()=>{draws++;return choice;};
                  function sample(stage,at,ids,peer=false,title=null){
                    const work=[ids,peer?'P':''].map(group=>[group.length,[...group].map(id=>
                      ['turn',at-({C:103,D:108,E:109,F:106,P:105}[id]??90),title&&id===keep?btoa(title):null])]);
                    Object.assign(snapshot,{mode:'A',state:'busy',at,until:at+5,events:[],history:[],
                      rows:work.map(([,items])=>items[0]?.slice(0,2)??['idle',null]),cron:[0,0],work,
                      work_keys:[ids,peer?'P':''].map(group=>[...group].map(id=>id.repeat(16))),
                      titles:[title?btoa(title):null,null]});
                    render(at);
                    stages[stage]=[row.children[2].textContent,row.children[3].textContent,
                      rows[1].children[2].textContent,draws,...[...row.querySelectorAll('small>span')]
                        .flatMap(line=>[line.firstChild.textContent,line.lastChild.textContent])];
                    if(ids.length===1) stages[stage].push(row.children[4].textContent);
                    document.body.dataset.stages=JSON.stringify(stages);
                  }
                  sample('pair',100,'AB');
                  choice=keep==='B'?0:0.99;
                  sample('alone',101,keep);
                  sample('refresh',102,keep);
                  sample('joined',103,keep+'C');
                  choice=keep==='B'?0.12:0;
                  sample('peer',105,keep,true);
                  sample('again',106,keep+'F',true);
                  sample('title',107,keep,true,'Letter');
                  sample('replacement',108,'D',true);
                  sample('fresh',109,'DE',true);
                '''
                dom = self.render('idle', check)
                stages = json.loads(dom.partition('data-stages="')[2].partition('"')[0].replace('&quot;', '"'))
                if destination := os.environ.get('WAFFLE_TEST_CAPTURES'):
                    path = Path(destination)/f'keep-{survivor}'
                    path.with_suffix('.json').write_text(json.dumps(stages, ensure_ascii=False, indent=2))
                    for stage in ('pair','refresh','joined','peer','again'):
                        start = check.index(f"sample('{stage}'")
                        self.render('idle', check[:check.index(';', start)+1], capture=Path(f'{path}-{stage}.png'))
                pair = stages['pair']
                header = pair[0].removesuffix(' ×2')
                phrase = pair[4 if survivor=='A' else 6]
                self.assertEqual(len({header, pair[4], pair[6]}), 3)
                self.assertEqual(pair[5::2], ['00:10', '00:10'])
                for stage, timer in [('alone','00:11'), ('refresh','00:12')]:
                    self.assertEqual(stages[stage], [header, timer, pair[2], pair[3], ''])
                for stage, timer in [('joined','00:13'), ('again','00:16')]:
                    with self.subTest(stage=stage):
                        current = stages[stage]
                        self.assertEqual(current[:2], [pair[0], ''])
                        self.assertEqual(current[4:6], [phrase, timer])
                        self.assertEqual(current[7], '00:00')
                        self.assertEqual(len({header, current[2], phrase, current[6]}), 4)
                self.assertNotEqual(stages['peer'][2], phrase)
                self.assertEqual(stages['peer'][2], stages['again'][2])
                self.assertEqual(stages['title'][-1], 'Letter')
                self.assertEqual(stages['replacement'][-1], '')
                self.assertNotIn('Letter', stages['fresh'])
                self.assertEqual(stages['fresh'][3], stages['replacement'][3]+2)

    def test_near_clock_survivors(self):
        self.cfg.update(agents={'default': '花山春乃'}, show_titles=True)
        check = '''
          const data=document.body.dataset, row=rows[0];
          snapshot.mode='A';snapshot.state='busy';snapshot.events=[];snapshot.history=[];
          function sample(key,at,turns,cron){
            const items=turns.map(([seconds,name])=>['turn',seconds,name?btoa(name):null]);
            items.push(['cron',cron,btoa('Garden')]);
            Object.assign(snapshot,{at,until:at+5,rows:[items[0].slice(0,2)],cron:[1],work:[[items.length,items]]});
            render(at);
            data[key]=[row.children[2].textContent,...[...row.querySelectorAll('small>span')]
              .flatMap(line=>[line.firstChild.textContent,line.lastChild.textContent])].join('|');
          }
          sample('before',100,[[11],[10]],40);
          Math.random=()=>0.99;
          sample('after',102.8,[[13]],42);
          sample('pair',110,[[21],[20]],50);
          sample('reverse',112.8,[[23],[24]],52);
          sample('late',114.8,[[26,'Letter'],[25]],54);
          cfg.show_titles=false;
          sample('masked',115.8,[[27,'Letter'],[26]],55);
          cfg.show_titles=true;
          sample('adjacent',160,[[11],[10]],100);
          sample('shift',162.8,[[13],[12]],102);
          sample('newpair',180,[[11],[10]],120);
          sample('newtitle',182.8,[[14,'Letter'],[13]],122);
        '''
        dom = self.render('idle', check, setup='Math.random=()=>0;')
        if destination := os.environ.get('WAFFLE_TEST_CAPTURES'):
            for key in ['before', 'after', 'reverse', 'late', 'masked']:
                start = check.index(f"sample('{key}'")
                self.render('idle', check[:check.index(';', start)+1], setup='Math.random=()=>0;',
                            capture=Path(destination)/f'near-{key}.png')
        def read(key):
            return dom.partition(f'data-{key}="')[2].partition('"')[0].split('|')
        before, after, pair, reverse, late, masked = map(read, ('before','after','pair','reverse','late','masked'))
        header = before[0].removesuffix(' ×3')
        self.assertEqual(len({header, before[1], before[3]}), 3)
        self.assertEqual(before[2::2], ['00:11', '00:10', '00:40'])
        with self.subTest(transition='unnamed ends'):
            self.assertEqual(after, [header+' ×2', before[3], '00:13', '⏰ Garden', '00:42'])
        with self.subTest(transition='reorder'):
            self.assertEqual(reverse, [before[0], pair[3], '00:23', pair[1], '00:24', '⏰ Garden', '00:52'])
        with self.subTest(transition='title arrives'):
            self.assertEqual(late, [before[0], '💭 Letter', '00:26', pair[3], '00:25', '⏰ Garden', '00:54'])
        self.assertEqual((masked[0], masked[3], masked[6]), (before[0], pair[3], '00:55'))
        self.assertNotRegex('|'.join(masked), 'Garden|Letter')
        adjacent = read('adjacent')
        self.assertEqual(read('shift'), [before[0], adjacent[1], '00:13', adjacent[3], '00:12', '⏰ Garden', '01:42'])
        self.assertEqual(read('newtitle'), [before[0], '💭 Letter', '00:14', read('newpair')[3], '00:13', '⏰ Garden', '02:02'])

    def test_indistinguishable_clocks(self):
        self.cfg.update(agents={'default': '花山春乃'}, show_titles=True)
        for case, seconds in [('equal', 11), ('capped', 604800)]:
            with self.subTest(case=case):
                check = f'const elapsed={seconds};'+'''
                  const data=document.body.dataset, row=rows[0], at=snapshot.at;
                  snapshot.mode='A';snapshot.state='busy';snapshot.cron=[1];
                  function sample(key,delta,turns){
                    const items=turns.map(name=>['turn',Math.min(604800,elapsed+delta),name]);
                    items.push(['cron',40+delta,btoa('Garden')]);
                    Object.assign(snapshot,{at:at+delta,until:at+delta+5,rows:[items[0].slice(0,2)],work:[[items.length,items]]});
                    render(snapshot.at);
                    data[key]=[...row.querySelectorAll('small>span')].map(line=>line.textContent).join('|');
                  }
                  sample('pair',0,[null,null]);
                  sample('named',1,[btoa('Letter'),null]);
                  render(at+7);
                  sample('fresh',10,[null,null]);
                  sample('one',11,[null]);
                '''
                dom = self.render('idle', check, setup='Math.random=()=>0;')
                stages = {key: dom.partition(f'data-{key}="')[2].partition('"')[0].split('|')
                          for key in ('pair', 'named', 'fresh', 'one')}
                if destination := os.environ.get('WAFFLE_TEST_CAPTURES'):
                    (Path(destination)/f'{case}.json').write_text(json.dumps(stages, ensure_ascii=False, indent=2))
                self.assertNotEqual(stages['pair'][0], stages['pair'][1])
                self.assertNotEqual(stages['fresh'][0], stages['fresh'][1])
                self.assertTrue(stages['named'][0].startswith('💭 Letter'))
                self.assertEqual(stages['one'][1], '⏰ Garden00:51')
                self.assertTrue(stages['one'][0].endswith('7日以上' if case=='capped' else '00:22'))

    def test_seven_working_first(self):
        names = ['花山春乃', '森川夏樹', '海原秋音', '雪谷冬香', '星空光', '月丘明里', '朝野小鳥']
        self.cfg.update(agents={f'person{i}': name for i, name in enumerate(names)}, show_titles=True,
                        avatars={'person5': 'moon.png', 'person6': 'bird.png'})
        check = '''
          const data=document.body.dataset, at=snapshot.at;
          snapshot.mode='A';snapshot.state='busy';snapshot.gateway=0;
          snapshot.events=[[at,6,'completed']];snapshot.notice=at;
          const portraits=rows.map(r=>r.firstElementChild);
          const replies=[['turn',63,null],['turn',32,null],['task',20,btoa('Plan')]];
          const jobs=[['cron',92,btoa('Garden')]];
          function stage(key,groups){
            snapshot.work=rows.map((_,i)=>[groups[i]?.length||0,groups[i]||[]]);
            snapshot.rows=snapshot.work.map(([n,list])=>n?list[0].slice(0,2):['idle',null]);
            snapshot.cron=snapshot.work.map(([,list])=>list.filter(w=>w[0]==='cron').length);
            snapshot.cron_titles[5]=btoa('Garden');
            render(snapshot.at);
            const roster=[...$('roster').children];
            data[key]=roster.map(r=>r.querySelector('b').textContent).join('|');
            data[key+'identity']=roster.every(r=>{
              const i=names.indexOf(r.querySelector('b').textContent), list=groups[i]||[];
              const clocks=[...r.querySelectorAll('time')].filter(t=>t.textContent).map(t=>t.textContent);
              return r.firstElementChild===portraits[i] && r.classList.contains('quiet')===!list.length &&
                (list.length<2||r.children[2].textContent.endsWith('×'+list.length)) &&
                clocks.join() === (list.length?list.map(([,t])=>duration(t,0)).join():'—');
            }) && $('events').querySelector('.who')?.textContent===names[6] && $('notice').textContent.includes(names[6]);
            const labels=[...document.querySelectorAll('article>span,article small>span>span')]
              .map(el=>el.textContent.split(' ×')[0]);
            data[key+'unique']=new Set(labels).size===labels.length;
            data[key+'fit']=roster.at(-1).getBoundingClientRect().bottom<=document.querySelector('footer').getBoundingClientRect().top &&
              roster.every(r=>r.scrollHeight<=r.clientHeight && [...r.querySelectorAll('b,span,time,small')].every(e=>e.scrollWidth<=e.clientWidth));
          }
          stage('idle',{});
          stage('cron',{5:jobs});
          stage('mixed',{5:jobs,6:replies});
          data.detail=rows[6].innerText.replaceAll(/\\s+/g,' ');
          data.job=rows[5].innerText.replaceAll(/\\s+/g,' ');
          const lines=()=>[...rows[6].querySelectorAll('small>span>span')].map(e=>e.textContent);
          const before=lines();render(at+1);data.tick=rows[6].innerText.replaceAll(/\\s+/g,' ');
          snapshot.at++;snapshot.until++;
          const later=replies.map(([k,t,v])=>[k,t+1,v]);
          stage('joined',{1:[['task',1,null]],5:jobs,6:later});
          data.stable=JSON.stringify(before)===JSON.stringify(lines());
          Math.random=()=>0.99;snapshot.at+=0.8;snapshot.until+=0.8;
          later[1][1]++;
          stage('refresh',{6:[later[1],later[0],later[2]]});
          data.reversed=lines()[0]===before[1]&&lines()[1]===before[0];
          later[0][2]=btoa('Letter');stage('late',{6:later});
          data.latework=lines().join('|');
          stage('ended',{6:later.slice(1)});data.kept=lines()[0]===before[1];
          cfg.show_titles=false;render(snapshot.at);data.mask=rows[6].innerText.includes('Plan');cfg.show_titles=true;
          stage('all',rows.map((_,i)=>[['turn',i,null]]));
          stage('parallel',rows.map((_,i)=>[...replies.slice(0,2),['turn',i,null]]));
          data.words=[...document.querySelectorAll('article small>span>span')].map(e=>e.textContent).join('|');
          stage('done',{});
        '''
        options = dict(missing='bird.png', setup='Math.random=()=>0;')
        dom = self.render('idle', check, window='1920,1280', **options)
        if destination := os.environ.get('WAFFLE_TEST_CAPTURES'):
            for key in ['idle', 'cron', 'mixed', 'joined', 'refresh', 'late', 'ended', 'all', 'parallel', 'done']:
                start = check.index(f"stage('{key}'")
                self.render('idle', check[:check.index(';', start)+1], reduced=True,
                            capture=Path(destination)/f'roster-{key}.png', **options)
        def value(key):
            return dom.partition(f'data-{key}="')[2].partition('"')[0]
        for key, active in [('idle', []), ('cron', [5]), ('mixed', [5, 6]), ('joined', [1, 5, 6]),
                            ('refresh', [6]), ('late', [6]), ('ended', [6]), ('all', list(range(7))),
                            ('parallel', list(range(7))), ('done', [])]:
            with self.subTest(stage=key):
                order = active + [i for i in range(7) if i not in active]
                self.assertEqual(value(key).split('|'), [names[i] for i in order])
                self.assertEqual(value(key+'fit'), 'true')
                self.assertEqual(value(key+'unique'), 'true')
                self.assertEqual(value(key+'identity'), 'true')
        self.assertEqual(value('reversed'), 'true')
        self.assertRegex(value('detail'), r'朝野小鳥.*×3.*💭 [^0-9 ]{4,} *01:03.*💭 [^0-9 ]{4,} *00:32.*🔥 Plan *00:20')
        self.assertRegex(value('job'), r'月丘明里.*⏰.*01:32.*Garden')
        self.assertRegex(value('tick'), r'01:04.*00:33.*00:21')
        self.assertEqual((value('stable'), value('kept'), value('mask')), ('true', 'true', 'false'))
        self.assertRegex(value('latework'), r'^💭 Letter\|💭 .+\|🔥 Plan$')
        for word in value('words').split('|'):
            self.assertRegex(word, r'^💭 [^0-9０-９# ]{4,}$')
        self.assertIn('class="who">朝野小鳥<', dom)
        self.assertIn('id="notice">✅ 朝野小鳥', dom)
        self.assertIn('moon.png', dom)
        self.assertIn('<i>朝</i>', dom)

    def test_roster_columns_with_parallel_work(self):
        self.check_roster_columns('Garden', 0, 'roster-columns')

    def test_single_title_beside_parallel_work(self):
        self.check_roster_columns('Review CRON task: confirm morning delivery today', 0.8, 'long')

    def check_roster_columns(self, title, draw, capture):
        names = ['花山春乃', '森川夏樹', '海原秋音', '雪谷冬香', '星空光', '月丘明里', '朝野小鳥']
        self.cfg.update(agents={f'person{i}': name for i, name in enumerate(names)}, avatars={}, show_titles=True)
        check = '''
          snapshot.mode='A';snapshot.state='busy';snapshot.gateway=0;
          snapshot.work=[
            [1,[['cron',92,btoa(title)]]],
            [2,[['turn',63,null],['turn',32,null]]],
            [3,[['task',604799,btoa('Plan')],['cron',51,btoa('cron')],['turn',30,null]]],
            [17,[['turn',3700,btoa('Letter')],['task',20,null],['cron',9,null]]],
            [1,[['task',15,null]]],[0,[]],[0,[]]];
          snapshot.rows=snapshot.work.map(([n,list])=>n?list[0].slice(0,2):['idle',null]);
          snapshot.cron=[1,0,1,1,0,0,0];snapshot.cron_titles[0]=btoa(title);
          render(snapshot.at);
          const range=document.createRange(), textRect=el=>{
            range.selectNodeContents(el);return range.getBoundingClientRect();
          };
          const data=document.body.dataset;
          const lines=[...document.querySelectorAll('article:not(.parallel),article small>span')];
          data.avatars=rows.map(r=>r.firstChild.getBoundingClientRect().left);
          data.names=rows.map(r=>textRect(r.querySelector('b')).left);
          data.work=lines.map(l=>textRect(l.querySelector('span')).left).concat(textRect(rows[0].lastChild).left);
          const screenRect=document.querySelector('section').getBoundingClientRect();
          data.size=[screenRect.width,screenRect.height].join('x');
          data.timers=lines.map(l=>textRect(l.querySelector('time')).right);
          const row=rows[0], subtitle=row.lastChild, bounds=textRect(subtitle);
          data.titlebox=[subtitle.scrollWidth,subtitle.clientWidth,subtitle.scrollHeight,subtitle.clientHeight,
                         bounds.left,bounds.right,bounds.top,bounds.bottom];
          data.fit=bounds.width>0 && bounds.right<=row.getBoundingClientRect().right+0.5 &&
            bounds.top>=Math.max(textRect(row.children[2]).bottom,textRect(row.children[3]).bottom) &&
            bounds.bottom<=row.getBoundingClientRect().bottom && lines.every(l=>{
            const label=textRect(l.querySelector('span')), timer=textRect(l.querySelector('time'));
            return label.width>0 && timer.width>0 && label.right<timer.left && timer.right<=l.getBoundingClientRect().right+0.5;
          }) && [...document.querySelectorAll('article,article b,article span,article small,article time')]
            .every(e=>e.scrollWidth<=e.clientWidth && e.scrollHeight<=e.clientHeight);
        '''
        options = dict(setup=f'Math.random=()=>{draw};const title={json.dumps(title)};', reduced=True)
        dom = self.render('idle', check, window='1920,1280', **options)
        if destination := os.environ.get('WAFFLE_TEST_CAPTURES'):
            print(capture, dom.partition('data-titlebox="')[2].partition('"')[0])
            self.render('idle', check, capture=Path(destination)/f'{capture}.png', **options)
            self.render('idle', check, window='1280,720', capture=Path(destination)/f'{capture}-narrow.png', **options)
        self.assertIn('data-size="1920x1080"', dom.partition('<section')[0])
        for key, count in [('avatars', 7), ('names', 7), ('work', 13), ('timers', 12)]:
            with self.subTest(column=key):
                edges = list(map(float, dom.partition(f'data-{key}="')[2].partition('"')[0].split(',')))
                if destination:
                    print(key, edges)
                self.assertEqual(len(edges), count)
                self.assertLessEqual(max(edges)-min(edges), 0.5, edges)
        self.assertIn('data-fit="true"', dom.partition('<section')[0])
        for text in [*names, title, '🔥 Plan', '⏰ cron', '💭 Letter', 'ほか14件', '167:59:59', '1:01:40']:
            self.assertIn('>'+text+'<', dom)

    def test_parallel_column_stability(self):
        long_title = 'Review CRON task: confirm morning delivery today'
        cjk_title = '朝の定期レポート配信と最終確認の作業'
        cases = [
            ('seven-1080p', ['花山春乃', '森川夏樹', '海原秋音', '雪谷冬香', '星空光', '月丘明里', '朝野小鳥'],
             '1920,1280', '1920,1080', 1920, 1080),
            ('seven-720p', ['花山春乃', '森川夏樹', '海原秋音', '雪谷冬香', '星空光', '月丘明里', '朝野小鳥'],
             '1280,920', '1280,720', 1280, 720),
            ('five-1080p', ['花山春乃', '森川夏樹', '海原秋音', '雪谷冬香', '星空光'],
             '1920,1280', '1920,1080', 1920, 1080),
        ]
        for case, names, dom_window, capture_window, expected_w, expected_h in cases:
            with self.subTest(case=case):
                self.cfg.update(agents={f'person{i}': name for i, name in enumerate(names)},
                                avatars={}, show_titles=True)
                n = len(names)
                base_view = dashboard.demo(self.cfg, 'busy')
                at = base_view['at']

                def make_view(step, member1_work, member1_cron=0):
                    work = [
                        [1, [['cron', 92, status.encode_title(long_title)]]],
                        member1_work,
                        [1, [['task', 15, None]]],
                    ]
                    if n >= 7:
                        work.append([1, [['turn', 40, status.encode_title(cjk_title)]]])
                    while len(work) < n:
                        work.append([0, []])
                    rows = [items[0][:2] if count else ['idle', None] for count, items in work]
                    cron = [1, member1_cron, *[0]*(n-2)]
                    titles = [None]*n
                    if n >= 7:
                        titles[3] = status.encode_title(cjk_title)
                    cron_titles = [status.encode_title(long_title), *[None]*(n-1)]
                    return dict(
                        base_view, at=at+step, until=at+step+5, mode='A', state='busy', gateway=0,
                        rows=rows, cron=cron, work=work, titles=titles, cron_titles=cron_titles,
                        events=[], history=[], notice=None,
                    )

                views = {
                    'single1': make_view(0, [1, [['turn', 63, None]]]),
                    'parallel2': make_view(1, [2, [['turn', 64, None], ['turn', 32, None]]]),
                    'parallel3': make_view(2, [3, [['turn', 65, None], ['turn', 33, None],
                                                   ['task', 20, status.encode_title('Plan')]]]),
                    'return1': make_view(3, [1, [['turn', 66, None]]]),
                    'overflow': make_view(4, [17, [['turn', 67, status.encode_title('Letter')],
                                                   ['task', 21, None], ['cron', 9, None]]], member1_cron=1),
                    'return2': make_view(5, [1, [['turn', 68, None]]]),
                }
                phase_order = ['single1', 'parallel2', 'parallel3', 'return1', 'overflow', 'return2']
                check = f'''
                  const transitionViews = {json.dumps(views)};
                  const phaseOrder = {json.dumps(phase_order)};
                  const range = document.createRange();
                  const textRect = el => {{ range.selectNodeContents(el); return range.getBoundingClientRect(); }};
                  const rectObj = r => ({{left: +r.left.toFixed(2), right: +r.right.toFixed(2),
                                          top: +r.top.toFixed(2), bottom: +r.bottom.toFixed(2),
                                          width: +r.width.toFixed(2), height: +r.height.toFixed(2)}});
                  function measurePhase(phase) {{
                    const screen = document.querySelector('section').getBoundingClientRect();
                    const footerTop = document.querySelector('footer').getBoundingClientRect().top;
                    const ordered = [...$('roster').children];
                    const members = rows.map((row, idx) => {{
                      const parallel = row.classList.contains('parallel');
                      const rRect = row.getBoundingClientRect();
                      const avatarRect = row.firstChild.getBoundingClientRect();
                      const nameRect = textRect(row.children[1]);
                      const workLefts = parallel
                        ? [...row.querySelectorAll('small>span>span')].map(e => +textRect(e).left.toFixed(2))
                        : [+textRect(row.children[2]).left.toFixed(2)];
                      const timerRights = parallel
                        ? [...row.querySelectorAll('small>span>time')].map(e => +textRect(e).right.toFixed(2))
                        : [+textRect(row.children[3]).right.toFixed(2)];
                      const sub = row.children[4];
                      let title = null;
                      if (!parallel && sub.textContent) {{
                        const tRect = textRect(sub);
                        const spanRect = textRect(row.children[2]);
                        const timeRect = textRect(row.children[3]);
                        title = {{
                          text: sub.textContent,
                          ...rectObj(tRect),
                          scrollWidth: sub.scrollWidth, clientWidth: sub.clientWidth,
                          scrollHeight: sub.scrollHeight, clientHeight: sub.clientHeight,
                          fits: tRect.width > 0 && tRect.right <= rRect.right + 0.5 &&
                                tRect.top >= Math.max(spanRect.bottom, timeRect.bottom) - 0.5 &&
                                tRect.bottom <= rRect.bottom + 0.5 &&
                                sub.scrollWidth <= sub.clientWidth && sub.scrollHeight <= sub.clientHeight,
                        }};
                      }}
                      let parallelCheck = null;
                      if (parallel) {{
                        const detailLines = [...row.querySelectorAll('small>span')];
                        const workEdge = Math.min(...workLefts);
                        const sumRect = textRect(row.children[2]);
                        const badgeEl = row.children[3];
                        const hasBadge = badgeEl.textContent.length > 0;
                        const badgeRect = hasBadge ? textRect(badgeEl) : null;
                        const badgeOk = !hasBadge || (
                          badgeRect.width > 0 && badgeRect.right <= workEdge - 1 &&
                          badgeRect.bottom <= rRect.bottom + 0.5 &&
                          (badgeRect.top >= sumRect.bottom - 0.5 ||
                           (badgeRect.left >= nameRect.right + 2 && badgeRect.bottom <= sumRect.top + 0.5))
                        );
                        parallelCheck = {{
                          detailCount: detailLines.length,
                          summaryText: row.children[2].textContent,
                          badgeText: badgeEl.textContent,
                          nameRight: +nameRect.right.toFixed(2),
                          summaryRight: +sumRect.right.toFixed(2),
                          badgeRight: badgeRect ? +badgeRect.right.toFixed(2) : null,
                          col2Fit: nameRect.right <= workEdge - 1 && sumRect.right <= workEdge - 1 &&
                                   sumRect.top >= nameRect.bottom - 0.5 && sumRect.bottom <= rRect.bottom + 0.5 && badgeOk,
                          detailFit: detailLines.every(l => {{
                            const lr = textRect(l.querySelector('span')), tr = textRect(l.querySelector('time'));
                            const box = l.getBoundingClientRect();
                            return lr.width > 0 && tr.width > 0 && lr.right < tr.left && tr.right <= box.right + 0.5;
                          }}),
                        }};
                      }}
                      const noClip = [row, ...row.querySelectorAll('b,span,time,small')].every(
                        e => e.scrollWidth <= e.clientWidth && e.scrollHeight <= e.clientHeight
                      );
                      return {{
                        index: idx,
                        name: row.children[1].textContent,
                        parallel,
                        avatarLeft: +avatarRect.left.toFixed(2),
                        nameLeft: +nameRect.left.toFixed(2),
                        nameRight: +nameRect.right.toFixed(2),
                        rowTop: +rRect.top.toFixed(2),
                        rowBottom: +rRect.bottom.toFixed(2),
                        rowHeight: +rRect.height.toFixed(2),
                        workLefts,
                        timerRights,
                        title,
                        parallelCheck,
                        noClip,
                      }};
                    }});
                    return {{
                      phase,
                      screen: rectObj(screen),
                      footerFit: ordered.at(-1).getBoundingClientRect().bottom <= footerTop + 0.5,
                      order: ordered.map(r => r.children[1].textContent),
                      members,
                    }};
                  }}
                  pending.addEventListener('load', () => {{
                    const report = {{}};
                    report.single1 = measurePhase('single1');
                    for (const phase of phaseOrder.slice(1)) {{
                      snapshot = transitionViews[phase];
                      render(snapshot.at);
                      report[phase] = measurePhase(phase);
                    }}
                    document.body.dataset.report = JSON.stringify(report);
                  }});
                '''
                options = dict(view=views['single1'], setup='Math.random=()=>0;', reduced=True)
                dom = self.render(None, check, window=dom_window, **options)
                raw = dom.partition('data-report="')[2].partition('"')[0].replace('&quot;', '"')
                report = json.loads(raw)

                if destination := os.environ.get('WAFFLE_TEST_CAPTURES'):
                    dest = Path(destination)
                    dest.mkdir(parents=True, exist_ok=True)
                    (dest / f'{case}-coords.json').write_text(
                        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8'
                    )
                    for phase in ('single1', 'parallel2', 'parallel3', 'return1', 'overflow'):
                        steps = phase_order[:phase_order.index(phase) + 1]
                        cap_check = f'''
                          const transitionViews = {json.dumps(views)};
                          const steps = {json.dumps(steps)};
                          pending.addEventListener('load', () => {{
                            for (const p of steps.slice(1)) {{
                              snapshot = transitionViews[p];
                              render(snapshot.at);
                            }}
                          }});
                        '''
                        self.render(None, cap_check, window=capture_window,
                                    capture=dest / f'{case}-{phase}.png', **options)

                scale = expected_w / 1920.0
                expected_avatar = 80.0 * scale
                expected_name = 170.0 * scale
                expected_work = 410.0 * scale
                expected_timer = 1180.0 * scale
                initial = report['single1']
                self.assertAlmostEqual(initial['screen']['width'], expected_w, delta=0.5)
                self.assertAlmostEqual(initial['screen']['height'], expected_h, delta=0.5)

                expected_details = {'single1': 0, 'parallel2': 2, 'parallel3': 3,
                                    'return1': 0, 'overflow': 3, 'return2': 0}
                for phase in phase_order:
                    st = report[phase]
                    with self.subTest(phase=phase):
                        self.assertTrue(st['footerFit'], st)
                        self.assertEqual(st['order'], names)
                        for idx, member in enumerate(st['members']):
                            base = initial['members'][idx]
                            self.assertAlmostEqual(member['avatarLeft'], expected_avatar, delta=0.5, msg=member)
                            self.assertAlmostEqual(member['nameLeft'], expected_name, delta=0.5, msg=member)
                            self.assertAlmostEqual(member['avatarLeft'], base['avatarLeft'], delta=0.5, msg=member)
                            self.assertAlmostEqual(member['nameLeft'], base['nameLeft'], delta=0.5, msg=member)
                            for wl in member['workLefts']:
                                self.assertAlmostEqual(wl, expected_work, delta=0.5, msg=(phase, member))
                                self.assertAlmostEqual(wl, base['workLefts'][0], delta=0.5, msg=(phase, member))
                            for tr in member['timerRights']:
                                self.assertAlmostEqual(tr, expected_timer, delta=0.5, msg=(phase, member))
                                self.assertAlmostEqual(tr, base['timerRights'][0], delta=0.5, msg=(phase, member))
                            self.assertTrue(member['noClip'], (phase, member))
                            if idx != 1:
                                self.assertFalse(member['parallel'], (phase, member))
                                self.assertAlmostEqual(member['rowTop'], base['rowTop'], delta=0.5, msg=(phase, member))
                                self.assertAlmostEqual(member['rowHeight'], base['rowHeight'], delta=0.5, msg=(phase, member))
                                if base['title'] is not None:
                                    self.assertIsNotNone(member['title'], (phase, member))
                                    self.assertAlmostEqual(member['title']['left'], expected_work, delta=0.5, msg=(phase, member))
                                    self.assertAlmostEqual(member['title']['left'], base['title']['left'], delta=0.5, msg=(phase, member))
                                    self.assertTrue(member['title']['fits'], (phase, member))
                            else:
                                exp_d = expected_details[phase]
                                self.assertEqual(member['parallel'], exp_d > 1, (phase, member))
                                if exp_d > 1:
                                    pc = member['parallelCheck']
                                    self.assertEqual(pc['detailCount'], exp_d, (phase, pc))
                                    self.assertTrue(pc['col2Fit'], (phase, pc))
                                    self.assertTrue(pc['detailFit'], (phase, pc))
                                    if phase == 'overflow':
                                        self.assertEqual(pc['badgeText'], 'ほか14件', pc)
                                    else:
                                        self.assertEqual(pc['badgeText'], '', pc)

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
            data[key]=rows.map(r=>r.querySelector('span').textContent.split(' ×')[0]).join('|')+'|'+draws;
          }
          record('start',1);record('many',2);record('single',1);record('exit',0);record('again',1);
        ''', setup='let draws=0; Math.random=()=>{draws++;return 0.5};').partition('<section')[0]
        def read(key):
            return dom.partition(f'data-{key}="')[2].partition('"')[0].split('|')
        start = read('start')
        self.assertEqual(start[0], '⏰ 定期の仕事を実行中')
        self.assertTrue(start[1].startswith('⏰ '))
        self.assertNotEqual(start[0], start[1])
        # Two new detail phrases; neither header is redrawn on either transition.
        expanded = [*start[:2], str(int(start[2])+2)]
        self.assertEqual(read('many'), expanded)
        self.assertEqual(read('single'), expanded)
        self.assertTrue(read('exit')[0].startswith('☕ '))
        self.assertEqual(read('again')[1], start[1])
        self.assertEqual(int(read('again')[2]), int(expanded[2])+2)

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
        view = source.sample(64)
        source.sql(source.state, "DELETE FROM session_turn_leases WHERE conversation_id='item'")
        two = source.sample(66)
        source.sql(source.state, 'DELETE FROM session_turn_leases')
        one = source.sample(68)
        for home in (source.root, source.root/'profiles'/'art'):
            source.sql(home/'cron'/'executions.db', "UPDATE executions SET status='completed'")
        idle = source.sample(70)
        ambient = source.sample(72)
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
        self.assertRegex(value('start'), r'×3.*Redraw the garden\s*01:14.*庭+\s*01:14.*⏰.*Report\s*01:04.*×2.*Morning\s*01:04.*Evening\s*01:02')
        self.assertRegex(value('tick'), r'Report\s*01:05.*Evening\s*01:03')
        self.assertEqual(value('fit'), 'true')
        self.assertIn('ほか14件', value('overflow'))
        self.assertNotRegex(value('mask'), 'Redraw|庭|Report|Morning|Evening')
        self.assertNotIn('Redraw', value('two'))
        self.assertRegex(value('two'), r'×2.*庭+\s*01:16.*Report\s*01:06')
        self.assertNotIn('庭', value('one'))
        self.assertRegex(value('one'), r'⏰ .*01:08.*Report')
        self.assertTrue(value('idle').startswith('C|'))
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
        self.assertIn('>⏰ 定期便のお仕事中<', dom)
        self.assertIn('aria-label="CRON"', dom)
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
        self.assertIn('data-started="A:⏰ 定期便のお仕事中:Garden"', dom)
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

    def test_manual_claim_footer_signal_from_sqlite(self):
        from tests import test_status

        source = test_status.CollectorTest()
        self.addCleanup(source.doCleanups)
        source.setUp()
        source.cfg.update(agents={'default': '花山春乃'}, show_titles=True)
        self.cfg = source.cfg
        source.reader = status.Collector(source.root, source.cfg)
        source.manual_board(assignee='default', profile='default',
                            task_lock='manual:default', run_lock='manual:default', title='手動確認')
        active = source.sample(454)
        self.assertNotRegex(json.dumps(active), 'private-manual-task|manual:default')
        dom = self.render(None, view=active, setup='Math.random=()=>0;')
        self.assertIn('data-mode="A"', dom)
        self.assertIn('id="signal">作業中<', dom)
        self.assertNotIn('id="signal">確認不可<', dom)
        self.assertIn('id="active">1<', dom)
        self.assertIn('>07:34<', dom)
        self.assertIn('>手動確認<', dom)
        self.assertNotRegex(dom, 'private-manual-task|manual:default')

        expired = source.sample(900)
        self.assertEqual(expired['state'], 'idle')
        self.assertEqual(expired['mode'], 'C')
        self.assertEqual(expired['today'], 0)
        dom = self.render(None, view=expired, setup='Math.random=()=>0;')
        self.assertIn('data-mode="C"', dom)
        self.assertIn('id="signal">待機中<', dom)
        self.assertIn('本日完了　0 件', dom)
        self.assertNotIn('id="signal">確認不可<', dom)

        source.sql(source.board, f'''
            UPDATE tasks SET status='done',completed_at={source.start+901} WHERE id='private-manual-task';
            UPDATE task_runs SET status='done',ended_at={source.start+901} WHERE id=1;
            INSERT INTO task_events VALUES('private-manual-task',1,'completed',{source.start+901});
        ''')
        recovered = source.sample(902)
        self.assertEqual(recovered['state'], 'idle')
        self.assertEqual(recovered['mode'], 'C')
        dom = self.render(None, view=recovered, setup='Math.random=()=>0;')
        self.assertIn('data-mode="C"', dom)
        self.assertIn('id="signal">待機中<', dom)
        self.assertIn('本日完了　1 件', dom)
        self.assertNotIn('id="signal">確認不可<', dom)

    def test_expired_claim_preserves_healthy_display_and_ambient_from_sqlite(self):
        from tests import test_status

        source = test_status.CollectorTest()
        self.addCleanup(source.doCleanups)
        source.setUp()
        source.cfg.update(agents={'default': '花山春乃', 'art': '森野秋人'}, boards=['personal'], show_titles=True)
        self.cfg = source.cfg
        source.gateway['served_profiles'] = ['default', 'art']
        art_home = source.root/'profiles'/'art'
        art_home.mkdir(parents=True)
        source.sql(art_home/'state.db', 'CREATE TABLE session_turn_leases(acquired_at, expires_at)')
        source.reader = status.Collector(source.root, source.cfg)

        # Healthy manual work alongside coherent manual claims expired >3h (same-board and cross-board).
        source.manual_board(task_id='private-expired-same', assignee='art', profile='art',
                            started_at=source.start - 11705, task_expires=source.start - 10805,
                            task_lock='manual:art', run_lock='manual:art', title='期限切れ手動作業')
        source.sql(source.board, f'''
            INSERT INTO tasks VALUES('private-healthy','default','running',2,{source.start+900},NULL,NULL,
                {source.start-3600},'設計レビュー','manual:default',NULL,0,NULL,NULL);
            INSERT INTO task_runs VALUES(2,'private-healthy','default','running',{source.start},NULL,
                'manual:default',{source.start+900},NULL);
            INSERT INTO tasks(id,status) VALUES('private-ready-root','ready');
            INSERT INTO tasks(id,status,completed_at) VALUES('private-done-root','done',{source.start+10});
        ''')
        personal = source.root/'kanban'/'boards'/'personal'/'kanban.db'
        source.manual_board(path=personal, task_id='private-expired-cross', assignee='art', profile='art',
                            started_at=source.start - 12900, task_expires=source.start - 12000,
                            task_lock='manual:art', run_lock='manual:art', title='別ボード期限切れ')
        source.sql(personal, f'''
            INSERT INTO tasks(id,status) VALUES('private-ready-personal','ready');
            INSERT INTO tasks(id,status,completed_at) VALUES('private-done-personal','done',{source.start+20});
        ''')

        def capture_stage(name, view):
            if destination := os.environ.get('WAFFLE_TEST_CAPTURES'):
                dest = Path(destination)
                dest.mkdir(parents=True, exist_ok=True)
                self.render(None, view=view, setup='Math.random=()=>0;', window='1920,1080',
                            reduced=True, capture=dest/f'oss18-{name}.png')

        healthy_view = source.sample(454)
        capture_stage('healthy-with-expired', healthy_view)
        dom = self.render(None, view=healthy_view, setup='Math.random=()=>0;', window='1920,1080')
        self.assertEqual(
            (healthy_view['state'], 'id="signal">作業中<' in dom, '>設計レビュー<' in dom, '1 件実行中' in dom),
            ('busy', True, True, True),
        )
        self.assertEqual(healthy_view['mode'], 'A')
        self.assertIn('data-mode="A"', dom)
        self.assertIn('id="signal">作業中<', dom)
        self.assertNotIn('id="signal">確認不可<', dom)
        self.assertIn('id="active">1<', dom)
        self.assertIn('1 件実行中', dom)
        self.assertIn('>設計レビュー<', dom)
        self.assertIn('>07:34<', dom)
        self.assertIn('本日完了　2 件　　 待ち　2 件', dom)
        self.assertNotRegex(json.dumps(healthy_view), 'private-|manual:|期限切れ手動作業|別ボード期限切れ')
        self.assertNotRegex(dom, 'private-|manual:|期限切れ手動作業|別ボード期限切れ')

        # Healthy manual task transitions through exact expiry (offset=900) immediately and continuously into Ambient.
        ambient_first = source.sample(900)
        capture_stage('only-expired-ambient-immediate', ambient_first)
        dom = self.render(None, view=ambient_first, setup='Math.random=()=>0;', window='1920,1080')
        self.assertEqual((ambient_first['state'], ambient_first['mode']), ('idle', 'C'))
        self.assertIn('data-mode="C"', dom)
        self.assertIn('id="signal">待機中<', dom)
        self.assertIn('id="active">0<', dom)
        self.assertIn('本日完了　2 件　　 待ち　2 件', dom)
        self.assertNotIn('id="signal">確認不可<', dom)

        for offset in range(902, 960, 2):
            step = source.sample(offset)
            self.assertEqual((step['state'], step['mode']), ('idle', 'C'))
        ambient_view = source.sample(960)
        capture_stage('only-expired-ambient', ambient_view)
        dom = self.render(None, view=ambient_view, setup='Math.random=()=>0;', window='1920,1080')
        self.assertEqual((ambient_view['state'], ambient_view['mode']), ('idle', 'C'))
        self.assertIn('data-mode="C"', dom)
        self.assertIn('id="signal">待機中<', dom)
        self.assertNotIn('id="signal">確認不可<', dom)

        # Renewing the healthy manual claim recovers immediately to busy.
        source.sql(source.board, f'''
            UPDATE tasks SET claim_expires={source.start+1860} WHERE id='private-healthy';
            UPDATE task_runs SET claim_expires={source.start+1860} WHERE id=2;
        ''')
        renewed_view = source.sample(962)
        capture_stage('renewed-recovery', renewed_view)
        dom = self.render(None, view=renewed_view, setup='Math.random=()=>0;', window='1920,1080')
        self.assertEqual((renewed_view['state'], renewed_view['mode']), ('busy', 'A'))
        self.assertIn('data-mode="A"', dom)
        self.assertIn('id="signal">作業中<', dom)
        self.assertIn('id="active">1<', dom)
        self.assertIn('>設計レビュー<', dom)
        self.assertIn('>16:02<', dom)
        self.assertNotRegex(dom, 'private-|manual:|期限切れ手動作業|別ボード期限切れ')

        # Created-after-start on an otherwise coherent expired claim surfaces unknown in Chrome.
        source.sql(personal, f"UPDATE tasks SET created_at={source.start - 3600} WHERE id='private-expired-cross'")
        bad_created_view = source.sample(964)
        capture_stage('bad-created-unknown', bad_created_view)
        dom = self.render(None, view=bad_created_view, setup='Math.random=()=>0;', window='1920,1080')
        self.assertEqual((bad_created_view['state'], bad_created_view['mode']), ('unknown', 'A'))
        self.assertIn('data-mode="A"', dom)
        self.assertIn('id="signal">確認不可<', dom)
        self.assertNotRegex(dom, 'private-|manual:|期限切れ手動作業|別ボード期限切れ')
        source.sql(personal, f"UPDATE tasks SET created_at={source.start - 16500} WHERE id='private-expired-cross'")

        # Mismatched lock on an expired claim still surfaces unknown in Chrome.
        source.sql(personal, "UPDATE task_runs SET claim_lock='manual:other' WHERE id=1")
        incoherent_view = source.sample(966)
        capture_stage('incoherent-unknown', incoherent_view)
        dom = self.render(None, view=incoherent_view, setup='Math.random=()=>0;', window='1920,1080')
        self.assertEqual((incoherent_view['state'], incoherent_view['mode']), ('unknown', 'A'))
        self.assertIn('data-mode="A"', dom)
        self.assertIn('id="signal">確認不可<', dom)

    def _corroborated_late_heartbeat_source(self):
        from tests import test_status

        source = test_status.CollectorTest()
        self.addCleanup(source.doCleanups)
        source.setUp()
        source.cfg.update(agents={'default': '花山春乃', 'art': '森野秋人'}, boards=['personal'], show_titles=True)
        self.cfg = source.cfg
        source.gateway['served_profiles'] = ['default', 'art']
        art_home = source.root/'profiles'/'art'
        art_home.mkdir(parents=True)
        source.sql(art_home/'state.db', 'CREATE TABLE session_turn_leases(acquired_at, expires_at)')
        source.reader = status.Collector(source.root, source.cfg)

        exp = source.start - 59100
        st = source.start - 60000
        beat = exp + 57753
        source.manual_board(task_id='private-expired-same', assignee='art', profile='art',
                            started_at=st, task_expires=exp, run_expires=exp, beat=beat,
                            task_lock='manual:art', run_lock='manual:art', title='期限切れ心拍手動')
        source.sql(source.board, f"INSERT INTO task_events VALUES('private-expired-same',1,'heartbeat',{beat})")
        personal = source.root/'kanban'/'boards'/'personal'/'kanban.db'
        source.manual_board(path=personal, task_id='private-expired-cross', assignee='art', profile='art',
                            started_at=st, task_expires=exp, run_expires=exp, beat=beat,
                            task_lock='manual:art', run_lock='manual:art', title='別ボード期限切れ心拍')
        source.sql(personal, f"INSERT INTO task_events VALUES('private-expired-cross',1,'heartbeat',{beat})")
        return source, personal

    def test_corroborated_late_manual_heartbeat_rendered_from_sqlite(self):
        source, _ = self._corroborated_late_heartbeat_source()
        # Expired-only corroborated claims render immediately as Ambient without 確認不可.
        expired_only = source.sample(454)
        self.assertEqual((expired_only['state'], expired_only['mode']), ('idle', 'C'))
        dom = self.render(None, view=expired_only, setup='Math.random=()=>0;', window='1920,1080')
        self.assertIn('data-mode="C"', dom)
        self.assertIn('id="signal">待機中<', dom)
        self.assertNotIn('id="signal">確認不可<', dom)
        self.assertNotRegex(dom, 'private-|manual:|期限切れ心拍手動|別ボード期限切れ心拍')

    def test_corroborated_late_manual_heartbeat_mixed_healthy_rendered_from_sqlite(self):
        source, _ = self._corroborated_late_heartbeat_source()
        # Mixed healthy work renders Mission Control with healthy work and excludes expired claims.
        source.sql(source.board, f'''
            INSERT INTO tasks VALUES('private-healthy','default','running',2,{source.start+900},NULL,NULL,
                {source.start-3600},'設計レビュー','manual:default',NULL,0,NULL,NULL);
            INSERT INTO task_runs VALUES(2,'private-healthy','default','running',{source.start},NULL,
                'manual:default',{source.start+900},NULL);
            INSERT INTO tasks(id,status) VALUES('private-ready-root','ready');
            INSERT INTO tasks(id,status,completed_at) VALUES('private-done-root','done',{source.start+10});
        ''')
        mixed = source.sample(456)
        self.assertEqual((mixed['state'], mixed['mode']), ('busy', 'A'))
        dom = self.render(None, view=mixed, setup='Math.random=()=>0;', window='1920,1080')
        self.assertIn('data-mode="A"', dom)
        self.assertIn('id="signal">作業中<', dom)
        self.assertNotIn('id="signal">確認不可<', dom)
        self.assertIn('>設計レビュー<', dom)
        self.assertNotRegex(dom, 'private-|manual:|期限切れ心拍手動|別ボード期限切れ心拍')

    def test_corroborated_late_manual_heartbeat_uncorroborated_rendered_from_sqlite(self):
        source, personal = self._corroborated_late_heartbeat_source()
        # Negative control: removing corroborating heartbeat event restores unknown / 確認不可.
        source.sql(personal, "DELETE FROM task_events WHERE kind='heartbeat'")
        uncorroborated = source.sample(458)
        self.assertEqual((uncorroborated['state'], uncorroborated['mode']), ('unknown', 'A'))
        dom = self.render(None, view=uncorroborated, setup='Math.random=()=>0;', window='1920,1080')
        self.assertIn('data-mode="A"', dom)
        self.assertIn('id="signal">確認不可<', dom)

    def test_periodic_ambient_boundaries_and_hourly_wrap(self):
        for tz, base_iso in [('Asia/Tokyo', '2026-05-12T17:00:00+09:00'),
                             ('Asia/Kathmandu', '2026-05-12T17:00:00+05:45')]:
            with self.subTest(timezone=tz):
                self.cfg['timezone'] = tz
                base = int(datetime.fromisoformat(base_iso).timestamp())
                # Verify busy work, roster cron-only, and other_cron-only across boundaries and hourly wrap.
                cases = [
                    ('busy', dict(state='busy', mode='A', gateway=1, rows=[['turn', 120], *[None]*4],
                                  cron=[0]*5, other_cron=0), 'ゲートウェイ稼働　1'),
                    ('cron', dict(state='busy', mode='A', gateway=0, rows=[['cron', 60], *[['idle', None]]*4],
                                  cron=[1, 0, 0, 0, 0], other_cron=0), '作業中'),
                    ('other_cron', dict(state='busy', mode='A', gateway=0, rows=[['idle', None]]*5,
                                        cron=[0]*5, other_cron=2), '作業中'),
                ]
                for label, overrides, expected_signal in cases:
                    with self.subTest(work=label):
                        view = dashboard.demo(self.cfg, 'busy')
                        view.pop('work', None)
                        view.update(overrides, at=base, until=base+5, events=[], history=[], notice=None)
                        check = f'''
                          const base = {base};
                          const points = [
                            ['b0929', 9*60+29], ['b0930', 9*60+30], ['b1000', 10*60],
                            ['b1029', 10*60+29], ['b1030', 10*60+30],
                            ['h5929', 59*60+29], ['h5930', 59*60+30], ['h0000', 60*60],
                            ['h0029', 60*60+29], ['h0030', 60*60+30],
                            ['m5929', 6*3600+59*60+29], ['m5930', 6*3600+59*60+30],
                            ['m0029', 7*3600+29], ['m0030', 7*3600+30],
                          ];
                          const out = {{}};
                          for (const [key, offset] of points) {{
                            const t = base + offset;
                            snapshot.at = t; snapshot.until = t + 5;
                            receiveWeather([t - 60, 18.5, 64, 101, 21, 11, 20, false], t);
                            render(t);
                            out[key] = [document.body.dataset.mode, $('signal').textContent,
                                        Boolean($('landscape').dataset.sky), $('now').textContent];
                          }}
                          document.body.dataset.out = JSON.stringify(out);
                        '''
                        dom = self.render(None, f'''
                          pending.addEventListener('load', () => {{
                            {check}
                          }});
                        ''', view=view, setup='Math.random=()=>0;')
                        raw = dom.partition('data-out="')[2].partition('"')[0].replace('&quot;', '"')
                        out = json.loads(raw)
                        for key, exp_mode, exp_sky in [
                            ('b0929', 'A', False), ('b0930', 'C', True), ('b1000', 'C', True),
                            ('b1029', 'C', True), ('b1030', 'A', False),
                            ('h5929', 'A', False), ('h5930', 'C', True), ('h0000', 'C', True),
                            ('h0029', 'C', True), ('h0030', 'A', False),
                            ('m5929', 'A', False), ('m5930', 'C', True),
                            ('m0029', 'C', True), ('m0030', 'A', False),
                        ]:
                            with self.subTest(point=key):
                                mode_val, sig_val, has_sky, _ = out[key]
                                self.assertEqual(mode_val, exp_mode, (key, out[key]))
                                self.assertEqual(has_sky, exp_sky, (key, out[key]))
                                self.assertEqual(sig_val, expected_signal, (key, out[key]))
                                self.assertNotEqual(sig_val, '待機中')

    def test_periodic_ambient_refresh_reload_transitions_and_safeguards(self):
        base = int(datetime.fromisoformat('2026-05-12T17:00:00+09:00').timestamp())
        self.cfg['show_titles'] = True

        # 1. Reload without drift: fresh page loads at each timestamp choose the exact displayed-clock mode.
        for label, offset, exp_mode in [('r0929', 9*60+29, 'A'), ('r0930', 9*60+30, 'C'),
                                        ('r1005', 10*60+5, 'C'), ('r1029', 10*60+29, 'C'),
                                        ('r1030', 10*60+30, 'A')]:
            with self.subTest(reload=label):
                t = base + offset
                view = dashboard.demo(self.cfg, 'busy')
                view.update(at=t, until=t+5, events=[], history=[], notice=None)
                dom = self.render(None, view=view, setup='Math.random=()=>0;')
                self.assertIn(f'data-mode="{exp_mode}"', dom)
                self.assertIn('id="signal">ゲートウェイ稼働　1<', dom)

        # 2. Refresh during Ambient updates latest work revealed at exit, plus starts/ends inside & outside,
        #    plus stale/unknown/privacy safeguards inside Ambient window.
        t_enter = base + 9*60 + 30
        initial = dashboard.demo(self.cfg, 'busy')
        initial.pop('work', None)
        initial.update(at=t_enter, until=t_enter+5, gateway=1,
                       rows=[['turn', 60], *[None]*4], cron=[0]*5,
                       titles=[status.encode_title('Initial task'), *[None]*4],
                       events=[], history=[], notice=None)
        check = f'''
          pending.addEventListener('load', () => {{
            const base = {base};
            const out = {{}};
            const snap = (t, extra) => ({{...snapshot, at: t, until: t + 5, ...extra}});
            const rec = (k, t) => {{
              render(t);
              out[k] = [document.body.dataset.mode, $('signal').textContent,
                        Boolean($('landscape').dataset.sky), $('active').textContent,
                        rows[0].children[4].textContent, rows[1].children[4].textContent];
            }};
            // Enter Ambient at 09:30 with initial work.
            rec('enter', base + 9*60 + 30);
            // Refresh during Ambient at 10:00 with updated work; remain Ambient through 10:29, exit at 10:30 with latest work.
            snapshot = snap(base + 10*60, {{
              rows: [null, ['turn', 12], null, null, null],
              titles: [null, '{status.encode_title("Updated work")}', null, null, null],
            }});
            rec('mid_refresh', base + 10*60);
            snapshot = snap(base + 10*60 + 29, {{}});
            rec('before_exit', base + 10*60 + 29);
            snapshot = snap(base + 10*60 + 30, {{}});
            rec('after_exit', base + 10*60 + 30);

            // Privacy: show_titles=false stays masked on exit.
            cfg.show_titles = false;
            snapshot = snap(base + 10*60 + 31, {{}});
            rec('masked_exit', base + 10*60 + 31);
            cfg.show_titles = true;

            // Work ends OUTSIDE Ambient (10:35) -> immediately Ambient and continuous.
            const idleSnap = t => ({{...snapshot, at: t, until: t + 5, state: 'idle', mode: 'C', gateway: 0,
              rows: [['idle', null], ['idle', null], ['idle', null], ['idle', null], ['idle', null]],
              titles: [null, null, null, null, null], cron: [0,0,0,0,0], other_cron: 0}});
            snapshot = idleSnap(base + 10*60 + 35);
            rec('end_outside', base + 10*60 + 35);

            // Work starts OUTSIDE Ambient (10:40) -> immediately Mission.
            const busySnap = t => ({{...snapshot, at: t, until: t + 5, state: 'busy', mode: 'A', gateway: 1,
              rows: [['turn', 5], null, null, null, null],
              titles: ['{status.encode_title("Fresh work")}', null, null, null, null], cron: [0,0,0,0,0], other_cron: 0}});
            snapshot = busySnap(base + 10*60 + 40);
            rec('start_outside', base + 10*60 + 40);

            // Work starts INSIDE Ambient (19:45 idle -> busy) -> stays Ambient until 20:30, then Mission.
            snapshot = idleSnap(base + 19*60 + 40);
            rec('idle_in_window', base + 19*60 + 40);
            snapshot = busySnap(base + 19*60 + 45);
            rec('start_inside', base + 19*60 + 45);
            snapshot = busySnap(base + 20*60 + 30);
            rec('start_inside_exit', base + 20*60 + 30);

            // Work ends INSIDE Ambient (29:45 busy -> idle) -> stays Ambient and stays Ambient past 30:30.
            snapshot = busySnap(base + 29*60 + 30);
            rec('busy_in_window', base + 29*60 + 30);
            snapshot = idleSnap(base + 29*60 + 45);
            rec('end_inside', base + 29*60 + 45);
            snapshot = idleSnap(base + 30*60 + 30);
            rec('end_inside_past', base + 30*60 + 30);

            // Safeguards inside Ambient window (39:45): unknown and expired snapshot force Mission + 確認不可.
            snapshot = {{...busySnap(base + 39*60 + 45), state: 'unknown'}};
            rec('unknown_in_window', base + 39*60 + 45);
            snapshot = busySnap(base + 39*60 + 45);
            rec('expired_in_window', base + 39*60 + 50);

            document.body.dataset.out = JSON.stringify(out);
          }});
        '''.replace('None', 'null')
        dom = self.render(None, check, view=initial, setup='Math.random=()=>0;')
        raw = dom.partition('data-out="')[2].partition('"')[0].replace('&quot;', '"')
        out = json.loads(raw)
        self.assertEqual(out['enter'][:3], ['C', 'ゲートウェイ稼働　1', True])
        self.assertEqual(out['mid_refresh'][:3], ['C', 'ゲートウェイ稼働　1', True])
        self.assertEqual(out['before_exit'][:3], ['C', 'ゲートウェイ稼働　1', True])
        self.assertEqual(out['after_exit'], ['A', 'ゲートウェイ稼働　1', False, '1', '', 'Updated work'])
        self.assertEqual(out['masked_exit'], ['A', 'ゲートウェイ稼働　1', False, '1', '', ''])
        self.assertEqual(out['end_outside'][:3], ['C', '待機中', True])
        self.assertEqual(out['start_outside'][:5], ['A', 'ゲートウェイ稼働　1', False, '1', 'Fresh work'])
        self.assertEqual(out['idle_in_window'][:3], ['C', '待機中', True])
        self.assertEqual(out['start_inside'][:3], ['C', 'ゲートウェイ稼働　1', True])
        self.assertEqual(out['start_inside_exit'][:5], ['A', 'ゲートウェイ稼働　1', False, '1', 'Fresh work'])
        self.assertEqual(out['busy_in_window'][:3], ['C', 'ゲートウェイ稼働　1', True])
        self.assertEqual(out['end_inside'][:3], ['C', '待機中', True])
        self.assertEqual(out['end_inside_past'][:3], ['C', '待機中', True])
        self.assertEqual(out['unknown_in_window'][:3], ['A', '確認不可', False])
        self.assertEqual(out['expired_in_window'][:3], ['A', '確認不可', False])

    def test_periodic_ambient_from_collector_multi_row_with_gateway(self):
        from tests import test_status

        source = test_status.CollectorTest()
        self.addCleanup(source.doCleanups)
        source.setUp()
        self.cfg.update(
            timezone='Asia/Tokyo',
            agents={'default': '花山春乃', 'art': '森野秋人', 'oak': '海原秋音'},
            other_profiles=['extra'],
            show_titles=True,
            cron_names={'default': {'private-id': 'Report'}, 'extra': {'private-id': 'Nightly'}},
        )
        source.cfg = self.cfg
        source.gateway['served_profiles'] = ['default', 'art', 'oak', 'extra']
        for profile in ('art', 'oak', 'extra'):
            home = source.root/'profiles'/profile
            home.mkdir(parents=True)
            source.sql(home/'state.db', '''
                CREATE TABLE session_turn_leases(conversation_id, acquired_at, expires_at);
                CREATE TABLE sessions(id,profile_name,source,chat_type,chat_id,thread_id,session_key,title,
                    hidden,archived,ended_at,auto_archived,expiry_finalized,parent_session_id);
            ''')
        source.sql(source.state, '''
            UPDATE sessions SET source='slack',chat_type='channel',chat_id='C1',thread_id=NULL,
                session_key='agent:main:slack:channel:C1',title='Initial turn' WHERE id='item';
        ''')
        art_state = source.root/'profiles'/'art'/'state.db'
        source.sql(art_state, '''
            INSERT INTO sessions VALUES('art-item','art','slack','channel','C2',NULL,
                'agent:main:slack:channel:C2','Latest art work',0,0,NULL,0,0,NULL);
        ''')
        source.sql(source.board, 'ALTER TABLE tasks ADD COLUMN title TEXT')
        source.reader = status.Collector(source.root, self.cfg)
        scoped_counts = {'default': (1, []), 'art': (0, []), 'oak': (0, []), 'extra': (0, [])}

        def active_work_mock(root, identity, profile, deadline):
            if profile is None:
                return sum(c for c, _ in scoped_counts.values()), []
            return scoped_counts[profile]

        source.work.side_effect = active_work_mock

        def set_turn(db_path, conv_id, offset):
            now = source.start + offset
            source.sql(db_path, f'''
                DELETE FROM session_turn_leases;
                INSERT INTO session_turn_leases VALUES('{conv_id}',{now - 20},{now + 200});
            ''')

        # Chronological Collector samples (source.start == 2027-01-15T17:00:00+09:00).
        set_turn(source.state, 'item', 9*60 + 29)
        b0929 = source.sample(9*60 + 29)
        set_turn(source.state, 'item', 9*60 + 30)
        b0930 = source.sample(9*60 + 30)
        set_turn(source.state, 'item', 10*60)
        b1000 = source.sample(10*60)
        for view in (b0929, b0930, b1000):
            self.assertEqual((view['state'], view['mode'], view['gateway']), ('busy', 'A', 1))
            self.assertEqual(view['rows'], [['turn', 20], None, None])

        # Refresh during Ambient: default finishes, art starts task + gateway turn, revealed at 10:30 exit.
        source.sql(source.state, 'DELETE FROM session_turn_leases')
        scoped_counts.update(default=(0, []), art=(1, []))
        set_turn(art_state, 'art-item', 10*60 + 5)
        source.sql(source.board, f'''
            INSERT INTO tasks VALUES('t-art','art','running',1,{source.start + 10*60 + 600},NULL,NULL,'Art task');
            INSERT INTO task_runs VALUES(1,'t-art','art','running',{source.start + 10*60 - 10},NULL);
        ''')
        mid_refresh = source.sample(10*60 + 5)
        b1029 = source.sample(10*60 + 29)
        b1030 = source.sample(10*60 + 30)
        self.assertEqual((mid_refresh['state'], mid_refresh['gateway'], mid_refresh['rows']),
                         ('busy', 1, [None, ['task', 15], None]))
        self.assertEqual((b1030['state'], b1030['gateway'], b1030['rows']),
                         ('busy', 1, [None, ['task', 40], None]))

        # Ordinary Gateway-only (no DB turn/task/cron) and other_profiles Gateway (all roster rows null).
        source.sql(art_state, 'DELETE FROM session_turn_leases')
        source.sql(source.board, 'DELETE FROM tasks; DELETE FROM task_runs;')
        scoped_counts.update(default=(1, []), art=(0, []), oak=(0, []), extra=(0, []))
        gw_only_0929 = source.sample(19*60 + 29)
        gw_only_0930 = source.sample(19*60 + 30)
        self.assertEqual((gw_only_0930['state'], gw_only_0930['gateway'], gw_only_0930['rows']),
                         ('busy', 1, [['gateway', None], None, None]))

        scoped_counts.update(default=(0, []), extra=(1, []))
        other_gw_0929 = source.sample(29*60 + 29)
        other_gw_0930 = source.sample(29*60 + 30)
        self.assertEqual((other_gw_0930['state'], other_gw_0930['gateway'], other_gw_0930['rows']),
                         ('busy', 1, [None, None, None]))

        # Non-gateway work (gateway == 0): roster cron, other_profiles cron, and Kanban task.
        scoped_counts.update(default=(0, []), art=(0, []), oak=(0, []), extra=(0, []))
        default_cron = source.cron()
        roster_cron_0929 = source.sample(39*60 + 29)
        roster_cron_0930 = source.sample(39*60 + 30)
        self.assertEqual((roster_cron_0930['state'], roster_cron_0930['gateway'], roster_cron_0930['cron']),
                         ('busy', 0, [1, 0, 0]))
        self.assertEqual(roster_cron_0930['rows'][1:], [['idle', None], ['idle', None]])

        source.sql(default_cron, "UPDATE executions SET status='completed'")
        extra_cron = source.cron(source.root/'profiles'/'extra')
        other_cron_0930 = source.sample(49*60 + 30)
        self.assertEqual((other_cron_0930['state'], other_cron_0930['gateway'], other_cron_0930['other_cron']),
                         ('busy', 0, 1))
        self.assertEqual(other_cron_0930['rows'], [['idle', None], ['idle', None], ['idle', None]])

        source.sql(extra_cron, "UPDATE executions SET status='completed'")
        source.sql(source.board, f'''
            INSERT INTO tasks VALUES('t-oak','oak','running',2,{source.start + 49*60 + 600},NULL,NULL,'Oak task');
            INSERT INTO task_runs VALUES(2,'t-oak','oak','running',{source.start + 49*60 + 10},NULL);
        ''')
        task_only_0930 = source.sample(49*60 + 40)
        self.assertEqual((task_only_0930['state'], task_only_0930['gateway']), ('busy', 0))
        self.assertEqual(task_only_0930['rows'], [['idle', None], ['idle', None], ['task', 30]])

        # Hourly wrap (17:59:29 -> 18:00:30) with positive gateway and null unassigned rows.
        source.sql(source.board, 'DELETE FROM tasks; DELETE FROM task_runs;')
        scoped_counts.update(default=(1, []))
        hourly = {}
        for key, offset in [('h5929', 59*60 + 29), ('h5930', 59*60 + 30), ('h0000', 60*60),
                            ('h0029', 60*60 + 29), ('h0030', 60*60 + 30)]:
            set_turn(source.state, 'item', offset)
            view = source.sample(offset)
            self.assertEqual((view['state'], view['gateway'], view['rows']), ('busy', 1, [['turn', 20], None, None]))
            hourly[key] = view

        # Real Collector negative controls inside Ambient window.
        source.work.side_effect = OSError
        unknown_gw_0930 = source.sample(69*60 + 30)
        self.assertEqual((unknown_gw_0930['state'], unknown_gw_0930['gateway']), ('unknown', None))

        source.work.side_effect = active_work_mock
        source.board.write_bytes(b'corrupt')
        unknown_board_0930 = source.sample(79*60 + 30)
        self.assertEqual((unknown_board_0930['state'], unknown_board_0930['gateway'], unknown_board_0930['today']),
                         ('unknown', 1, None))

        # Fresh page reload at 17:09:30 with real Collector output containing null unassigned rows.
        reload_dom = self.render(None, view=b0930, setup='Math.random=()=>0;')
        self.assertIn('data-mode="C"', reload_dom)
        self.assertIn('id="signal">ゲートウェイ稼働　1<', reload_dom)

        # Render full sequence + negative safeguards in Chrome.
        stages = dict(
            b0929=b0929, b0930=b0930, b1000=b1000, mid_refresh=mid_refresh, b1029=b1029, b1030=b1030,
            gw_only_0929=gw_only_0929, gw_only_0930=gw_only_0930,
            other_gw_0929=other_gw_0929, other_gw_0930=other_gw_0930,
            roster_cron_0929=roster_cron_0929, roster_cron_0930=roster_cron_0930,
            other_cron_0930=other_cron_0930, task_only_0930=task_only_0930,
            unknown_gw_0930=unknown_gw_0930, unknown_board_0930=unknown_board_0930,
            **hourly,
        )
        check = f'''
          const stages = {json.dumps(stages)};
          pending.addEventListener('load', () => {{
            const out = {{}};
            const rec = (k, view, now = view.at) => {{
              snapshot = view;
              receiveWeather([now - 60, 18.5, 64, 101, 21, 11, 20, false], now);
              render(now);
              out[k] = [document.body.dataset.mode, $('signal').textContent,
                        Boolean($('landscape').dataset.sky), $('active').textContent,
                        rows[0].classList.contains('quiet'), rows[1].innerText.replaceAll(/\\s+/g, ' ')];
            }};
            for (const [k, view] of Object.entries(stages)) rec(k, view);
            // Explicit negative safeguards inside Ambient window: expired, null gateway/today/waiting, null row with gateway 0.
            rec('expired_in_window', stages.b0930, stages.b0930.until);
            rec('null_gateway', {{...stages.b0930, gateway: null}});
            rec('null_today', {{...stages.b0930, today: null}});
            rec('null_waiting', {{...stages.b0930, waiting: null}});
            rec('zero_gateway_null_row', {{...stages.task_only_0930, rows: [null, ['idle', null], ['task', 30]]}});
            document.body.dataset.out = JSON.stringify(out);
          }});
        '''
        dom = self.render(None, check, view=b0929, setup='Math.random=()=>0;')
        out = json.loads(dom.partition('data-out="')[2].partition('"')[0].replace('&quot;', '"'))
        for key, exp_mode, exp_sig, exp_sky in [
            ('b0929', 'A', 'ゲートウェイ稼働　1', False),
            ('b0930', 'C', 'ゲートウェイ稼働　1', True),
            ('b1000', 'C', 'ゲートウェイ稼働　1', True),
            ('mid_refresh', 'C', 'ゲートウェイ稼働　1', True),
            ('b1029', 'C', 'ゲートウェイ稼働　1', True),
            ('b1030', 'A', 'ゲートウェイ稼働　1', False),
            ('gw_only_0929', 'A', 'ゲートウェイ稼働　1', False),
            ('gw_only_0930', 'C', 'ゲートウェイ稼働　1', True),
            ('other_gw_0929', 'A', 'ゲートウェイ稼働　1', False),
            ('other_gw_0930', 'C', 'ゲートウェイ稼働　1', True),
            ('roster_cron_0929', 'A', '作業中', False),
            ('roster_cron_0930', 'C', '作業中', True),
            ('other_cron_0930', 'C', '作業中', True),
            ('task_only_0930', 'C', '作業中', True),
            ('h5929', 'A', 'ゲートウェイ稼働　1', False),
            ('h5930', 'C', 'ゲートウェイ稼働　1', True),
            ('h0000', 'C', 'ゲートウェイ稼働　1', True),
            ('h0029', 'C', 'ゲートウェイ稼働　1', True),
            ('h0030', 'A', 'ゲートウェイ稼働　1', False),
            ('unknown_gw_0930', 'A', '確認不可', False),
            ('unknown_board_0930', 'A', '確認不可', False),
            ('expired_in_window', 'A', '確認不可', False),
            ('null_gateway', 'A', '作業中', False),
            ('null_today', 'A', 'ゲートウェイ稼働　1', False),
            ('null_waiting', 'A', 'ゲートウェイ稼働　1', False),
            ('zero_gateway_null_row', 'A', '作業中', False),
        ]:
            with self.subTest(stage=key):
                self.assertEqual(out[key][:3], [exp_mode, exp_sig, exp_sky], (key, out[key]))
        # Latest work refreshed during Ambient is displayed immediately on 10:30 exit.
        self.assertEqual(out['b1030'][3], '1')
        self.assertTrue(out['b1030'][4])
        self.assertIn('Art task', out['b1030'][5])
        self.assertIn('×2', out['b1030'][5])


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
