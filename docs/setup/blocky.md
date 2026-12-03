# Blocky setup

> **Same machine only, for now.** Blocky has no API for recent queries, so ph-intercept reads the CSV query log Blocky writes, through a read-only mount, so it must run on Blocky's machine (or reach its log folder over a network share). Otherwise stats and controls still work, but no ships appear, and the log says it found no log files.

Blocking control and stats use Blocky's REST API, which has no login.

**1.** In Blocky's `config.yml`, set an HTTP port and turn on the CSV log, then restart Blocky:

```yaml
ports:
  http: 4000
queryLog:
  type: csv          # not csv-client
  target: /logs
statistics:
  enable: true       # optional, Blocky 0.32 or newer: query counts and denylist size in the HUD
```

Leave out `statistics` on Blocky 0.31 or older: it doesn't know that setting and won't start.

**2.** Give Blocky a host folder for that log, for example `- ./blocky-logs:/logs` in Blocky's compose. Blocky runs as user 100, so create the folder first and hand it over, or Blocky can't write to it: `mkdir blocky-logs && sudo chown 100 blocky-logs`.

**3.** Save this as `compose.yaml` (or grab [`blocky-compose.yaml`](blocky-compose.yaml)), set `BLOCKER_URL` to Blocky's HTTP port, and point the Blocky volume at the same host folder, such as `./blocky-logs`. Then `docker compose up -d`, and open port 4683. There's no password, so no `.env` file. The [main compose](../../README.md#quick-start) works too, on port 4653, with its Blocky lines filled in.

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
      # Blocky's HTTP port (not DNS port 53), like "http://192.168.1.2:4000"
      BLOCKER_URL: "http://CHANGE.ME:4000"
      # Where ESC goes, like your dashboard. Blank turns ESC off.
      RETURN_URL: ""
      # Default background (viewers can switch in the menu): starfield, nebula, outrun, or dark
      BG_MODE: starfield
      # Starfield sky: summer_triangle, orion, scorpius, or southern_cross
      SKY_PRESET: summer_triangle
      # Custom background: an image URL, or /bg/your-file.jpg from the bg folder
      BG_IMAGE: ""
      # "false" if Blocky uses HTTPS with a self-signed certificate
      BLOCKER_VERIFY_SSL: "true"
      # Every other setting, and 2-player mode: see Configuration in the README
    volumes:
      - ./bg:/app/static/bg
      - data:/app/data
      # The folder Blocky writes its CSV query log to
      - /path/to/blocky/logs:/blocky-logs:ro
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
      # Change the left side if 4683 is taken
      - "4683:4653"

volumes:
  data:
```

| Variable | Default | Description |
|----------|---------|-------------|
| `BLOCKY_LOG_DIR` | `/blocky-logs` | Where the query log folder is mounted in the container. |
| `BLOCKY2_LOG_DIR` | `/blocky2-logs` | The same for a Blocky on player 2's side in [2-player mode](../two-player.md). |

Blocky has no dashboard of its own, but its HTTP port serves a small page with its API documentation and version, and the settings-menu link opens it. `BLOCKER_DASHBOARD` can point the link somewhere else, for example a Grafana dashboard.

If Blocky's `log.privacy` is on, domains arrive starred out and ph-intercept shows them that way.

---

[Back to the README](../../README.md) · [All docs](../README.md)
