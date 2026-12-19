# waffle-display

[English](README.md)

[Hermes Agent](https://github.com/NousResearch/hermes-agent) の稼働状況を専用モニターに表示します。作業中のエージェント、直近の着手と完了、本日の完了数、待ち件数、過去10分の CPU・メモリ・物理回線の送受信量が分かります。待機状態を60秒間確認すると風景と時計に切り替わり、作業を検出すると次のサンプルで作業画面に戻ります。

![架空のエージェントの作業画面](docs/images/busy.png)
![夕方の時計と合成データによる東京の天気](docs/images/idle.png)

## オフラインで試す

SQLite と IANA タイムゾーンデータを使える Python 3.11 以上、最近の Chrome または Chromium が必要です。デモに pip パッケージ、サーバー、アカウント、Hermes、API キーは不要です。

```sh
git clone https://github.com/u1-liquid/waffle-display.git
cd waffle-display
python3 -B src/dashboard.py busy busy.html
python3 -B src/dashboard.py idle idle.html --config examples/config.example.json
```

生成した2ファイルをブラウザーで直接開きます。再実行時は別の出力名を指定してください。設定例は東京駅付近を基準に、時刻を日本時間の17:42に固定し、架空のエージェントを表示します。数値や天気は合成データで、実際の稼働状況や天気にはアクセスしません。`src/display.html` はテンプレートです。表示名には Noto Sans CJK JP（Debian では `fonts-noto-cjk`）などの日本語フォントが必要です。

## 設定

座標やプロファイル名を入力する前に、リポジトリ外の自分のホームに専用ディレクトリを新規作成します。失敗したら中止してください。エディターのバックアップやプレビューもここに保存します。

```sh
mkdir -m 0700 "$HOME/waffle-settings"
install -m 0600 examples/config.example.json "$HOME/waffle-settings/config.json"
stat -c '%U %a %n' "$HOME/waffle-settings" "$HOME/waffle-settings/config.json"
```

所有者が自分で、権限が順に `700`、`600` であることを確認します。コピーを編集して `--config` で渡すと表示名を確認できます。設定例の `show_titles` までは必須です。未知のキーや重複キーは拒否します。末尾の5項目は省略できます。

- `locale` は `en`（既定）または `ja` です。日本語では日付・作業状況・天気が日本語になり、取得できない行も「待機中」と表示します。待機確定を示すのは風景への切り替えです。`brand` は既定で `Waffle Display` です。文字・数字・空白・`.`・`&`・`_`・`-` を使い、空白だけを避けて1〜24文字で指定します。
- `avatars` は既定で `{}` です。表示対象のプロファイル名とローカル画像名を `{"editor":"leaf.png"}` のように対応付けます。半角英数字で始まる半角英数字・下線・ハイフンの1〜63文字に `.png` を付けます。信頼できる通常ファイルだけを `/opt/waffle/avatars` に置き、所有者とグループは `root:waffle-kiosk`、ディレクトリは `0750`、画像は `0640` にします。リンクは使いません。画像を読めない場合は頭文字が残ります。プレビューでもローカル画像を読み込むので共有しないでください。`file:` の許可だけでは参照ディレクトリを制限できません。
- `display` は未使用のローカルX画面番号（`:0`〜`:999`、余分な先頭ゼロなし、既定 `:90`）です。`outputs` は接続中の全出力名と対応する周波数（1〜1000Hz、小数可）の組で、既定は `{"DP-1":60}` です。空にはできません。出力名は半角英数字で始め、半角英数字・`-`・`_`・`.` で63文字以内にします。

IANA 名は Python の `zoneinfo` と表示ブラウザーの `Intl` が両方とも対応するものを選びます。両者の時間帯データは異なることがあります。実際のブラウザーでプレビューを開き、「Unsupported time zone」と出たらブラウザーを更新するか、その地域に適した共通の時間帯を指定してください。デモは再生成し、導入済みなら設定を再配置して収集と表示を再起動します。UTC や端末の時間帯に自動で切り替えることはありません。

- `host` と `location` は接続先ではなく表示名です。個人情報を避け、英数字・日本語の文字・空白・ハイフン・下線などで1〜18文字にします。`latitude`（緯度 −90〜90）、`longitude`（経度 −180〜180）、`timezone`（IANA 名、例 `Asia/Tokyo`）は同じ地域に合わせます。時計・日付・日次集計・天気は同じ時間帯を使います。朝・昼・夕・夜の切替は現地の5時・8時・16時・19時で、日の出や日没とは連動しません。動きを減らす設定でなければ雨や雪が動きます。
- `agents` はゲートウェイの正確なプロファイル名と表示名の対応を、表示順に1〜5件指定します。行には出さず稼働判定に含めるものは `other_profiles` に列挙し、両方の合計をゲートウェイの対象と一致させます。`boards` は `~/.hermes/kanban/boards` 配下のボード名です。`~/.hermes/kanban.db` は常に読みます。追加がなければ `[]` です。
- `interfaces` には `ip -brief link` や `/sys/class/net` で確認した物理回線名を指定します（例 `["eth0"]`）。二重集計を避けるため仮想回線・ブリッジ・ループバックは含めません。速度は十進のバイト毎秒です。回線の欠落、カウンターのリセット、取得間隔の乱れはゼロではなく横線で示します。
- `show_titles` は既定で `false` です。共有画面では無効のままにしてください。**有効にすると、タイトルに含まれる個人情報や秘密情報も伏せずに表示します。** 実行中のターンと所有者が一致するセッションを一意に特定できた場合だけ、タイトルを最大48文字表示します。メッセージ本文で代用することはありません。Base64 は暗号化ではありません。信頼できる設定とアカウントだけを使い、非公開の表示名を含む生成ファイルは共有しないでください。

## Linux 専用端末に導入する

デスクトップへの重ね表示ではなく、専用の画面を使う例です。x86-64 Linux、Landlock ABI 3 以上、pidfd、systemd、logind、PAM、ホストの `/proc/1/net/dev` の読み取り権限、一般ユーザーで起動できる Xorg、xauth、xrandr、xset、Liberation・DejaVu フォント、一般ユーザーのサンドボックスが動く Chrome が必要です。Debian 系なら `python3`、`tzdata`、`ca-certificates`、`libpam-systemd`、`xserver-xorg`、`xauth`、`x11-xserver-utils`、`fonts-liberation`、`fonts-dejavu-core` と Chrome を事前に用意します。ブラウザーのサンドボックスは無効にしないでください。

収集には Hermes ユーザーの `~/.hermes/gateway_state.json`、所有者専用の `gateway.sock`（プロトコル1の `active-work`）、`default` なら直下、他は `profiles/<名前>` 下の `state.db`、タスク・実行・イベントを記録する Kanban DB が必要です。接続先プロセスを照合し、SQLite は読み取り専用で開き、書き込みを専用の実行時ディレクトリに限定します。Hermes の内部仕様は変わることがあります。欠損、未登録ボード、更新の途切れたリース、ソケット障害では待機を確定しません。スナップショットは最長5秒で失効します。メッセージやタスク本文は表示しません。画面はローカルファイルを使い、公開ポートは不要です。

### インストール

新規導入の例です。既存ファイルをバックアップし、tty1 と getty の元の状態を記録します。下記のアカウントや配置先が既に使われていたら中止してください。復旧できるよう別の SSH 接続かコンソールを確保し、使用中の端末やディスプレイマネージャーの画面は奪わないでください。

1. `getent passwd hermes` で既存の非rootのHermesユーザーを確認します。以降の `hermes` はそのログイン名に置き換えます。収集インスタンス名で `User` を選び、systemdがアカウント情報から `HOME` を設定します。起動する収集インスタンスは1つだけです。`/usr/bin/google-chrome-stable` と `/usr/lib/xorg/Xorg`、seat0のtty1がアクティブなこと、適切なXセッションで `xrandr --query` の結果を確認します。ソースではなく非公開設定の `display` と `outputs` を編集し、全出力を1920×1080、原点0,0でミラー表示します。
2. `systemctl show getty@tty1.service -p LoadState -p UnitFileState -p ActiveState -p SubState` の結果を記録します。読み込み済み・マスクなし・競合なしで、`inactive/dead` または利用者がログインしていない `active/running` の場合のみ進めます。既存のマスク（`masked-runtime` を含む）は変更せず、状態不明や競合の場合も中止します。
3. リポジトリ直下で、以下の `hermes` を収集ユーザーに置き換えて実行します。新規グループ `waffle-config` は設定を読む3ユーザー専用です。天気ユーザーに `waffle-read` は付与しないでください。確認に失敗したら中止します。

```sh
sudo groupadd --system waffle-read
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin waffle-weather
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin waffle-kiosk
sudo groupadd --system waffle-config
sudo usermod -aG waffle-config hermes
sudo usermod -aG waffle-config waffle-kiosk
sudo usermod -aG waffle-config waffle-weather
sudo install -d -m 0755 /opt/waffle
sudo install -d -o root -g waffle-config -m 0750 /etc/waffle
sudo getfacl -p /etc/waffle
```

`acl` パッケージの `getfacl` を使用します。ディレクトリに名前付き ACL やデフォルト ACL があれば、設定をコピーする前に中止します。なければ次に進みます。

```sh
sudo install -m 0644 src/dashboard.py src/display.html src/display.css src/landscape.html src/status.py src/weather.py src/kiosk.py /opt/waffle/
sudo install -o root -g waffle-config -m 0640 "$HOME/waffle-settings/config.json" /etc/waffle/config.json
sudo stat -c '%U:%G %a %n' /etc/waffle /etc/waffle/config.json
sudo getfacl -p /etc/waffle/config.json
getent group waffle-config
sudo -u hermes -g waffle-read test -r /etc/waffle/config.json
sudo -u waffle-kiosk test -r /etc/waffle/config.json
sudo -u waffle-weather test -r /etc/waffle/config.json
```

所有者とグループが `root:waffle-config`、権限が順に `750`、`640`、メンバーは上記3ユーザーだけで、ACL で他に権限が付与されていないことを確認します。編集後も再確認してください。ユニットを配置し、今回マスクを追加できたか記録します。

```sh
sudo install -m 0644 deploy/waffle-display.pam /etc/pam.d/waffle-display
sudo install -m 0644 deploy/waffle-collector@.service deploy/waffle-display.service deploy/waffle-weather.service deploy/waffle-weather.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl mask --now getty@tty1.service
sudo chvt 1
sudo systemctl enable --now waffle-collector@hermes.service waffle-display.service
```

初回の収集後、表示用グループで稼働データが読め、天気ユーザーはアクセスできないことを確認します。次の3コマンドがすべて成功するまで天気を有効にしないでください。

```sh
sudo -u waffle-kiosk -g waffle-read test -r /run/waffle-feed/status.json
sudo -u waffle-weather test ! -x /run/waffle-feed
sudo -u waffle-weather test ! -r /run/waffle-feed/status.json
```

天気を使う場合だけ `sudo systemctl enable --now waffle-weather.timer` を実行します。起動から1秒後（過ぎていればタイマー開始時）と日本時間の毎時0分・15分・30分・45分に、権限を限定した別ユーザーが緯度・経度と時間帯を HTTPS で Open-Meteo に送ります。取得先には指定地域と送信元の公開 IP が伝わります。設定に認証情報を入れないでください。取得後20分で前回値と明記し、1時間後または現地の日付変更で消します。通信障害、時間帯の別名や夏時間のずれで天気が出なくても時計は動きます。

`systemctl status waffle-collector@hermes waffle-display` と `systemctl list-timers waffle-weather.timer`、作業・待機・復帰の表示を確認します。取得できない場合はプロファイルとボード、DB 権限、ゲートウェイの更新、Landlock、回線名を確認します。画面が出ない場合は VT、logind、Xorg のパスと出力モードを確認します。設定変更後は収集と表示の両サービスを再起動し、天気が必要な場合のみ `sudo systemctl start waffle-weather.service` を実行します。

### 旧収集サービスからの移行

別のログイン経路を確保し、本体・設定・画像・PAM・ユニット・ドロップインを所有者と権限ごとバックアップします。有効化と稼働の状態を個別に記録します。端末固有の定数は上記の設定に移します。タイマー、天気、表示を停止してから `waffle-collector.service` を無効化・停止し、旧ユニットと不要になった上書き設定を検索パス外へ退避します。用途不明の上書きがあれば中止します。アカウントやgettyは変更しません。

上記の本体7ファイル・設定・PAM・ユニットを入れ替え、`systemctl daemon-reload` 後に `systemctl cat` で新しい収集インスタンス・表示・天気・タイマーを確認します。表示には `Type=simple` と `PAMName=waffle-display` が必要です。元の有効化状態に合わせて新しい収集と表示を起動し、稼働データの権限を再確認してから、使用していた場合のみ天気を戻します。失敗時は新サービスを停止し、新インスタンスを無効化してテンプレートを撤去し、バックアップを復元して再読み込み後に旧状態へ戻します。

### 元に戻す

別のセッションから表示を停止してから、元の端末設定に戻します。天気を導入していない場合は該当する操作を省きます。

```sh
sudo systemctl disable --now waffle-weather.timer waffle-display.service waffle-collector@hermes.service
sudo systemctl stop waffle-weather.service
sudo rm /etc/systemd/system/waffle-collector@.service /etc/systemd/system/waffle-display.service /etc/systemd/system/waffle-weather.service /etc/systemd/system/waffle-weather.timer
sudo rm /etc/pam.d/waffle-display
sudo systemctl daemon-reload
```

getty は現在の稼働状況だけで判断せず、導入前の記録に従います。

| 導入前 | 今回追加したマスクだけ解除 | 稼働状態の復元 |
|---|---|---|
| マスクなし・停止中 | 追加した場合は `sudo systemctl unmask getty@tty1.service` | 停止のままにする |
| マスクなし・稼働中 | 追加した場合は `sudo systemctl unmask getty@tty1.service` | マスクがなく、停止中なら `sudo systemctl start getty@tty1.service` |
| 既存マスクあり（永続・一時） | 変更なし。導入対象外 | 変更なし |

再度 `systemctl show` で導入前の記録と照合し、バックアップを復元します。今回追加した `/opt/waffle` 内の7ファイルと画像、`/etc/waffle/config.json` と空になった親ディレクトリ、`waffle-kiosk` と `waffle-weather` ユーザー、使われていない同名グループ、`waffle-read` と `waffle-config` のみ削除します。天気のキャッシュは再起動まで残ることがあります。既存の Hermes ユーザーとデータは削除しません。

## ローカルテスト

```sh
python3 -B -m unittest -v tests.test_demo tests.test_status tests.test_feeds
CHROME=google-chrome python3 -B -m unittest discover -v
systemd-analyze verify --generators=no --man=no deploy/waffle-collector@.service deploy/waffle-display.service deploy/waffle-weather.service deploy/waffle-weather.timer
```

`CHROME` には一時ディレクトリを読み書きでき、サンドボックスが動く実行ファイルを指定します。合成 SQLite、ソケットと HTTPS の模擬応答、使い捨てブラウザープロファイルで検証します。実機の画面や個別の Hermes 環境との互換性は別途確認が必要です。

## 出典・ライセンス

天気は [Open-Meteo](https://open-meteo.com/)（[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)）に基づき、値を丸め、天気コードを独自の風景に変換します。商用利用などは [API 利用条件](https://open-meteo.com/en/terms) を確認してください。コードと独自の図案は [MIT](LICENSE) です。
