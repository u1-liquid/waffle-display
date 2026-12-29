# waffle-display

[日本語](README.ja.md)

A local, always-on display for [Hermes Agent](https://github.com/NousResearch/hermes-agent). See who's working, recent claims and completions, today's totals and ten minutes of CPU, memory and physical network throughput. Confirmed inactivity switches immediately and continuously to the landscape clock. While work (including scheduled jobs) is running, the display shows Mission Control and automatically switches to the ambient clock for one minute around each 10-minute boundary (`[−30s, +30s)` in the displayed local clock, e.g. `:09:30`–`:10:29` and `:59:30`–`:00:29`), continuing to refresh in the background and returning to the latest work at `+30s`. New work outside that window brings the dashboard back on the next sample, without a cooldown.

![Active dashboard with fictional agents and system graphs](docs/images/busy.png)
![Idle clock with synthetic Tokyo weather at dusk](docs/images/idle.png)

## Try it offline

Use Python 3.11+ with SQLite and IANA timezone data, and a recent Chrome or Chromium browser. No pip packages, server, account, Hermes installation or API key are needed for the demo.

```sh
git clone https://github.com/u1-liquid/waffle-display.git
cd waffle-display
python3 -B src/dashboard.py busy busy.html
python3 -B src/dashboard.py idle idle.html --config examples/config.example.json
```

Open the two generated files directly in your browser. Use new filenames on subsequent runs. The example shows fictional agents at 17:42 JST in Tokyo. Metrics and weather are synthetic; neither demo reads local activity or calls a weather service. `src/display.html` is a template, not the entry point. Use a Japanese font such as Noto Sans CJK JP (`fonts-noto-cjk` on Debian) for the example labels.

## Configure

Create a private source copy outside the checkout **before** adding coordinates or profile names. Use a new directory in your own home; stop on any error. Keep editor backups and previews there too.

```sh
mkdir -m 0700 "$HOME/waffle-settings"
install -m 0600 examples/config.example.json "$HOME/waffle-settings/config.json"
stat -c '%U %a %n' "$HOME/waffle-settings" "$HOME/waffle-settings/config.json"
```

Verify your ownership and modes `700` and `600`. Edit the copy and pass its path with `--config` to preview the labels. The display is Japanese only. Remove `locale` from older configurations: `ja` and `en` are accepted but ignored; all other values, including `null`, are rejected. Names, titles and the configured time zone are unchanged.

Fields through `show_titles` in the example are required. Duplicate and unknown keys are rejected. The remaining fields are optional:

- `brand` defaults to `Waffle Display` (1–24 characters: letters, digits, spaces, `.`, `&`, `_`, `-`; not blank).
- `avatars`: `{}` by default. Map visible profile IDs to local PNG names, e.g. `{"editor":"leaf.png"}`. Use 1–63 ASCII letters, digits, `_` or `-`, starting with a letter or digit, then `.png`. Install trusted regular files under `/etc/waffle/avatars` (root-owned directory `0750` and files `0640`, group `waffle-kiosk`, no symlinks). Missing or unreadable images leave initials. A preview with these names can load the corresponding local files; keep them private. The `file:` image policy is not a directory access control.
- `display`: an unused local X display `:0`–`:999` without extra leading zeroes (default `:90`). `outputs`: a nonempty map of all connected XRandR names to supported refresh rates in Hz (1–1000, decimals allowed; default `{"DP-1":60}`). Names start with an ASCII letter or digit and may also contain `-`, `_`, `.` (63 characters maximum).

Choose an IANA zone supported by **both** Python `zoneinfo` and the display browser's `Intl`. Their timezone data can differ. Open the preview in the target browser: if it says “未対応のタイムゾーン” (unsupported time zone), update the browser or choose a shared zone appropriate for the location. Regenerate the preview or reinstall the corrected configuration and restart the collector and display. The clock does not fall back to UTC or the host zone.

- `host` and `location` are display labels, not network destinations. Use non-sensitive labels (1–18 letters, digits, spaces, underscores or hyphens). Set `timezone` (IANA, e.g. `Asia/Tokyo`) for the clock, date and daily totals. Live weather uses JST. Local phases start at 05:00, 08:00, 16:00 and 19:00, not astronomical sunrise. Rain and snow animate unless reduced motion is requested.
- Before upgrading, remove `latitude` and `longitude` and add four strings, preserving leading zeros. Tokyo example: `jma_station` (AMeDAS) `44132`, `jma_office` (forecast office) `130000`, `jma_area` (forecast area) `130010`, `jma_temp_station` (temperature forecast point) `44132`. Match all four to the location label.
- `agents` maps one to seven exact gateway profile names to display labels. Active members, including those running only scheduled jobs, appear first. Both groups keep their configured order. Use full names for the roster, recent activity and completion notices. `other_profiles` lists additional served profiles that count towards activity without getting a row. Together they must match the running gateway exactly. `boards` lists named boards under `~/.hermes/kanban/boards`; the root `~/.hermes/kanban.db` is always read. Use `[]` for no additional boards.
- `interfaces` lists physical Linux network devices to sum, e.g. `["eth0"]`. Check `ip -brief link` and `/sys/class/net`; exclude bridges, virtual devices and loopback to avoid double counting. Rates use decimal bytes/s. Missing devices, counter resets and sampling gaps produce dashes, not zeroes.
- `show_titles` defaults to `false`. Keep it off on shared screens. **When enabled, titles appear unredacted, including any personal information or secrets.** The display shows up to 48 characters of a session title for an unambiguous active turn with matching ownership, or a task title matching the current run and owner. Parallel items without a displayable title or registered job name use a status phrase for that kind of work, never message text. Base64 is not encryption. Use only trusted labels, configuration and local accounts; do not share generated pages containing private labels.

### Scheduled work

Mission Control counts active people and their work separately. `2 / 5 人 · 5 件実行中` means two of five people are running five items between them. `×N` groups concurrent work under one avatar. Each row shows up to three items with individual elapsed times and a count of any remaining items. `⏰` marks scheduled work. Cron alone counts as active work (returning to Mission Control outside the periodic 10-minute ambient window). When all work ends, confirmed idle switches immediately and continuously to Ambient without a 60-second wait.

While jobs run under `other_profiles`, the heading shows their combined count (e.g. `表示外のCRON ×2`) without names, IDs or extra rows. These jobs do not increase the active roster count. A missing row can read `待機中`, and active work also shows the landscape during the one-minute periodic ambient window (keeping `作業中` or `ゲートウェイ稼働` in the footer); confirmed inactivity is shown by the landscape together with `待機中` in the footer. An expired sample clears job markers and titles and shows `確認不可` (unavailable) in the footer.

The collector reads `cron/executions.db` under each profile home, including `other_profiles`. A home without cron history needs no ledger. Only started, unfinished `running` attempts with a matching live Linux process and less than two hours since the last progress update (or claim if no update) count. Claims and finished jobs do not count. An unreadable ledger, uncertain process identity, stalled run or unresolved handoff prevents confirmed idle. Gateway counts can overlap the roster; do not add them together.

To show a trusted name, add `"cron_names": {"default": {"example-job-id": "Garden report"}}` to your private JSON configuration. Use the exact profile from `agents` or `other_profiles` and the job ID. With `show_titles` enabled, each visible job shows its configured name. Names for `other_profiles` appear only in recent activity, never in the combined count. The browser receives neither the mapping nor job IDs. Waffle never uses `jobs.json`, prompts, output or cron session titles as names.

### Recent activity

The panel shows the three newest events in the past 24 hours: Kanban claims and completions, plus actual `CRON` starts, completions and failures. At the same instant, endings come first. A scheduled time or claim alone is not a cron start. Cron history does not wake Ambient, trigger a completion notice or change Kanban totals.

Kanban uses the event's exact task and run, not the current assignee. Cron uses the profile that owns the ledger. Roster members use their `agents` names. For a profile in `other_profiles`, optionally add `"activity_aliases": {"helper": "Garden team"}` to the private configuration. Use only nonblank labels of 1–18 letters, digits, spaces, underscores or hyphens. Aliases are visible even with titles off. Without an alias the label is `他のメンバー` (other member); an unresolved owner appears as `担当不明` (unknown owner).

**On a private screen only**, `show_titles: true` also displays the matching task's current title or the configured cron name, up to 48 plain-text characters. Long lines are shortened to fit. With titles off (default), or without a valid title or mapping, only the time, owner, action and applicable `CRON` marker appear.

## Dedicated Linux console

This is an example for a dedicated seat, not a desktop overlay. Use x86-64 Linux with Landlock ABI 3+, pidfds, systemd, logind, PAM, readable host `/proc/1/net/dev`, rootless Xorg, xauth, xrandr, xset, Liberation/DejaVu fonts, and Chrome with a working unprivileged sandbox. Install the distribution packages first (on Debian-like systems: `python3`, `tzdata`, `ca-certificates`, `libpam-systemd`, `xserver-xorg`, `xauth`, `x11-xserver-utils`, `fonts-liberation`, `fonts-dejavu-core`, plus Chrome). Do not disable the browser sandbox.

The collector expects the Hermes user's `~/.hermes/gateway_state.json`, owner-only `gateway.sock` with protocol 1 `active-work`, `state.db` in the root for `default` and `profiles/<name>` for other profiles, and Kanban databases with tasks, runs and events. It checks the local peer, reads SQLite in read-only mode and limits writes to its runtime directory. Internal Hermes schemas can change. Missing data, unexpected boards, stale leases or unavailable socket access prevent confirmed idle. A snapshot expires within five seconds. No messages or task descriptions are displayed. The kiosk reads local files only; neither it nor the collector needs a public listener.

### First installation

Install Git and GNU Make. The services run directly from `/opt/waffle/src`. Use a root-owned HTTPS clone of public `main`, not a link into a home or workspace. Only root may write the checkout, including `.git`; service accounts need to traverse directories and read the runtime files. Review the upstream and revision before trusting them: `sudo make install` executes repository code as root and replaces systemd and PAM definitions. Do not automate pulls or store private files or local patches in the clone.

Before installation or update, check `/opt`, `/opt/waffle`, `src/` and `deploy/` and the files used for installation and runtime, including `Makefile`. They must be root-owned, not symlinks, with no group or other writes and no extended access ACLs (check with `getfacl`). Both group and other need read and traverse permissions on directories and read permission on files (typically `0755` and `0644`). A matching group or named ACL can deny access even if other allows it. Stop on conflicts; do not loosen private permissions under `/etc/waffle`.

Use a fresh installation. Back up existing files and record the current tty1/getty state first. Stop if these account names or destinations are already in use. Keep a separate working SSH or console session for rollback. Do not take over an occupied tty or a display manager's seat.

1. Check `getent passwd hermes` for the existing non-root Hermes account (substitute its login throughout). The collector instance selects `User` and systemd supplies that user's home from the account database. Run exactly one instance. Check `/usr/bin/google-chrome-stable`, `/usr/lib/xorg/Xorg`, active tty1 on seat0, and `xrandr --query` in a suitable X session. Set `display` and `outputs` in the private config, not in source. Every output must mirror at 1920×1080, origin 0,0.
2. Record `systemctl show getty@tty1.service -p LoadState -p UnitFileState -p ActiveState -p SubState`. Proceed only if loaded, unmasked, nonconflicting and either `inactive/dead` or `active/running` with no logged-in user. Stop on an existing mask (including `masked-runtime`), an unknown state or a conflict. Preserve all existing masks.
3. From the checkout, replace `hermes` below with the collector account. Use a new `waffle-config` group only for the three readers. Never grant `waffle-read` to weather. Stop on any failed check.

```sh
sudo groupadd --system waffle-read
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin waffle-weather
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin waffle-kiosk
sudo groupadd --system waffle-config
sudo usermod -aG waffle-config hermes
sudo usermod -aG waffle-config waffle-kiosk
sudo usermod -aG waffle-config waffle-weather
sudo git clone https://github.com/u1-liquid/waffle-display.git /opt/waffle
cd /opt/waffle
sudo git status --short --branch
sudo install -d -o root -g waffle-config -m 0750 /etc/waffle
sudo getfacl -p /etc/waffle
```

Use `getfacl` from the `acl` package. Stop before copying the configuration if the directory has named or default ACL entries. Otherwise continue:

```sh
sudo install -o root -g waffle-config -m 0640 "$HOME/waffle-settings/config.json" /etc/waffle/config.json
sudo stat -c '%U:%G %a %n' /etc/waffle /etc/waffle/config.json
sudo getfacl -p /etc/waffle/config.json
getent group waffle-config
sudo -u hermes -g waffle-read test -r /etc/waffle/config.json
sudo -u waffle-kiosk test -r /etc/waffle/config.json
sudo -u waffle-weather test -r /etc/waffle/config.json
```

Verify `root:waffle-config` with modes `750` and `640`, only the three members above, and no extra ACL grants. Recheck after edits. For optional portraits create `sudo install -d -o root -g waffle-kiosk -m 0750 /etc/waffle/avatars` and use `sudo install -o root -g waffle-kiosk -m 0640 "$HOME/waffle-settings/leaf.png" /etc/waffle/avatars/` for each selected file. Check ACLs and group membership: only the kiosk should have non-root access.

Run the installer first. Only after it succeeds, take over the dedicated console and record whether this installation successfully added the mask:

```sh
sudo make install
sudo systemctl mask --now getty@tty1.service
sudo chvt 1
sudo systemctl enable --now waffle-collector@hermes.service waffle-display.service
```

After the first sample, verify the feed exists and is readable by the kiosk's feed group but inaccessible to weather. All three commands must succeed before enabling weather:

```sh
sudo -u waffle-kiosk -g waffle-read test -r /run/waffle-feed/status.json
sudo -u waffle-weather test ! -x /run/waffle-feed
sudo -u waffle-weather test ! -r /run/waffle-feed/status.json
```

Optional weather: `sudo systemctl enable --now waffle-weather.timer`. The first trigger is one second after boot (immediately if already past), then at :00, :15, :30 and :45 JST each hour. A separate restricted account downloads the national AMeDAS map and the selected office forecast from JMA over HTTPS. Requests disclose your public IP, the observation timestamp and forecast office, not coordinates, station IDs or an API key. Never put credentials in the configuration.

Temperature and humidity are quality-checked observations. The scene and condition summarize the primary forecast for that JST date. Rain probability covers the current six-hour interval (or the upcoming interval just after issue).

Each refresh also requests JMA’s [national daily high and low CSVs](https://www.data.jma.go.jp/stats/data/mdrr/docs/csv_dl_readme.html) over HTTPS. `www.data.jma.go.jp` sees your public IP; Waffle selects `jma_station` locally. The hourly reports usually appear around 50 minutes after the hour. They include observations before startup but can lag the current reading. Incomplete reports (quality 4) count only as provisional bounds, not final records.

For today in Japan, Waffle takes the higher of the forecast and observed highs and the lower of the two lows. It rounds each result once to the nearest whole °C (ties to even). Each side uses the only available value or “—” if neither is available. A missing CSV affects only that side; before the first report after midnight, only applicable forecasts count. A fresh update never fills gaps from the previous sample.

Ambient shows the original retrieval time in JST. It adds the retrieval date in JST only when the reading is from a different day in the display’s time zone. The same location’s last valid sample survives beyond an hour until a successful refresh. The clock works without a cache, including after reboot.

Check `systemctl status waffle-collector@hermes waffle-display` and `systemctl list-timers waffle-weather.timer`. Verify the rows, then idle and resume. If unavailable, check profile/board coverage, database permissions, gateway freshness, Landlock and device names. If the display fails, check the active VT, logind session, Xorg paths and exact output modes. After changing configuration restart both services and run `sudo systemctl start waffle-weather.service` only if weather is desired.

### Migrate a copied installation

1. Keep an alternate login. Back up the old directory, private inputs, PAM, units and drop-ins outside Git, preserving permissions. Record the exact collector instance and each unit's enabled and active states separately. Stop on unexplained overrides or multiple collectors. Check that the existing config represents the selected display and outputs. Do not recreate accounts, replace `/etc/waffle/config.json` or change getty.
2. Stop only running components, timer first. If migrating `waffle-collector.service`, disable the old unit if enabled and archive it outside the unit search path. Map it to one instance for the same account. Move the old `/opt/waffle` aside to a protected backup. Clone into the vacant path as above. Transfer trusted PNGs from the backup to `/etc/waffle/avatars/` with the permissions above; never overwrite an existing portrait without resolving the conflict.
3. Run `cd /opt/waffle` and `sudo make install`. Inspect `systemctl cat` for the actual instance, display, weather and timer. Check `/opt/waffle/src/` entry points, display `Type=simple` and `PAMName=waffle-display`. Restore recorded enablement separately from activity. Start only previously running components, collector first; repeat the feed checks before restoring the weather schedule. Check the screen and portraits. On failure stop the new components, undo new enablement, set the clone aside, restore the old directory and definitions, run `sudo systemctl daemon-reload` and restore the recorded states.

### Manual update and rollback

Before updating, record `sudo git -C /opt/waffle rev-parse HEAD` and unit states. Keep backups as for migration. Check for a clean `main` and trusted origin. Stop on errors or unexpected changes; a pull changes the runtime files even before install.

```sh
cd /opt/waffle
sudo git pull --ff-only
sudo make install
```

The installer validates the checkout and settings, installs the units and PAM file, reloads systemd and refreshes only the active collector instance, display and weather timer. It never enables units or starts a separate weather request. An active timer can trigger immediately. Check status, timer, feed access and screen as above against the recorded states.

Installation is not transactional. If an update fails, check what changed. From a clean checkout run `sudo git switch --detach <previous-commit>` with the recorded ID, then `sudo make install` from that revision. Restore any previously active units that failed and recheck. If that revision lacks the installer, restore the migration backup instead. Return to a reviewed, corrected `main` with `sudo git switch main` before the next update.

### Undo a fresh installation

From the alternate session, stop the display before restoring the previous tty owner. Skip weather commands if not installed.

```sh
sudo systemctl disable --now waffle-weather.timer waffle-display.service waffle-collector@hermes.service
sudo systemctl stop waffle-weather.service
sudo rm /etc/systemd/system/waffle-collector@.service /etc/systemd/system/waffle-display.service /etc/systemd/system/waffle-weather.service /etc/systemd/system/waffle-weather.timer
sudo rm /etc/pam.d/waffle-display
sudo systemctl daemon-reload
```

Use the recorded getty state, not the current activity alone:

| Before setup | Undo this installation's mask only | Restore activity |
|---|---|---|
| Unmasked, inactive | `sudo systemctl unmask getty@tty1.service` if added | Leave stopped |
| Unmasked, running | `sudo systemctl unmask getty@tty1.service` if added | Once unmasked, `sudo systemctl start getty@tty1.service` if stopped |
| Already masked (persistent or runtime) | No change; setup excluded | No change |

Repeat the `systemctl show` check and compare with the recorded state. Restore backups. Remove only files and accounts created for this installation: the clone in `/opt/waffle`, new portraits and settings in `/etc/waffle` and their empty directories, the `waffle-kiosk` and `waffle-weather` users and their unused groups, `waffle-read` and `waffle-config`. The weather runtime cache may persist until reboot. Leave the Hermes account and its data intact.

## Test locally

The installer tests require `setfacl` (package `acl`) and a temporary filesystem with POSIX ACL support.

```sh
python3 -B -m unittest -v tests.test_demo tests.test_status tests.test_feeds
CHROME=google-chrome python3 -B -m unittest discover -v
systemd-analyze verify --generators=no --man=no deploy/waffle-collector@.service deploy/waffle-display.service deploy/waffle-weather.service deploy/waffle-weather.timer
```

Set `CHROME` to a sandboxed Chrome executable that can read and write a fresh temporary directory. Tests use synthetic SQLite, socket and HTTPS inputs and disposable browser profiles. They do not exercise a physical seat or prove compatibility with a particular live Hermes installation.

## Credits

Source: processed [Japan Meteorological Agency](https://www.jma.go.jp/) AMeDAS observations and forecasts. We select and round numeric values and group weather codes for original artwork and backgrounds. Credit is provided here, not on the ambient screen. See [JMA terms](https://www.jma.go.jp/jma/kishou/info/coment.html). Public Data License 1.0 (PDL1.0) does not apply to uncopyrightable facts such as numerical data; this exception does not generally cover text or images. Code and original artwork: [MIT](LICENSE).
