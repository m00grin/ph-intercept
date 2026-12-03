# ph-intercept - AdGuard Home

A DNS dashboard that runs as a standalone Docker container alongside your AdGuard Home instance. Streams live DNS query events from the AdGuard Home API and renders them as pixel-art friendlies and enemies. Blocked queries are destroyed by the ship, allowed queries fly through. Toggle protection, set timed disables, trigger filter list updates, and switch ships from the HUD.

ph-intercept uses one compose for every ad-blocker it supports. This page is that compose with the AdGuard Home lines filled in, plus what's specific to AdGuard Home. Everything else is in the [main README](../README.md).

<img alt="ph-intercept shooting down blocked DNS queries live" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/demo.gif" />

---

## Quick Start

**1.** Have your AdGuard Home **username** and **password** ready (the ones you use to log in to the AdGuard Home web interface).

- **CLI users:** Create a `.env` file in the same directory as your `compose.yaml`:

  ```env
  BLOCKER_PASSWORD=your_adguard_password
  ```

- **Portainer users:** Skip the `.env` file. Add `BLOCKER_PASSWORD` as an environment variable directly in the Portainer stack config.

**2.** Create a `compose.yaml` (copy the example below or grab [`compose.yaml`](compose.yaml) from the repo) and set `BLOCKER_URL` and `BLOCKER_USERNAME`:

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
      # The address you open to manage AdGuard Home, like "http://192.168.1.2:3000"
      BLOCKER_URL: "http://CHANGE.ME:3000"
      # Your AdGuard Home login
      BLOCKER_USERNAME: "CHANGE.ME"
      BLOCKER_PASSWORD: ${BLOCKER_PASSWORD}
      # Where ESC goes, like your dashboard. Blank turns ESC off.
      RETURN_URL: ""
      # Default background (viewers can switch in the menu): starfield, nebula, outrun, or dark
      BG_MODE: starfield
      # Starfield sky: summer_triangle, orion, scorpius, or southern_cross
      SKY_PRESET: summer_triangle
      # Custom background: an image URL, or /bg/your-file.jpg from the bg folder
      BG_IMAGE: ""
      # "false" if AdGuard Home uses HTTPS with a self-signed certificate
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
      # Change the left side if 4663 is taken
      - "4663:4653"

volumes:
  data:
```

**3.** Start the container:

```bash
docker compose up -d
```

Open `http://your-host:4663`.

---

## AdGuard Home notes

- **Address:** `BLOCKER_URL` is the address of the AdGuard Home web interface, the one you log in at, for example `http://192.168.1.2:3000` or `http://192.168.1.2` if it runs on port 80. A pasted `/#/dashboard` on the end is fine.
- **Versions:** AdGuard Home 0.107.52 or newer, including 1.0.
- **Login:** ph-intercept logs in once and reuses the session, so it doesn't make AdGuard Home check your password on every request. After 5 wrong passwords AdGuard Home locks the login for 15 minutes; once you fix it, wait that out or restart AdGuard Home.
- **Query log:** ships come from AdGuard Home's query log, so keep it on (**Settings → General settings → Logs configuration**; it's on by default). Clients or domains you've set it to ignore won't fly.
- **HUD:** **BLOCKLIST** shows the number of rules in your blocklists, and the arrow runs **Check for updates**. The timed-disable menu offers AdGuard Home's own choices: 30 sec, 1 min, 10 min, 1 hr, and until tomorrow (here: until midnight, by your browser's clock), plus a full disable.
- **2-player:** the second side can be another AdGuard Home or any other supported ad-blocker. See [Local 2-Player Mode](../docs/two-player.md).
- **Settings from before 1.6** (`PROVIDER: adguard`, `ADGUARD_URL` ending in `/control`, `ADGUARD_USERNAME`, `ADGUARD_PASSWORD`) still work exactly as before. See [Older settings](../README.md#older-settings).

Configuration, troubleshooting, and privacy: see the [main README](../README.md#configuration).
