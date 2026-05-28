# beatmatch-voter

A lightweight Python client that automates votes on [beatmatch.fr](https://www.beatmatch.fr) moodtracker sessions. Each run creates a **fresh session** (new JWT, new Socket.IO `sid`, new random pseudo), so every vote is counted independently.

---

## How it works

1. **Join** — `POST /moodtracker/{djUrl}/join` to obtain a short-lived JWT.
2. **Handshake** — `GET /socket.io/?EIO=4&transport=polling` to obtain an Engine.IO `sid`.
3. **Upgrade** — Upgrade the connection to WebSocket, complete the Engine.IO probe (`2probe` / `3probe` / `5`).
4. **Vote** — Connect to the `/moodtracker` Socket.IO namespace and emit `elementVoted` with the target `elementId`.

---

## Requirements

- Python 3.10+
- [`requests`](https://pypi.org/project/requests/)
- [`websocket-client`](https://pypi.org/project/websocket-client/)

```bash
pip install requests websocket-client
```

---

## Usage

```bash
python beatmatch_bot.py --element-id <UUID> [options]
```

| Argument | Default | Description |
|---|---|---|
| `--element-id` | *(required)* | UUID of the track to vote for |
| `--dj-url` | *(your DJ slug)* | Slug from the beatmatch.fr URL: `/dj/<slug>/moodtracker` |
| `--pseudo-prefix` | `pseudo` | Prefix for the randomly generated username |
| `--count` | `1` | Number of independent sessions to run |
| `--delay` | `0.5` | Delay in seconds between sessions |
| `--proxies-file` | — | Path to a text file with one proxy per line |
| `--proxies` | — | Comma-separated list of proxies inline |
| `--rate-limit` | `3` | Max joins per minute on the same IP (auto-throttle, ignored when proxies are used) |
| `--no-print-requests` | — | Suppress HTTP/WebSocket request logs |

---

## Rate limiting & anti-ban

The server bans an IP **permanently from a moodtracker session** after **3 join attempts in 1 minute**.

Two strategies are available:

### Option A — Proxy rotation (fast, no waiting)

Proxies are cycled in round-robin: vote 1 → proxy 1, vote 2 → proxy 2, etc.
You need at least `ceil(count / 3)` distinct IPs to never hit the limit.

**From a file** (one proxy per line, `#` lines are ignored):

```
# proxies.txt
http://1.2.3.4:8080
http://5.6.7.8:3128
socks5://user:pass@9.10.11.12:1080
```

```bash
python beatmatch_bot.py --element-id <UUID> --count 40 --proxies-file proxies.txt
```

**Inline:**

```bash
python beatmatch_bot.py --element-id <UUID> --count 40 \
  --proxies "http://1.2.3.4:8080,http://5.6.7.8:3128"
```

Supported schemes: `http://`, `https://`, `socks4://`, `socks5://` (SOCKS requires `pip install requests[socks]`).

### Option B — Auto-throttle on a single IP (no proxies needed, slower)

When no proxies are provided, the bot enforces a **sliding-window rate limit** before each join.
It tracks the timestamps of the last N votes (N = `--rate-limit`, default `3`) and sleeps automatically if the window is full.

```bash
# 40 votes, 3/min auto-throttle — takes ~13 minutes, zero bans
python beatmatch_bot.py --element-id <UUID> --count 40
```

To be more conservative (e.g. if the server ever tightens the limit):

```bash
python beatmatch_bot.py --element-id <UUID> --count 40 --rate-limit 2
```

---

## Examples

```bash
# Single vote
python beatmatch_bot.py --dj-url My_DJ_Slug --element-id <UUID>

# 10 votes, quiet output
python beatmatch_bot.py --dj-url My_DJ_Slug --element-id <UUID> --count 10 --no-print-requests

# 40 votes via proxy rotation
python beatmatch_bot.py --element-id <UUID> --count 40 --proxies-file proxies.txt

# 40 votes, single IP, auto-throttled at 3/min
python beatmatch_bot.py --element-id <UUID> --count 40
```

> **Note:** `--dj-url` is the slug from the beatmatch.fr URL.
> Example: for `https://www.beatmatch.fr/dj/Le_Phoenix_By_XS/moodtracker` the slug is `Le_Phoenix_By_XS`.

---

## Finding the element ID

The `elementId` is the UUID of a track in the moodtracker playlist.

**Recommended method — Burp Suite (WebSocket traffic):**

1. Open Burp Suite and configure your browser to proxy through it.
2. Navigate to the moodtracker page (`beatmatch.fr/dj/<slug>/moodtracker`).
3. In Burp, go to **Proxy → WebSockets history**.
4. Look for incoming frames on the `/socket.io/` connection — the server sends an `init` event containing the full playlist. Each track object has an `"id"` field: that is the `elementId` to pass to `--element-id`.

**Example track object from an incoming WebSocket frame:**

```json
{
    "id": "21c3a2d1-5594-48f6-84eb-e1995e1e2e83",
    "done": false,
    "refused": false,
    "viewed": false,
    "playTime": "",
    "approved": true,
    "submitterId": "34951e67-c1fa-4cdf-b75b-337894f4adf2",
    "submitterName": "Nathan",
    "votersIdList": [],
    "createdAt": "2026-05-26T20:17:37.687Z",
    "type": "Track",
    "title": "Toi et moi",
    "artist": "GMT",
    "cover": "https://api.deezer.com/album/104270932/image",
    "rank": 442055
}
```

The `"id"` field (`21c3a2d1-...`) is what you pass to `--element-id`. The `"votersIdList"` array shows current voters — its length is the current vote count.

---

## Output

Each session logs its own request/response trace:

```
HTTP POST https://beatmatch-29fe0b0fb563.herokuapp.com/moodtracker/<dj_url>/join
HTTP response status=201
...
WS SEND 2probe
WS RECV 3probe
WS SEND 5
WS SEND 40/moodtracker,
WS RECV 40/moodtracker,{"sid":"..."}
WS RECV 42/moodtracker,["init",{...}]
Etat initial (init): voters=5
WS SEND 42/moodtracker,["elementVoted",{"elementId":"..."}]
WS RECV 42/moodtracker,["elementVoted",{"newElements":[...]}]
Etat apres vote (elementVoted): voters=6
Diagnostic vote userId=... before=5 after=6
```

---

## Disclaimer

This tool is for educational purposes only. Use responsibly and in accordance with the platform's terms of service.
