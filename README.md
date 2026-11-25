# ph-intercept

<a href="https://github.com/m00grin/ph-intercept/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/m00grin/ph-intercept?style=for-the-badge&label=release&color=3b74ff&logo=github&logoColor=fff"></a>
<a href="https://github.com/m00grin/ph-intercept/actions/workflows/publish.yml"><img alt="Build status" src="https://img.shields.io/github/actions/workflow/status/m00grin/ph-intercept/publish.yml?style=for-the-badge&label=build&logo=githubactions&logoColor=fff"></a>
<a href="https://github.com/m00grin/ph-intercept/actions/workflows/codeql.yml"><img alt="CodeQL status" src="https://img.shields.io/github/actions/workflow/status/m00grin/ph-intercept/codeql.yml?style=for-the-badge&label=CodeQL&logo=github&logoColor=fff"></a>
<a href="https://www.bestpractices.dev/projects/16750"><img alt="OpenSSF Best Practices" src="https://img.shields.io/cii/level/16750?style=for-the-badge&label=OpenSSF%20Best%20Practices&logo=linuxfoundation&logoColor=fff"></a>

A visualizer and dashboard for Pi-hole v6, AdGuard Home, Technitium DNS, and Blocky that runs as a single container on Docker, Podman, or any other OCI runtime. It streams live DNS queries from your server and renders them as pixel-art friendlies and enemies. Blocked queries are destroyed by the ship, allowed queries fly through. Toggle blocking, set timed disables, update block lists, and switch ships from the HUD.

Designed to be dropped in alongside an existing DNS setup with no extra dependencies. Two ad-blockers, even different kinds, can run side by side in [local 2-player split-screen](#local-2-player-mode).

Try the [live demo](https://ph-intercept.com/demo/) in your browser first, no install needed.

<img alt="ph-intercept shooting down blocked DNS queries live" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/demo.gif" />

| Starfield | Nebula | Outrun |
|:---:|:---:|:---:|
| <img alt="Starfield background" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/screenshot-starfield.png" /> | <img alt="Nebula background" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/screenshot-nebula.png" /> | <img alt="Outrun background" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/screenshot-outrun.png" /> |

---

> **One compose for every ad-blocker.** Pi-hole, AdGuard Home, Technitium DNS, and Blocky all use the compose below. ph-intercept works out which one you run. A few servers need one extra step: see [Your ad-blocker](#your-ad-blocker).

## Quick Start

**1.** Have your ad-blocker's address and login ready (see [Your ad-blocker](#your-ad-blocker) for what each one needs):

- **Pi-hole:** an **app password** (not your web login password), from **Settings → Web interface / API → Configure app password**.
- **AdGuard Home:** your username and password.
- **Technitium DNS:** an API token (**Administration → Sessions → Create Token**), or your username and password.
- **Blocky:** no login. It needs its query log shared instead: see [Blocky setup](#blocky-setup).

- **CLI users:** Create a `.env` file in the same directory as your `compose.yaml`:

  ```env
  BLOCKER_PASSWORD=your_password
  ```

- **Portainer users:** Skip the `.env` file. Add `BLOCKER_PASSWORD` as an environment variable directly in the Portainer stack config.

**2.** Create a `compose.yaml` (copy the example below or grab [`compose.yaml`](compose.yaml) from the repo) and set `BLOCKER_URL` to the address you open in a browser to manage your ad-blocker. For AdGuard Home, also uncomment `BLOCKER_USERNAME`; for Technitium, `BLOCKER_USERNAME` or `BLOCKER_TOKEN`:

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
      # The address you open to manage your ad-blocker: Pi-hole v6, AdGuard Home, Technitium, or Blocky
      BLOCKER_URL: "http://CHANGE.ME"
      # Pi-hole: an app password. AdGuard Home or Technitium: your login password. Blocky: remove this line.
      BLOCKER_PASSWORD: ${BLOCKER_PASSWORD}
      # AdGuard Home and Technitium: your login username
      # BLOCKER_USERNAME: "admin"
      # Technitium: an API token instead of a username and password
      # BLOCKER_TOKEN: ${BLOCKER_TOKEN}
      # Where ESC goes, like your dashboard. Blank turns ESC off.
      RETURN_URL: ""
      # Default background (viewers can switch in the menu): starfield, nebula, outrun, or dark
      BG_MODE: starfield
      # Starfield sky: summer_triangle, orion, scorpius, or southern_cross
      SKY_PRESET: summer_triangle
      # Custom background: an image URL, or /bg/your-file.jpg from the bg folder
      BG_IMAGE: ""
      # "false" if your ad-blocker uses HTTPS with a self-signed certificate
      BLOCKER_VERIFY_SSL: "true"
      # Every other setting, and 2-player mode: see Configuration in the README
    volumes:
      - ./bg:/app/static/bg
      - data:/app/data
      # Blocky only: the folder Blocky writes its CSV query log to
      # - /path/to/blocky/logs:/blocky-logs:ro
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
      # Change the left side if 4653 is taken
      - "4653:4653"

volumes:
  data:
```

**3.** Start the container:

```bash
docker compose up -d
```

On Podman, `podman compose up -d` runs the same file; see [Podman](#podman) for starting it at boot.

Open `http://your-host:4653`.

---

## Image Tags

| Tag | What it is |
|-----|------------|
| `:latest` | Latest stable release. |
| `:X.Y.Z` | Pinned release (e.g. `1.6.0`). |
| `:develop` | GHCR only. Built automatically on every push to the `develop` branch. May be unstable. Good for trying out what I'm working on. |

---

## Other Ways to Get It

### Registries

GitHub is where the work happens and where every image is built. Each release is published, unchanged, to every registry below, so the digest is identical everywhere. Pull from whichever you prefer.

| Registry | Image | Notes |
|----------|-------|-------|
| GitHub (GHCR) | `ghcr.io/m00grin/ph-intercept` | Home. Also carries `:develop`. |
| [Docker Hub](https://hub.docker.com/r/m00grin/ph-intercept) | `docker.io/m00grin/ph-intercept` | Release tags. |
| [Codeberg](https://codeberg.org/m00grin/-/packages/container/ph-intercept) | `codeberg.org/m00grin/ph-intercept` | `:latest` and the last few releases. |
| [GitLab](https://gitlab.com/m00grin/ph-intercept/container_registry) | `registry.gitlab.com/m00grin/ph-intercept` | Release tags. |
| [Quay](https://quay.io/repository/m00grin/ph-intercept) | `quay.io/m00grin/ph-intercept` | Release tags. |

Use the tags from [Image Tags](#image-tags).

### Podman

Works rootless. The [Quick Start](#quick-start) compose runs unchanged with `podman compose up -d`. Podman has no daemon, so to bring it back after a reboot, also run `systemctl --user enable podman-restart.service`. If `podman compose` hands off to Docker Compose, Podman 6.2.0 reports the healthcheck as unhealthy even when the app is fine ([podman#30245](https://github.com/podman-container-tools/podman/issues/30245), fixed for the next release); podman-compose and Quadlet aren't affected.

To run it as a systemd service instead, with a healthcheck, use Quadlet. Store the password as a Podman secret:

```bash
read -rsp 'Password: ' pw; printf '%s' "$pw" | podman secret create ph-intercept-password -; unset pw
```

Save this as `~/.config/containers/systemd/ph-intercept.container`, with `BLOCKER_URL` set as in the Quick Start:

```ini
[Container]
Image=quay.io/m00grin/ph-intercept:latest
ContainerName=ph-intercept
PublishPort=4653:4653
Environment=BLOCKER_URL=http://CHANGE.ME
Secret=ph-intercept-password,type=mount,target=/run/ph-intercept/password
Environment=BLOCKER_PASSWORD_FILE=/run/ph-intercept/password
Volume=ph-intercept-data:/app/data
ReadOnly=true
DropCapability=all
NoNewPrivileges=true
PidsLimit=20
PodmanArgs=--memory=128m --cpus=1
HealthCmd=wget --spider -q -T 2 http://127.0.0.1:4653/api/2p/status
HealthInterval=30s
HealthTimeout=3s
HealthStartPeriod=20s
HealthRetries=3

[Service]
Restart=always
TimeoutStartSec=900

[Install]
WantedBy=default.target
```

Then `systemctl --user daemon-reload && systemctl --user start ph-intercept`. On a server nobody logs in to, run `loginctl enable-linger` once so either way starts at boot.

### Kubernetes

[kubernetes/ph-intercept.yaml](kubernetes/ph-intercept.yaml) is one plain manifest: a Namespace, a Deployment, a ClusterIP Service on port 4653, and a small volume for 2-player state. It passes the `restricted` Pod Security Standard, which its namespace enforces, and keeps the compose file's hardening and limits. The password is read from a Secret as a file, never from an environment variable. Tested on Kubernetes 1.37 with kind and k3s.

Download it, set `BLOCKER_URL`, then:

```bash
kubectl create namespace ph-intercept --save-config
read -rsp 'Password: ' pw; printf '%s' "$pw" | kubectl -n ph-intercept create secret generic ph-intercept --from-file=BLOCKER_PASSWORD=/dev/stdin; unset pw
kubectl apply -f ph-intercept.yaml
```

- **Reaching it:** `kubectl -n ph-intercept port-forward svc/ph-intercept 4653`, or put an Ingress or Gateway in front, or make the Service `type: LoadBalancer`. The live event stream tells proxies not to buffer it, and works through Traefik as is.
- **More settings:** add them to `env` the same way. Each secret is another key in the same Secret plus a `_FILE` entry, such as `BLOCKER2_PASSWORD_FILE` set to `/run/secrets/ph-intercept/BLOCKER2_PASSWORD`.
- **Blocky:** it has no login, so skip the Secret and delete the `BLOCKER_PASSWORD_FILE` entry. Mount the folder Blocky writes its CSV query log to at `/blocky-logs`, read-only. A folder on the node (`hostPath`) is only allowed at the `privileged` Pod Security level, so set the namespace's `pod-security.kubernetes.io/enforce` label to `privileged` for it.
- **Kustomize or Argo CD:** the image is pinned to a release, so use the folder at that release's tag as a base:

  ```yaml
  resources:
    - https://github.com/m00grin/ph-intercept//kubernetes?ref=v1.6.0
  patches:
    - target: {kind: Deployment, name: ph-intercept}
      patch: |
        - op: replace
          path: /spec/template/spec/containers/0/env/0/value
          value: http://192.168.1.2
  ```

- **User namespaces:** on Kubernetes 1.36 or newer, with Linux 6.3 or newer and containerd 2.0 or newer, add `hostUsers: false` to the pod spec so the container's user maps to an unprivileged one on the node. It isn't on by default because pods won't start on nodes without that support, or with NFS volumes.
- **Process limit:** Kubernetes has no per-pod setting for the compose file's 20-process cap; your cluster sets it for every pod (`podPidsLimit` in the kubelet config).

### Other platforms

- **TrueNAS 25.10:** **Apps → Discover → ⋮ → Install via YAML**. Paste the [Quick Start](#quick-start) compose with your `BLOCKER_URL`, and replace `${BLOCKER_PASSWORD}` with the password itself, since there is no `.env` file.
- **Proxmox VE 9.1 or newer:** in the host's shell, as root. The first line is the same as **Pull from OCI Registry** on a storage's **CT Templates**. Pick a free container ID (120 here), use your own storage names if they aren't `local` and `local-lvm`, and set `BLOCKER_URL` as in the Quick Start:

  ```bash
  pvesh create /nodes/$(hostname)/storage/local/oci-registry-pull --reference ghcr.io/m00grin/ph-intercept:latest
  install -d -o 101000 -g 101000 -m 0500 /srv/ph-intercept
  read -rsp 'Password: ' pw; printf '%s' "$pw" | install -o 101000 -g 101000 -m 0400 /dev/stdin /srv/ph-intercept/password; unset pw
  pct create 120 local:vztmpl/ph-intercept_latest.tar --hostname ph-intercept --unprivileged 1 \
    --memory 128 --swap 0 --cores 1 --cpulimit 1 --net0 name=eth0,bridge=vmbr0,ip=dhcp \
    --rootfs local-lvm:1 --mp0 local-lvm:1,mp=/app/data --mp1 /srv/ph-intercept,mp=/mnt,ro=1
  cat >> /etc/pve/lxc/120.conf <<'EOF'
  lxc.environment.runtime: BLOCKER_URL=http://CHANGE.ME
  lxc.environment.runtime: BLOCKER_PASSWORD_FILE=/mnt/password
  lxc.cgroup2.pids.max: 20
  lxc.cap.keep: none
  EOF
  pct start 120
  ```

  It gets its own IP from DHCP, on port 4653. This keeps the compose file's limits, drops every capability, saves 2-player state on its own volume, and reads the password from a file, so it stays out of the container's config. Its root can't be read-only, because Proxmox writes the network settings into it on every start, and Proxmox's config refuses `lxc.no_new_privs`; the image has no setuid programs, so with no capabilities there is nothing for it to gain. Blocky has no login: skip the two password lines, `--mp1`, and `BLOCKER_PASSWORD_FILE`. Proxmox calls these containers a tech preview; Docker or Podman in a VM or LXC works too.
- **Incus 6.3 or newer:** this keeps the compose file's hardening and limits, saves 2-player state on a storage volume, and reads the password from a file, so it stays out of `incus config show`. Set `BLOCKER_URL` as in the Quick Start:

  ```bash
  incus remote add quay https://quay.io --protocol=oci
  incus storage volume create default ph-intercept-data initial.uid=1000 initial.gid=1000 initial.mode=0700
  sudo install -d -o 1000 -g 1000 -m 0500 /srv/ph-intercept
  read -rsp 'Password: ' pw; printf '%s' "$pw" | sudo install -o 1000 -g 1000 -m 0400 /dev/stdin /srv/ph-intercept/password; unset pw
  incus create quay:m00grin/ph-intercept:latest ph-intercept \
    -c environment.BLOCKER_URL=http://CHANGE.ME -c environment.BLOCKER_PASSWORD_FILE=/mnt/password \
    -c limits.memory=128MiB -c limits.cpu=1 -c limits.processes=20 \
    -c raw.lxc="$(printf 'lxc.cap.keep = none\nlxc.no_new_privs = 1')"
  incus config device add ph-intercept data disk pool=default source=ph-intercept-data path=/app/data
  incus config device add ph-intercept secrets disk source=/srv/ph-intercept path=/mnt readonly=true shift=true
  incus start ph-intercept
  # After the first start, which writes a few files, make the root read-only:
  incus stop ph-intercept
  incus config set ph-intercept raw.lxc="$(printf 'lxc.rootfs.options = idmap=container,ro\nlxc.cap.keep = none\nlxc.no_new_privs = 1')"
  incus start ph-intercept
  ```

  It gets its own IP, on port 4653; to use the host's port instead, add `incus config device add ph-intercept web proxy listen=tcp:0.0.0.0:4653 connect=tcp:127.0.0.1:4653`. Blocky has no login: skip the two password lines, `BLOCKER_PASSWORD_FILE`, and the `secrets` device. Restricted Incus projects refuse `raw.lxc`; there, leave it out.
- **NixOS 26.05:** add this to your configuration. Point the second volume at a password file owned by UID 1000 with mode 0400, such as one from sops-nix or agenix. Don't put the password in `environment`, which ends up in the Nix store. Podman ignores the image's healthcheck, so it is repeated here, and `sdnotify = "healthy"` makes the service count as started once it passes.

  ```nix
  virtualisation.oci-containers.containers.ph-intercept = {
    image = "ghcr.io/m00grin/ph-intercept:1.6.0";
    ports = [ "4653:4653" ];
    environment = {
      BLOCKER_URL = "http://CHANGE.ME";
      BLOCKER_PASSWORD_FILE = "/run/secrets/ph-intercept/password";
    };
    volumes = [
      "ph-intercept-data:/app/data"
      "/run/secrets/ph-intercept-password:/run/secrets/ph-intercept/password:ro"
    ];
    podman.sdnotify = "healthy";
    extraOptions = [
      "--read-only"
      "--cap-drop=all"
      "--security-opt=no-new-privileges"
      "--memory=128m"
      "--cpus=1"
      "--pids-limit=20"
      "--health-cmd=wget --spider -q -T 2 http://127.0.0.1:4653/api/2p/status"
      "--health-interval=30s"
      "--health-timeout=3s"
      "--health-start-period=20s"
      "--health-retries=3"
    ];
  };
  ```

### Build from source

Prefer to build it yourself? Clone a release tag, check that I signed it, and build. The image builds natively for whatever architecture your machine is, with no buildx needed.

```bash
git clone https://github.com/m00grin/ph-intercept.git && cd ph-intercept
tag=$(git tag -l 'v*' --sort=-v:refname | head -n1) && git checkout -q "$tag"

echo '* ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMdnYVfo4t2Ag1LkmaQ5nKiN66g23hyHHfWRlsaV93tZ' > .git/allowed_signers
git -c gpg.ssh.allowedSignersFile=.git/allowed_signers tag -v "$tag"

docker build -t ph-intercept .
```

`tag -v` should report a good signature with key `SHA256:34Xm5zcAM5p/n6QZD3nJ7p/bbzp21Mh3/e8sHkGk+co`. The second line checks out the newest release. To build a specific one, use `tag=v1.6.0 && git checkout -q "$tag"` instead.

On Podman, use `podman build --format docker -t ph-intercept .` to keep the image's healthcheck.

Then use the [Quick Start](#quick-start) compose file, replacing its `image:` line with `image: ph-intercept`. Compose uses the image you just built, so there is nothing to pull. Then run `docker compose up -d` (or `podman compose up -d`).

---

## Entities

Each DNS query spawns an entity. Tier scales with how many times that domain has queried while the entity is still on screen:

**Allowed queries:** friendly ships crossing the screen; cached answers fly faster.

<img width="800" alt="Friendly ships for allowed queries, including a heavy transport and a capital ship" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/friendlies.png" />

| Tier | Condition | Shape | Color |
|------|-----------|-------|-------|
| 1 | First query | Rounded shuttle · Delta wing · X-wing | Green · Blue · Lime |
| 2 | Queried again while on screen | Heavy transport | Cyan |
| 3+ | Three or more queries while on screen | Capital ship | Gold |

**Blocked queries:** enemies the ship targets and destroys. A domain blocked again while on screen mutates to the next tier.

<img width="800" alt="Targeted enemies for blocked queries: crab (tier 1), heavy drone (tier 2), boss (tier 3)" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/enemies.png" />

| Tier | Condition | Shape | Color |
|------|-----------|-------|-------|
| 1 | First block | Crab invader · Squid | Red |
| 2 | Blocked twice | Heavy drone | Orange |
| 3+ | Three or more | Boss | Purple |

Ship weapon color tracks tier: green for tier 1, cyan for tier 2, gold for tier 3+.

---

## Scanning a ship

Click or tap any ship to scan it: a reticle locks on, and a panel shows what your ad-blocker knows about its domain.

- **Activity:** how often it was queried and over what window, the share blocked, when it was last seen, and, for answered queries, the upstream server, reply time, and CNAME.
- **Devices:** which devices asked.
- **Blocked by / Allowed by:** matching lists and your own rules, including blocks through a CNAME.

Technitium doesn't report which block list matched; Blocky reports its denylist group and searches the newest 4 MB of its log. In 2-player mode the panel names the ship's ad-blocker. Scans only read. Close one with the ×, Esc, or a click elsewhere.

---

## The ship

The ship targets and destroys blocked entities autonomously. At five on-screen threats a support drone launches and flanks; at ten a second drone deploys. Drones are recalled when the threat count drops.

Seven ships are selectable from the HUD: **Protector** (NSEA Protector, default), **Falcon** (Millennium Falcon), **Swordfish** (Swordfish II), **Enterprise** (NCC-1701), **Serenity** (Firefly), **Normandy** (Mass Effect), and **PES** (Planet Express Ship). Switching ships triggers a warp-out/warp-in transition that pushes nearby entities aside.

<img width="388" alt="Ship selector" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/ships.png" />

---

## The HUD

A strip across the bottom, divided into four panels:

**INTERCEPT:** blocking status and toggle. Click for timed disables (your ad-blocker's own choices) or a full disable. A timed disable shows a countdown that survives navigation and syncs if blocking changes elsewhere.

**STATS:** total queries, blocked, allowed, and block percentage. Technitium says **no error** for allowed.

**Lists:** block list size, named the way your ad-blocker names it: GRAVITY (Pi-hole), BLOCKLIST (AdGuard Home), BLOCK LIST (Technitium), or DENYLIST (Blocky). A mixed pair reads LISTS. The arrow triggers a list update and confirms when done.

**SHIPS:** active ship name. Click to open the ship selector.

<img width="100%" alt="HUD strip: intercept, stats, gravity, ship" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/hud.png" />

A hamburger button at the left edge of the HUD opens the **Settings** panel, which includes:

- **Friendlies**, **Client**, **Domain**: show or hide friendlies and the client and domain labels
- **CRT filter**: a scanline overlay
- **Auto-hide**: slides the HUD away until you hover it
- **Background**: switch style and sky region live
- **Pi-hole** (or your ad-blocker's name): opens its web interface, one per player

Display settings are saved in your browser.

---

## The background

Four modes are available via `BG_MODE`:

**`starfield` (default):** A real section of the night sky from a star catalog (~12,200 stars to magnitude 6.8, color-coded by spectral type), each at its true position. `SKY_PRESET` picks the region.

<img width="800" alt="Starfield background (Orion preset)" src="https://raw.githubusercontent.com/m00grin/ph-intercept/main/docs/starfield.png" />

Star data is from the **HYG Database** by David Nash ([astronexus.com](https://astronexus.com)), combining Hipparcos (ESA) and the Yale Bright Star Catalogue, and is licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).

**Planets:** Mars, Jupiter, Saturn (with ring), and the Moon are computed from real orbital elements and appear at their actual sky positions, updated hourly.

**Transients:** occasional satellite passes and meteors, including the ISS.

**`nebula`:** A procedurally generated nebula: color lobes, dust lanes, and a synthetic star layer, GPU-rendered.

**`outrun`:** A retro synthwave scene: a banded sun setting over a scrolling neon grid under the stars. Pairs well with the CRT filter.

**`dark`:** Plain black, with no rendering overhead.

**`BG_IMAGE`:** A custom image (URL or a `/bg/your-file.jpg` mounted into the container).

These settings are the **default**. Anyone can switch live from **Background** in the settings menu (sky presets too, and **CUSTOM** when `BG_IMAGE` is set); the choice is saved per browser and changes no one else's.

**Portainer:** drop image files into `/data/compose/<stack-id>/bg/` on the Portainer host (where the `./bg` bind mount resolves).

---

## Configuration

All configuration is via environment variables in `compose.yaml`.

> **Upgrading?** Your compose keeps working: every earlier setting (`PIHOLE_URL`, `PROVIDER`, and the rest) is still read, and wins over its new name. [Older settings](#older-settings) maps old to new.

### Required

| Variable | Description |
|----------|-------------|
| `BLOCKER_URL` | The address you open in a browser to manage your ad-blocker, e.g. `http://192.168.1.2`. A pasted `/admin` or `/api` on the end is fine. |
| `BLOCKER_PASSWORD` | Pi-hole: app password. AdGuard Home or Technitium: login password. Not used by Blocky. CLI: set in a `.env` file. Portainer: add as an environment variable in the stack. |

### Optional

| Variable | Default | Description |
|----------|---------|-------------|
| `BLOCKER_USERNAME` | `""` | AdGuard Home or Technitium login username. |
| `BLOCKER_TOKEN` | `""` | Technitium API token, instead of a username and password. |
| `BLOCKER_TYPE` | _(detected)_ | `pihole`, `adguard`, `technitium`, or `blocky`. Leave it out to detect the server at startup. If set and the server is something else, that side doesn't start and the log says why. |
| `BLOCKER_VERIFY_SSL` | `true` | Set to `false` if your ad-blocker uses HTTPS with a self-signed certificate. |
| `BLOCKER_DASHBOARD` | _(derived)_ | Link for the settings menu. Defaults to the server's own web interface. |
| `RETURN_URL` | `""` | URL that ESC navigates to. Accepts `http://`, `https://`, protocol-relative (`//`), relative paths, and custom app schemes. Leave blank to disable ESC. |
| `BG_MODE` | `starfield` | Default background: `starfield` · `nebula` · `outrun` · `dark`. Switchable live in-app. |
| `SKY_PRESET` | `summer_triangle` | Default sky region: `summer_triangle` · `orion` · `scorpius` · `southern_cross`. Switchable live in-app. |
| `BG_IMAGE` | `""` | Custom image URL or `/bg/filename.jpg`. When set, it's the default and enables the in-app `CUSTOM` option; blank leaves `CUSTOM` disabled. |
| `READ_ONLY` | `false` | Set to `true` for a wall display or a page others can open: the server refuses every request that changes something (blocking toggle, list update, 2-player mode) with HTTP 403, and the HUD disables or hides those controls. Scans are off too. Status and stats stay visible. |
| `HIDE_CLIENT` | `false` | Set to `true` to drop the client name or IP from every query before it is sent to the browser. The in-app `CLIENT` toggle is hidden, and scans show only a device count. |
| `HIDE_DOMAIN` | `false` | Set to `true` to replace every domain with an opaque token before it is sent to the browser (HMAC-SHA256 with a random key generated at each start, so tokens can't be looked up from a list of common domains). Repeat queries still group into tiers; domain labels, the letter fragments on a kill, and the in-app `DOMAIN` toggle are left out. Scans still work, minus the domain, CNAMEs, and list patterns. |
| `IGNORE_DOMAINS` | _(unset)_ | Comma-separated regex patterns. Domains that match spawn no ships, on both sides. Case-insensitive; escape literal dots (`\.local$`). Example: `.*\.local$,.*\.internal$` |
| `IGNORE_CLIENTS` | _(unset)_ | Comma-separated regex patterns, matched against the client name and IP. Queries from matching clients spawn no ships, on both sides. Case-insensitive; escape literal dots (`^192\.168\.1\.99$`). Example: `^uptime-kuma$,^10\.0\.0\.5$` |
| `BLOCKER_IGNORE_DOMAINS`, `BLOCKER_IGNORE_CLIENTS` | _(unset)_ | Same, for player 1's side only. `BLOCKER2_IGNORE_*` for player 2's. |
| `BLOCKER_PASSWORD_FILE` | _(unset)_ | Read the password from a file, for Docker secrets (`/run/secrets/...`) or any secret mounted as a file. Also `BLOCKER_TOKEN_FILE` and `BLOCKER_USERNAME_FILE`. |
| `LOG_LEVEL` | `info` | `info`: the banner, a line per player, and real events. `debug`: extra detail. `warning`: problems only. `error`: errors only. |

The startup log shows what each player found and which settings it used. It never prints a password or token.

### Older settings

The names from before 1.6 (each ad-blocker's own) still work, exactly as before. Blocky, new in 1.6, has its own names too. Use whichever you like; if both are set, the ad-blocker's own name wins.

| New | Pi-hole | AdGuard Home | Technitium | Blocky |
|-----|---------|--------------|------------|--------|
| `BLOCKER_URL` | `PIHOLE_URL` (ends in `/api`) | `ADGUARD_URL` (ends in `/control`) | `TECHNITIUM_URL` | `BLOCKY_URL` |
| `BLOCKER_USERNAME` | | `ADGUARD_USERNAME` | `TECHNITIUM_USER` | |
| `BLOCKER_PASSWORD` | `PIHOLE_PASSWORD` | `ADGUARD_PASSWORD` | `TECHNITIUM_PASSWORD` | |
| `BLOCKER_TOKEN` | | | `TECHNITIUM_TOKEN` | |
| `BLOCKER_VERIFY_SSL` | `PIHOLE_VERIFY_SSL` | `ADGUARD_VERIFY_SSL` | `TECHNITIUM_VERIFY_SSL` | `BLOCKY_VERIFY_SSL` |
| `BLOCKER_TYPE` | `PROVIDER` | `PROVIDER` | `PROVIDER` | `PROVIDER` |
| `BLOCKER_DASHBOARD` | | | | `BLOCKY_DASHBOARD` |

`BLOCKER2_*` maps to `PIHOLE2_*`, `ADGUARD2_*`, and so on. `BLOCKER2_TYPE` is new and has no older name: an older `*2_URL` on its own pairs with a second server of the same kind as player 1. The per-provider ignore lists (`PIHOLE_IGNORE_DOMAINS` and the rest) still apply to any side running that provider, together with `IGNORE_*`. Settings only one server has keep that server's name: `TECHNITIUM_TOTP`, `TECHNITIUM_QUERY_LOG_APP`, `TECHNITIUM_QUERY_LOG_CLASS`, and `BLOCKY_LOG_DIR`.

---

## Your ad-blocker

| Server | `BLOCKER_URL` | Login | Also needed |
|--------|---------------|-------|-------------|
| Pi-hole v6 | Its web address, e.g. `http://192.168.1.2` | `BLOCKER_PASSWORD`: an app password | Nothing |
| AdGuard Home | Its web address, e.g. `http://192.168.1.2:3000` | `BLOCKER_USERNAME` and `BLOCKER_PASSWORD` | Nothing |
| Technitium DNS 13+ | Its web console, e.g. `http://192.168.1.2:5380` | `BLOCKER_TOKEN`, or `BLOCKER_USERNAME` and `BLOCKER_PASSWORD` | The **Query Logs (Sqlite)** app from Technitium's App Store |
| Blocky | Its HTTP port, e.g. `http://192.168.1.2:4000` | None | Its CSV query log, shared read-only, so the same machine: see below |

More on each: [AdGuard Home](adguard/README.md) · [Technitium DNS](technitium/README.md).

## Blocky setup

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

**3.** In the ph-intercept [compose](#quick-start), set `BLOCKER_URL` to Blocky's HTTP port (not DNS port 53), drop the `BLOCKER_PASSWORD` line, and uncomment the Blocky volume, pointing it at the same host folder: `- ./blocky-logs:/blocky-logs:ro`. ph-intercept needs to run on the same host as Blocky, or see that folder over a network share.

| Variable | Default | Description |
|----------|---------|-------------|
| `BLOCKY_LOG_DIR` | `/blocky-logs` | Where the query log folder is mounted in the container. |
| `BLOCKY2_LOG_DIR` | `/blocky2-logs` | The same for a Blocky on player 2's side in [2-player mode](#local-2-player-mode). |

Blocky has no dashboard of its own, but its HTTP port serves a small page with its API documentation and version, and the settings-menu link opens it. `BLOCKER_DASHBOARD` can point the link somewhere else, for example a Grafana dashboard.

If Blocky's `log.privacy` is on, domains arrive starred out and ph-intercept shows them that way.

---

## Local 2-Player Mode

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

The other `BLOCKER2_*` settings work like their player 1 versions. A Blocky on player 2's side mounts its log folder at `/blocky2-logs`. Setting a valid `BLOCKER2_URL` is all that is required to make the mode available; turn it on from **2-player mode** in the settings menu. On/off state is saved to the `data` volume, so it survives container restarts.

> **Already using `PIHOLE2_URL`, `ADGUARD2_URL`, or `TECHNITIUM2_URL`?** Those keep working as before, pairing with a second server of the same kind. To pair a different kind with your existing setup, replace that line with `BLOCKER2_URL` (an older `*2_URL` wins if both are set); your player 1 settings stay as they are.

---

## Requirements

- One of: Pi-hole v6 (v5 is not compatible), AdGuard Home 0.107.52 or newer (1.0 included), Technitium DNS 13 or newer, or Blocky 0.28 or newer
- A container runtime: Docker with Compose, Podman, or any other OCI runtime
- Network route from the container to your ad-blocker
- **Architecture:** `linux/amd64` · `linux/arm64` · `linux/arm/v7` · `linux/arm/v6` · `linux/386` · `linux/riscv64` · `linux/ppc64le`

The container listens on port 4653. The compose file includes an optional static IP block for existing Docker networks.

Curious what everyone runs it on? I'm asking in a [quick poll](https://github.com/m00grin/ph-intercept/discussions/52) instead of collecting any data.

---

## Troubleshooting

If something's off, check the log first:

```bash
docker logs ph-intercept
```

On Podman, `podman logs ph-intercept`.

It starts with the banner and a line per player. After that, ph-intercept logs one line when a problem starts and one when it clears, so a healthy setup stays quiet. For more detail, set `LOG_LEVEL: debug` and restart (it's chatty, so set it back after).

| Log line | What to check |
|----------|---------------|
| `P1  waiting for ... to answer` | Normal on a first start while your ad-blocker boots. ph-intercept keeps checking, and logs `● detected after ...` when it answers. |
| `P1  still no answer from ... after 1 min` | The URL and port, and that the container can reach your ad-blocker over the network. ph-intercept keeps trying. |
| `P1  not started: could not tell which ad-blocker is at ...` | `BLOCKER_URL` should be the address you open in a browser to manage the server, with the web port. Or set `BLOCKER_TYPE`. |
| `P1  not started: BLOCKER_TYPE says ..., but ... answers like ...` | `BLOCKER_TYPE` doesn't match the server at `BLOCKER_URL`. Fix either, or leave `BLOCKER_TYPE` out. |
| `P1  not started: BLOCKER_URL points at port 53, the DNS port` | Use the web interface address instead. |
| `P1  not started: ... has an HTTPS certificate this container doesn't trust` | Set `BLOCKER_VERIFY_SSL` to `false` for a self-signed certificate. |
| `P1  not started: Technitium needs BLOCKER_TOKEN (an API token), or BLOCKER_USERNAME and BLOCKER_PASSWORD` | Set one of the two, not both. |
| `P1  Pi-hole: login rejected (password incorrect). Check BLOCKER_PASSWORD` | Use an app password from **Settings → Web interface / API → Configure app password**. |
| `P1  Pi-hole: login refused by rate limiting (...), retrying` | Pi-hole throttles quick repeat logins; it clears on its own in seconds. |
| `P1  AdGuard Home: login rejected (HTTP 401). Check BLOCKER_USERNAME and BLOCKER_PASSWORD` | Your AdGuard Home login. |

The same lines name `PIHOLE_URL`, `ADGUARD_PASSWORD`, and so on if you use the [older settings](#older-settings). In 2-player mode the second side logs as `P2`, pointing at the `BLOCKER2_*` settings.

The compose's `logging:` block caps the log at 30 MB, so even `debug` left on can't fill the disk.

---

## Privacy

ph-intercept only talks to your own ad-blocker(s). It never phones home, has no analytics, and collects nothing. Your display settings (ship, background, toggles) are saved in your browser's local storage and never leave it. Requests from other websites to the blocking controls are refused, so a page you visit can't toggle your ad-blocker through ph-intercept.

**Shared screens:** on a wall display or a page other people can open, `READ_ONLY` stops anyone from changing your ad-blocker, and `HIDE_CLIENT` and `HIDE_DOMAIN` keep client names and domains out of the browser. See [Optional settings](#optional).

---

## Testing

I may have gone a little overboard.

ph-intercept is developed against a suite of about 1,500 tests that I run locally before every release: about 1,400 unit and integration tests, and about 150 browser tests run in Chromium, Firefox, and WebKit. CI builds the images and scans them (CodeQL and Trivy). The suite lives on my machine for now; I'm working on bringing it into this repository with CI in a future release.

- **Ad-blockers:** every one (Pi-hole, AdGuard Home, Technitium, Blocky) on both sides of 2-player mode, run against fake servers that misbehave on purpose: wrong passwords, rate limits, timeouts, errors, HTML where JSON should be, and truncated replies. Each failure is checked against a request budget, so no failure can make ph-intercept hammer your ad-blocker, and real servers back these up: Pi-hole 2026.11, AdGuard Home 0.107 and 1.0, Technitium 11 to 15, and Blocky 0.28 to 0.37
- **Secrets:** marker values in every password, token, and secret file, then every log line (at debug, tracebacks included), API reply, and live event is searched for them
- **Hostile input:** every route and method, cross-site requests, oversized and malformed bodies, path traversal, and every setting given values nobody should set
- **Limits:** reply sizes, live connections, slow and closed tabs, a runaway query log, memory over a busy network, and many screens open at once
- **API and config:** every route, security headers, input validation, environment parsing, the `READ_ONLY`, `HIDE_CLIENT`, and `HIDE_DOMAIN` modes, and a gate that resolves every example compose from earlier releases and checks the result is unchanged
- **2-player mode:** routes, state persistence, and the races between two sides
- **Browser:** Playwright tests for page load, canvas sizing, live updates and reconnects, settings persistence, blocked storage, sprite recovery, back-forward cache, and hostile domains and messages reaching the page
- **Architectures:** the image run on emulated architectures, and on a real Raspberry Pi Zero 2 W and Raspberry Pi Zero W
- **Devices:** emulated device profiles and viewports, including Raspberry Pi touchscreens, Fire tablets, iPads, Android tablets, HiDPI displays, 4K, ultrawides, and orientation changes
- **Pixels:** a canvas baseline that hashes rendered scenes, so a drawing regression can't hide behind passing behavior tests
- **Mutation testing:** [mutmut](https://github.com/boxed/mutmut) makes deliberate small bugs in the settings, provider-detection, and provider layers and checks that a test catches each one
- **Docs and listings:** checks that the READMEs, example composes, and the Unraid template stay in step
