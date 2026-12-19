# waffle-display

[日本語](README.ja.md)

A local, always-on display for [Hermes Agent](https://github.com/NousResearch/hermes-agent). See who's working, recent claims and completions, today's totals and ten minutes of CPU, memory and physical network throughput. After 60 seconds of confirmed inactivity the display becomes a landscape clock. New work brings the dashboard back on the next sample, without a cooldown.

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

Open the two generated files directly in your browser. Use new filenames on subsequent runs. The example shows fictional agents at 17:42 JST near Tokyo Station. Metrics and weather are synthetic; neither demo reads local activity or calls a weather service. `src/display.html` is a template, not the entry point. Use a Japanese font such as Noto Sans CJK JP (`fonts-noto-cjk` on Debian) for the example labels.

## Configure

Create a private source copy outside the checkout **before** adding coordinates or profile names. Use a new directory in your own home; stop on any error. Keep editor backups and previews there too.

```sh
mkdir -m 0700 "$HOME/waffle-settings"
install -m 0600 examples/config.example.json "$HOME/waffle-settings/config.json"
stat -c '%U %a %n' "$HOME/waffle-settings" "$HOME/waffle-settings/config.json"
```

Verify your ownership and modes `700` and `600`. Edit the copy and pass its path with `--config` to preview the labels. Fields through `show_titles` in the example are required. Duplicate and unknown keys are rejected. The last five settings are optional:

- `locale`: `en` (default) or `ja` for Japanese dates, activity and weather. A Japanese row can say 待機中 when data is unavailable; only the landscape indicates confirmed idle. `brand` defaults to `Waffle Display` (1–24 characters: letters, digits, spaces, `.`, `&`, `_`, `-`; not blank).
- `avatars`: `{}` by default. Map visible profile IDs to local PNG names, e.g. `{"editor":"leaf.png"}`. Use 1–63 ASCII letters, digits, `_` or `-`, starting with a letter or digit, then `.png`. Install trusted regular files under `/opt/waffle/avatars` (root-owned directory `0750` and files `0640`, group `waffle-kiosk`, no symlinks). Missing or unreadable images leave initials. A preview with these names can load the corresponding local files; keep them private. The `file:` image policy is not a directory access control.
- `display`: an unused local X display `:0`–`:999` without extra leading zeroes (default `:90`). `outputs`: a nonempty map of all connected XRandR names to supported refresh rates in Hz (1–1000, decimals allowed; default `{"DP-1":60}`). Names start with an ASCII letter or digit and may also contain `-`, `_`, `.` (63 characters maximum).

Choose an IANA zone supported by **both** Python `zoneinfo` and the display browser's `Intl`. Their timezone data can differ. Open the preview in the target browser: if it says “Unsupported time zone”, update the browser or choose a shared zone appropriate for the location. Regenerate the preview or reinstall the corrected configuration and restart the collector and display. The clock does not fall back to UTC or the host zone.

- `host` and `location` are display labels, not network destinations. Use non-sensitive labels (1–18 letters, digits, spaces, underscores or hyphens). Set `latitude` (−90 to 90), `longitude` (−180 to 180) and `timezone` (IANA, e.g. `Asia/Tokyo`) together. The clock, date, daily totals and forecast use that zone. Local phases start at 05:00, 08:00, 16:00 and 19:00, not astronomical sunrise. Rain and snow animate unless reduced motion is requested.
- `agents` maps one to five exact gateway profile names to display labels, in row order. `other_profiles` lists additional served profiles that count towards activity without getting a row. Together they must match the running gateway exactly. `boards` lists named boards under `~/.hermes/kanban/boards`; the root `~/.hermes/kanban.db` is always read. Use `[]` for no additional boards.
- `interfaces` lists physical Linux network devices to sum, e.g. `["eth0"]`. Check `ip -brief link` and `/sys/class/net`; exclude bridges, virtual devices and loopback to avoid double counting. Rates use decimal bytes/s. Missing devices, counter resets and sampling gaps produce dashes, not zeroes.
- `show_titles` defaults to `false`. Keep it off on shared screens. **When enabled, titles appear unredacted, including any personal information or secrets.** The display shows up to 48 characters of the session title only for an unambiguous active turn with matching ownership. It never substitutes message text. Base64 is not encryption. Use only trusted labels, configuration and local accounts; do not share generated pages containing private labels.

## Dedicated Linux console

This is an example for a dedicated seat, not a desktop overlay. Use x86-64 Linux with Landlock ABI 3+, pidfds, systemd, logind, PAM, readable host `/proc/1/net/dev`, rootless Xorg, xauth, xrandr, xset, Liberation/DejaVu fonts, and Chrome with a working unprivileged sandbox. Install the distribution packages first (on Debian-like systems: `python3`, `tzdata`, `ca-certificates`, `libpam-systemd`, `xserver-xorg`, `xauth`, `x11-xserver-utils`, `fonts-liberation`, `fonts-dejavu-core`, plus Chrome). Do not disable the browser sandbox.

The collector expects the Hermes user's `~/.hermes/gateway_state.json`, owner-only `gateway.sock` with protocol 1 `active-work`, `state.db` in the root for `default` and `profiles/<name>` for other profiles, and Kanban databases with tasks, runs and events. It checks the local peer, reads SQLite in read-only mode and limits writes to its runtime directory. Internal Hermes schemas can change. Missing data, unexpected boards, stale leases or unavailable socket access prevent confirmed idle. A snapshot expires within five seconds. No messages or task descriptions are displayed. The kiosk reads local files only; neither it nor the collector needs a public listener.

### Install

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
sudo install -d -m 0755 /opt/waffle
sudo install -d -o root -g waffle-config -m 0750 /etc/waffle
sudo getfacl -p /etc/waffle
```

Use `getfacl` from the `acl` package. Stop before copying the configuration if the directory has named or default ACL entries. Otherwise continue:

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

Verify `root:waffle-config` with modes `750` and `640`, only the three members above, and no extra ACL grants. Recheck after edits. Install the units and record whether this installation successfully added the mask:

```sh
sudo install -m 0644 deploy/waffle-display.pam /etc/pam.d/waffle-display
sudo install -m 0644 deploy/waffle-collector@.service deploy/waffle-display.service deploy/waffle-weather.service deploy/waffle-weather.timer /etc/systemd/system/
sudo systemctl daemon-reload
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

Optional weather: `sudo systemctl enable --now waffle-weather.timer`. The first trigger is one second after boot (immediately if already past), then at :00, :15, :30 and :45 JST each hour. A separate restricted account sends coordinates and timezone to Open-Meteo over HTTPS. This discloses the request location and your public IP. Never put credentials in the configuration. The last valid forecast is marked stale after 20 minutes and removed after an hour or at local midnight. Errors, unsupported zone aliases and DST offset mismatches can suppress weather without stopping the clock.

Check `systemctl status waffle-collector@hermes waffle-display` and `systemctl list-timers waffle-weather.timer`. Verify the rows, then idle and resume. If unavailable, check profile/board coverage, database permissions, gateway freshness, Landlock and device names. If the display fails, check the active VT, logind session, Xorg paths and exact output modes. After changing configuration restart both services and run `sudo systemctl start waffle-weather.service` only if weather is desired.

### Upgrade from a single collector service

Keep an alternate login. Back up the runtime, config, assets, PAM file, units and drop-ins, recording ownership, modes, enabled and active states. Transfer any local display constants to the optional settings above. Stop the timer, weather service and display before disabling and stopping `waffle-collector.service`. Archive that old unit and any superseded overrides outside the unit search path. Stop on unexplained overrides. Do not recreate users or change getty. Replace all seven runtime files, config, PAM and units as above; reload systemd and inspect `systemctl cat` for the new instance, display, weather and timer. Verify `Type=simple` and `PAMName=waffle-display` on the display. Start the instance and display, restoring previous enablement; repeat the feed checks before restoring optional weather. On failure stop the new services, disable the instance, remove the new template, restore the backup, reload and restore the old states.

### Roll back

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

Repeat the `systemctl show` check and compare with the recorded state. Restore backups. Remove only files and accounts created for this installation: the seven installed files and any new avatar files in `/opt/waffle`, `/etc/waffle/config.json` and its empty directory, the `waffle-kiosk` and `waffle-weather` users and their unused groups, `waffle-read` and `waffle-config`. The weather runtime cache may persist until reboot. Leave the Hermes account and its data intact.

## Test locally

```sh
python3 -B -m unittest -v tests.test_demo tests.test_status tests.test_feeds
CHROME=google-chrome python3 -B -m unittest discover -v
systemd-analyze verify --generators=no --man=no deploy/waffle-collector@.service deploy/waffle-display.service deploy/waffle-weather.service deploy/waffle-weather.timer
```

Set `CHROME` to a sandboxed Chrome executable that can read and write a fresh temporary directory. Tests use synthetic SQLite, socket and HTTPS inputs and disposable browser profiles. They do not exercise a physical seat or prove compatibility with a particular live Hermes installation.

## Credits

Weather data: [Open-Meteo](https://open-meteo.com/) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)); values are rounded and codes are mapped to local artwork. Check the [API terms](https://open-meteo.com/en/terms) before use, especially for commercial installations. Code and original artwork: [MIT](LICENSE).
