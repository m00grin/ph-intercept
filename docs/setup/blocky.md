# Blocky setup

> **Same machine only, for now.** Blocky has no API for recent queries, so ph-intercept reads the CSV query log Blocky writes, through a read-only mount, so it must run on Blocky's machine (or reach its log folder over a network share). Otherwise stats and controls still work, but no ships appear, and the log says it found no log files.

Blocking control and stats use Blocky's REST API, which has no login.

**1.** In Blocky's `config.yml`, turn on the CSV log and stats (and keep its HTTP port on), then restart Blocky:

```yaml
ports:
  http: 4000
queryLog:
  type: csv          # not csv-client
  target: /logs
statistics:
  enable: true       # optional: query counts and denylist size in the HUD
```

**2.** Give Blocky a host folder for that log, for example `- ./blocky-logs:/logs` in Blocky's compose.

**3.** In the ph-intercept [compose](../../README.md#quick-start), set `BLOCKER_URL` to Blocky's HTTP port (not DNS port 53), drop the `BLOCKER_PASSWORD` line, and uncomment the Blocky volume, pointing it at the same host folder: `- ./blocky-logs:/blocky-logs:ro`. ph-intercept needs to run on the same host as Blocky, or see that folder over a network share.

| Variable | Default | Description |
|----------|---------|-------------|
| `BLOCKY_LOG_DIR` | `/blocky-logs` | Where the query log folder is mounted in the container. |
| `BLOCKY2_LOG_DIR` | `/blocky2-logs` | The same for a Blocky on player 2's side in [2-player mode](../two-player.md). |

Blocky has no dashboard of its own, but its HTTP port serves a small page with its API documentation and version, and the settings-menu link opens it. `BLOCKER_DASHBOARD` can point the link somewhere else, for example a Grafana dashboard.

If Blocky's `log.privacy` is on, domains arrive starred out and ph-intercept shows them that way.

---

[Back to the README](../../README.md) · [All docs](../README.md)
