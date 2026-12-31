# Local 2-player mode

Two ad-blockers can run side by side in split-screen, and they don't have to be the same kind: a Pi-hole on the left and an AdGuard Home on the right works. Player 1's ship occupies the left half of the canvas, Player 2's ship the right. Each side streams its own events, stats, and controls.

Add the second server to your `compose.yaml` environment block, with the same settings as the first under `BLOCKER2_`:

```yaml
BLOCKER2_URL: "http://192.168.1.3"
BLOCKER2_PASSWORD: ${BLOCKER2_PASSWORD}
```

And add the password to your `.env` file:

```env
BLOCKER2_PASSWORD=your_second_password
```

The other `BLOCKER2_*` settings work like their player 1 versions: an AdGuard Home on player 2's side also needs `BLOCKER2_USERNAME`, a Technitium can use `BLOCKER2_TOKEN` instead of the password, and a TelltaleDNS takes its API token in `BLOCKER2_TOKEN`. A Blocky on player 2's side needs no password; point `BLOCKER2_URL` at its HTTP port (like `http://192.168.1.3:4000`) and mount its log folder at `/blocky2-logs`, for example `- /path/to/blocky2/logs:/blocky2-logs:ro`. With `BLOCKER2_URL` set, **2-player mode** shows up in the settings menu, under **Settings → Players**; turning it on checks that player 2's server answers and its login (or Blocky's log folder) works. On/off state is saved to the `data` volume, so it survives container restarts. Without a writable `/app/data`, as in the CasaOS app and new installs from the Unraid template, the choice lasts until the next restart. With `READ_ONLY` on, only a browser unlocked with `ADMIN_KEY` can switch 2-player mode on or off.

> **Already using `PIHOLE2_URL`, `ADGUARD2_URL`, or `TECHNITIUM2_URL`?** Those keep working as before, pairing with a second server of the same kind. To pair a different kind with your existing setup, replace that line with `BLOCKER2_URL` (an older `*2_URL` wins if both are set, unless `BLOCKER2_TYPE` is set too); your player 1 settings stay as they are.

---

[Back to the README](../README.md) · [All docs](README.md)
