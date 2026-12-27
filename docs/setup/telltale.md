# TelltaleDNS setup

TelltaleDNS 0.10 or newer. ph-intercept uses its API with an API token: stats, blocking, list updates, and scans, plus its live query stream for the ships, so there's nothing else to turn on.

**1.** In TelltaleDNS, open **Settings → API tokens**. Give the token a name like `ph-intercept`, keep **Kind** on "for my scripts", set **Scope** to **write (operator)**, and press **Create token**. Copy it: it's shown once.

A **read (viewer)** token works too, for a wall display: stats and ships show, but the blocking and list buttons can't change anything, and the log says so. Basic sign-in (username and password) isn't used: TelltaleDNS keeps it off by default.

**2.** Put the token in a `.env` file next to your `compose.yaml`:

```env
BLOCKER_TOKEN=tt_your_token
```

Portainer users: add `BLOCKER_TOKEN` as an environment variable in the stack instead.

**3.** Save this as `compose.yaml` (or grab [`telltale-compose.yaml`](telltale-compose.yaml)) and set `BLOCKER_URL` to the address you open to manage TelltaleDNS. Then `docker compose up -d`, and open port 4693. The [main compose](../../README.md#quick-start) works too, on port 4653: uncomment `BLOCKER_TOKEN` and delete the `BLOCKER_PASSWORD` line.

```yaml
services:
  ph-intercept:
    image: ghcr.io/m00grin/ph-intercept:latest
    hostname: ph-intercept
    container_name: ph-intercept
    restart: unless-stopped
    deploy:
      resources:
        limits:
          memory: 128m
          cpus: "1"
          pids: 20
    environment:
      # TelltaleDNS's web address (not DNS port 53), like "http://192.168.1.2:8053"
      BLOCKER_URL: "http://CHANGE.ME:8053"
      # An API token with the write scope (TelltaleDNS: Settings, API tokens), from .env
      BLOCKER_TOKEN: ${BLOCKER_TOKEN}
      # Where ESC goes, like your dashboard. Blank turns ESC off.
      RETURN_URL: ""
      # Default background (viewers can switch in the menu): starfield, nebula, outrun, or dark
      BG_MODE: starfield
      # Starfield sky: summer_triangle, orion, scorpius, or southern_cross
      SKY_PRESET: summer_triangle
      # Custom background: an image URL, or /bg/your-file.jpg from the bg folder
      BG_IMAGE: ""
      # "false" if TelltaleDNS uses HTTPS with a self-signed certificate
      BLOCKER_VERIFY_SSL: "true"
      # Every other setting, and 2-player mode: see Configuration in the README
    volumes:
      - ./bg:/app/static/bg
      - data:/app/data
    cap_drop:
      - ALL
    security_opt:
      - "no-new-privileges:true"
    read_only: true
    # The image's own healthcheck, repeated because Podman ignores it
    healthcheck:
      test: ["CMD", "wget", "--spider", "-q", "-T", "2", "http://127.0.0.1:4653/api/2p/status"]
      interval: 30s
      timeout: 3s
      start_period: 20s
      retries: 3
    logging:
      driver: "json-file"
      options:
        max-size: "10m"
        max-file: "3"
    ports:
      # Change the left side if 4693 is taken
      - "4693:4653"

volumes:
  data:
```

**Pausing.** TelltaleDNS pauses always end, so the HUD offers 1 minute up to 1 day and no "until I turn it back on". A pause for one group of devices doesn't count: the HUD shows blocking as off only when it's paused for everyone.

**Lists.** The HUD's list total adds up your enabled block lists (allow lists aren't counted), and the arrow refreshes every enabled list.

**Scans** name the list and the kind of rule that matched (a pattern, a rule option, or the CNAME target), and look back 7 days.

**Devices** show by the name TelltaleDNS knows them by, or their IP. `HIDE_CLIENT` hides both.

To keep the token out of the compose, use a Docker secret and `BLOCKER_TOKEN_FILE`, as in [Optional settings](../../README.md#optional). In [2-player mode](../two-player.md), a TelltaleDNS on player 2's side takes its own token in `BLOCKER2_TOKEN`.

---

[Back to the README](../../README.md) · [All docs](../README.md)
