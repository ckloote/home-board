# home-board

A small display board for the house. Muse (through Home Link) and your own tools on the Pi post
short text cards; e-ink panels show each board as a picture, and any browser can show it as a
web page.

```
Home Link (agent VLAN) ──http :8091, muse token only──▶ api-muse ┐
Sleeper tool / CLV harness ──https 127.0.0.1:8443─────▶ api      ├─ ./data/*.json
E-ink panels, browsers ──http :8090, read-only────────▶ display  ┘
```

- Muse never gets a shell on the Pi. It can only reach its own write port, and only post text
  cards.
- Muse's port is plain HTTP on purpose. Muse's only route to your LAN is its sandbox's proxy,
  which intercepts TLS and can't complete a connection to a self-signed service. That proxy sees
  the traffic either way, so TLS on this hop would hide nothing from it. To keep the trade-off
  small, port 8091 accepts only the `muse` token (`BOARD_API_WRITERS=muse`); the other tokens
  only ever travel over TLS. The `muse` token can only post text cards, and rotating it takes a
  minute.
- Each writer (muse, sleeper, clv) has its own token and board list, and can only change its own
  cards.
- The web page inserts everything as plain text, so nothing posted can run as script.
- Three containers, read-only filesystems, no capabilities, 128 MB each. It won't get in the way of
  the other software on the Pi.

## 1. Install on the Pi

```sh
mkdir -p ~/home-board && cd ~/home-board      # copy these files here
mkdir -p data config certs
sudo chown 10001:10001 data                   # the container runs as uid 10001
cp config.example.yaml config/config.yaml
```

### Certificate (for the API port)

Use the Pi's LAN IP (give it a DHCP reservation first):

```sh
PI_IP=192.168.1.50
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 \
  -keyout certs/key.pem -out certs/cert.pem -subj "/CN=home-board" \
  -addext "subjectAltName=IP:${PI_IP},IP:127.0.0.1,DNS:localhost"
sudo chown 10001:10001 certs/key.pem && sudo chmod 600 certs/key.pem   # only the container user reads it

# Its public-key pin, for any client on your LAN that wants to pin rather than trust the file
# (Muse can't use it: its port is plain HTTP; see the top of this README):
openssl x509 -in certs/cert.pem -pubkey -noout \
  | openssl pkey -pubin -outform der | openssl dgst -sha256 -binary | base64
```

### Tokens

One per writer. Only the hash goes in `config/config.yaml`:

```sh
T=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
echo "token (store it, shown once): $T"
printf %s "$T" | sha256sum | cut -d' ' -f1   # just the 64 hex characters
```

Repeat for each writer you use, and list only those in the config. The service checks the
config when it starts and refuses to run with a placeholder or a malformed hash; the reason is in
`docker compose logs`. To rotate a token, replace its hash and `docker compose restart`.

### Start

```sh
docker compose up -d --build
curl -s http://localhost:8090/b/kitchen/data.json
```

Smoke test a write (token in a header file, not on the command line):

```sh
printf 'Authorization: Bearer %s\n' "$T" > ~/.home-board.hdr && chmod 600 ~/.home-board.hdr
curl -s --cacert certs/cert.pem -H @$HOME/.home-board.hdr -H 'Content-Type: application/json' \
  -X PUT https://127.0.0.1:8443/api/boards/kitchen/cards/hello \
  -d '{"title":"Hello","body":"Board is working","ttl_minutes":30}'
```

## 2. Firewall

Rules on the router, for the agent VLAN that holds Home Link:

| From | To | Port | Action | Why |
|---|---|---|---|---|
| Home Link | router | udp/53, DHCP | allow | basics |
| Home Link | Pi | tcp/8091 | allow | Muse's write port only (not 8443, 8090, 8080 or 22) |
| Home Link | Brother printer | tcp/631 | allow | IPP printing skill |
| Home Link | Apple TV | udp/5353, tcp any | allow | pyatv: unicast discovery plus its service ports |
| Home Link | any RFC1918 | any | deny | everything else on the LAN |
| Home Link | internet | any | allow | needed for its own session to Meta |
| any LAN | agent VLAN | any | deny | nothing initiates into it |

Docker-published ports bypass `ufw` on the Pi, so these rules have to be on the router, not the
host. Because discovery doesn't cross VLANs, tell Muse the printer's and Apple TV's IPs (give them
DHCP reservations).

## 3. Give Muse the skill

1. Edit `SKILL.md`: put in the Pi's IP. (No certificate pin: Muse's port is plain HTTP.)
2. Get the `muse` token to Muse as a header file only its user can read, not through chat.
3. Paste `SKILL.md` into a Muse chat, then try: "Put a card on the kitchen board that says the
   board is live, and have it expire in an hour."

## 4. Posting from your own tools

The Sleeper tool and CLV harness run on the same Pi, so they post over localhost.

**sleeper-lineup** has this built in from 0.4.0: set `LOCKIN_BOARD_URL`,
`LOCKIN_BOARD_TOKEN` and `LOCKIN_BOARD_CA` in its `.env` and run
`lockin digest --board` (its deployment guide, §6a). It posts one card,
`sleeper.lockin-digest`, to the desk board each morning.

For anything else, such as the CLV harness, the whole client is this:

```python
import os, requests

BOARD = "https://127.0.0.1:8443/api/boards/desk/cards"
HDRS = {"Authorization": f"Bearer {os.environ['HOME_BOARD_TOKEN']}"}
CERT = os.path.expanduser("~/home-board/certs/cert.pem")

def post_card(card_id, title, items=(), body="", priority=0, ttl_minutes=None):
    r = requests.put(f"{BOARD}/{card_id}", headers=HDRS, verify=CERT, timeout=5,
                     json={"title": title, "body": body, "items": list(items),
                           "priority": priority, "ttl_minutes": ttl_minutes})
    r.raise_for_status()

post_card("clv-summary", "CLV · last 7 days",
          body="Tracked bets: ...", items=["...", "..."], ttl_minutes=24 * 60)
```

Re-posting with the same `card_id` updates the card in place.

## 5. E-ink panel (reTerminal E1001)

The panel can't run a browser, so the display port also serves each board as an
800×480 black-and-white picture: `http://raspberrypi.local:8090/b/<board>/eink.png`. The
panel downloads it, draws it and, on battery, goes back to sleep. The layout lives
in `eink.py`, so design changes never mean reflashing the panel. The footer says
when the picture was drawn, which also shows when the panel has stopped updating.

Firmware is ESPHome, configured in `esphome/`:

| File | Use |
|---|---|
| `desk-panel.yaml` | Plugged in over USB-C. Refreshes every 10 minutes. Green button: refresh now. Left white: kitchen board. Right white: desk board. Later updates go over Wi-Fi. |
| `desk-panel-battery.yaml` | On battery. Wakes hourly, draws, sleeps. Green button wakes it for a refresh. Shows one board. |
| `reterminal-e1001-common.yaml` | The hardware, shared by both. |

The examples reach the Pi as `raspberrypi.local`. If its hostname is different (run
`hostname` on it), use `<hostname>.local`. `.local` names don't cross VLANs or subnets, so
a device on another one needs the Pi's IP (with a DHCP reservation) or a name from your
router's DNS.

### Flash it (once, over USB, from a laptop)

```sh
uv tool install esphome                # or: pipx install esphome
cd esphome
cp secrets.example.yaml secrets.yaml   # 2.4GHz Wi-Fi name and password, and two passwords of your choosing
# edit board_host in desk-panel.yaml if the Pi isn't raspberrypi.local
esphome run desk-panel.yaml            # compiles (several minutes the first time), then asks which port
```

Connect the panel with a USB-C cable that carries data, and pick its serial port
when asked. If it doesn't show up, it may be asleep: press the green button to
wake it, or slide its power switch off and on, then run the command again. After the
first flash, `esphome run desk-panel.yaml` updates it over Wi-Fi (plugged-in
version only; the battery version is asleep).

The panel needs to reach the Pi on tcp/8090. If it's on a different network or
VLAN from the Pi, open that port for it.

**If it shows white text on black,** remove `?invert=true` from the URLs in the
configs and flash again. **If drawing looks garbled,** Seeed suggests changing the
display model from `7.50inv2` to `7.50inv2alt`.

E-ink wears a little with every full refresh, so keep refreshes to every few
minutes at most.

## 6. Web page

Any browser on the LAN can show a board: `http://raspberrypi.local:8090/b/<board>`. It has a
clock, refreshes every 30 seconds, and shows a red dot with the time of the last
good update if it loses the Pi. Handy for checking what a panel will show, or for
leaving up on a spare screen.

### On a TV, with a Pi Zero 2 W

A Pi Zero 2 W behind the TV, on a spare HDMI input, shows the web page full-screen. Hardware:
the Pi Zero 2 W, a mini-HDMI to HDMI cable, an 8–16 GB microSD card, and power. The TV's USB
port is often enough; if the Pi reboots or shows a lightning-bolt icon, use a 5V/2.5A supply.
Skip the original Pi Zero / Zero W: current browsers don't support its older chip well.

It runs `cog`, a single-purpose WebKit browser made for small devices, drawing straight to the
screen with no desktop. Full Chromium also works but is tight on 512 MB.

1. **Flash the card.** In Raspberry Pi Imager choose *Raspberry Pi OS Lite (64-bit)*. In its
   settings set a hostname (`board-tv`), your 2.4 GHz Wi-Fi, a user, and turn on SSH.
2. **Install the browser** (over SSH):

   ```sh
   sudo apt update && sudo apt full-upgrade -y
   sudo apt install -y cog
   sudo useradd --system --create-home --groups video,render,input kiosk
   ```

3. **Start it at boot.** Put this in `/etc/systemd/system/board-kiosk.service`, with your
   board Pi's name and the board you want:

   ```ini
   [Unit]
   Description=home-board kiosk
   Wants=network-online.target
   After=network-online.target

   [Service]
   User=kiosk
   ExecStart=/usr/bin/cog --platform=drm http://raspberrypi.local:8090/b/kitchen
   Restart=always
   RestartSec=10

   [Install]
   WantedBy=multi-user.target
   ```

   ```sh
   sudo systemctl daemon-reload
   sudo systemctl enable --now board-kiosk
   ```

   If the screen stays on the console, `journalctl -u board-kiosk` says why. If `cog` won't
   start on your OS release, run Chromium instead: install `chromium` and `cage`, and change
   `ExecStart` to `/usr/bin/cage -- chromium --kiosk --noerrdialogs --disable-infobars <URL>`.

4. **Protect the card (optional, recommended).** A TV's USB port cuts power whenever the TV
   turns off, which can corrupt a card being written to. Once everything works, turn on
   `sudo raspi-config` → *Performance Options* → *Overlay File System*. The card becomes
   read-only and every boot starts clean. Turn it off again before changing anything.

The Pi Zero needs to reach the board Pi on tcp/8090, like the e-ink panels. If the page
doesn't load (red dot, "offline"), check that first.

**Turning the TV on and off (optional).** Over HDMI-CEC, the Pi can turn the TV on, switch it
to the Pi's input, and put it on standby. Install `v4l-utils`, then:

```sh
cec-ctl -d0 --playback                 # once per boot: announce the Pi as a playback device
cec-ctl -d0 --to 0 --image-view-on     # turn the TV on and switch to the Pi
cec-ctl -d0 --to 0 --standby           # TV to standby
```

To have the board on in the morning and off at night, add them to the kiosk user's crontab
(`sudo crontab -u kiosk -e`):

```
@reboot   sleep 30 && cec-ctl -d0 --playback
30 6 * * * cec-ctl -d0 --to 0 --image-view-on
0 22 * * * cec-ctl -d0 --to 0 --standby
```


This needs the Pi on its own power supply: if it's powered from the TV's USB port, it's off
whenever the TV is, so it can't turn the TV back on. Not every TV honours every CEC command; check the TV's settings for CEC (often under a brand
name like Anynet+, Bravia Sync or SimpLink) and turn it on.

## API reference

| Method | Path | Notes |
|---|---|---|
| GET | `/healthz` | no auth. API ports: `:8443` (TLS, all writers), `:8091` (HTTP, muse only) |
| GET | `/api/boards` | boards this token may write |
| GET | `/api/boards/{board}` | all active cards on the board |
| PUT | `/api/boards/{board}/cards/{id}` | create or replace your card |
| DELETE | `/api/boards/{board}/cards/{id}` | delete your card |
| DELETE | `/api/boards/{board}/cards` | delete all your cards on the board |
| GET | `:8090/b/{board}` | web page (display port) |
| GET | `:8090/b/{board}/data.json` | what the web page polls |
| GET | `:8090/b/{board}/eink.png` | the board as an 800×480 e-ink picture; `?invert=true` swaps black and white |

Limits: title 80 chars, body 600, 12 items of 120 each, 12 cards per writer per board, TTL up to
14 days, 30 writes per minute per writer.
