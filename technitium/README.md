# ph-intercept - Technitium DNS

A live arcade dashboard for your Technitium DNS Server. It runs as a standalone Docker container next to Technitium, streams the DNS queries your network is resolving, and renders them as pixel-art ships: blocked queries are shot down, allowed ones fly through. Toggle blocking, set timed disables, force a block-list update, and switch ships from the HUD.

ph-intercept uses one compose for every ad-blocker it supports. This page is that compose with the Technitium lines filled in, plus what's specific to Technitium. Everything else is in the [main README](../README.md).

This guide assumes Technitium is already serving DNS for your network, with your router or clients pointed at it so real queries are flowing. ph-intercept only reads from the Technitium HTTP API; it does not touch your DNS configuration. No traffic through Technitium means an empty screen, which is expected.

---

## What you need first

ph-intercept reads two things from Technitium: the dashboard stats (built in, nothing to do) and the live query log. Technitium serves its query log through a **DNS app** rather than a built-in endpoint, so there is one setup step and one credential to create.

**1. Install the query-log app.** In the Technitium console, go to **Apps -> App Store** and install **Query Logs (Sqlite)**. Despite the name there is no database to run: SQLite is embedded, so the app just writes to a file inside Technitium. This is the standard, zero-dependency choice. Technitium also offers MySQL, PostgreSQL, and SQL Server variants; those come with logging off and a different class, so turn logging on in the app's config and set `TECHNITIUM_QUERY_LOG_APP` and `TECHNITIUM_QUERY_LOG_CLASS` to match (for example `Query Logs (MySQL)` and `QueryLogsMySql.App`).

**2. Create a login for ph-intercept.** In the console, go to **Administration -> Sessions -> Create Token** and copy the token. Make it for an admin account: ph-intercept reads the dashboard, settings, and logs, and changes blocking. (A username and password works too, but a token is cleaner and never expires from inactivity.)

That is the entire Technitium-side setup. If the query-log app is missing, the HUD still works (stats and the blocking toggle) but no ships spawn. If you installed the app under a custom name, set `TECHNITIUM_QUERY_LOG_APP` / `TECHNITIUM_QUERY_LOG_CLASS` to match; the defaults are `Query Logs (Sqlite)` and `QueryLogsSqlite.App`.

---

## Quick Start

**1.** Put the token from the step above into your environment:

- **CLI users:** Create a `.env` file in the same directory as your `compose.yaml`:

  ```env
  BLOCKER_TOKEN=your_api_token
  ```

- **Portainer users:** Skip the `.env` file. Add `BLOCKER_TOKEN` as an environment variable directly in the Portainer stack config.

**2.** Create a `compose.yaml` (copy the example below or grab [`compose.yaml`](compose.yaml) from the repo) and set `BLOCKER_URL` to your Technitium web-console address:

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
      # The Technitium web console address, like "http://192.168.1.2:5380"
      # Technitium needs its "Query Logs (Sqlite)" app installed.
      BLOCKER_URL: "http://CHANGE.ME:5380"
      # An API token (Administration > Sessions > Create Token), or a username and password
      BLOCKER_TOKEN: ${BLOCKER_TOKEN}
      # BLOCKER_USERNAME: "admin"
      # BLOCKER_PASSWORD: ${BLOCKER_PASSWORD}
      # Where ESC goes, like your dashboard. Blank turns ESC off.
      RETURN_URL: ""
      # Default background (viewers can switch in the menu): starfield, nebula, outrun, or dark
      BG_MODE: starfield
      # Starfield sky: summer_triangle, orion, scorpius, or southern_cross
      SKY_PRESET: summer_triangle
      # Custom background: an image URL, or /bg/your-file.jpg from the bg folder
      BG_IMAGE: ""
      # "false" if Technitium uses HTTPS with a self-signed certificate
      BLOCKER_VERIFY_SSL: "true"
      # Every other setting, and 2-player mode: see Configuration in the main README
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
      # Change the left side if 4673 is taken
      - "4673:4653"

volumes:
  data:
```

**3.** Start the container:

```bash
docker compose up -d
```

Open `http://your-host:4673`.

---

## Technitium DNS notes

- **Version:** Technitium DNS Server 13 or newer is tested against real servers every release. 11 and 12 had their stats and controls checked once, in 1.5.
- **Login:** set `BLOCKER_TOKEN`, or `BLOCKER_USERNAME` and `BLOCKER_PASSWORD` not both. If the account uses two-factor codes, use a token: a code set in `TECHNITIUM_TOTP` goes stale within a minute, and later logins fail.
- **Blocked, cached, or upstream:** Technitium tags each answer with a response type. `Blocked`, `UpstreamBlocked`, `UpstreamBlockedCached`, and `Dropped` become enemies the ship destroys, `Cached` a fast friendly, and everything else an upstream friendly.
- **HUD:** **STATS** shows **no error** (Technitium's own dashboard count) in place of allowed, except in a 2-player pair with a different ad-blocker, where both sides show allowed. **BLOCK LIST** (in place of GRAVITY) shows the number of blocked zones (from block lists plus your own blocked zones), and its arrow forces a block-list update. The timed-disable menu offers 1, 5, and 30 min and 1 hr (from Technitium's own choices), plus a full disable. The settings link opens the Technitium web console.
- **2-player:** the second side can be another Technitium (with its own Query Logs app) or any other supported ad-blocker. See [Local 2-Player Mode](../docs/two-player.md).
- **Settings from before 1.6** (`PROVIDER: technitium`, `TECHNITIUM_URL`, `TECHNITIUM_TOKEN`, `TECHNITIUM_USER`, `TECHNITIUM_PASSWORD`) still work exactly as before. See [Older settings](../README.md#older-settings).

Configuration, troubleshooting, and privacy: see the [main README](../README.md#configuration).
