# Running ph-intercept on Podman

Tested on Podman 5.4. Works rootless. The [Quick Start](../../README.md#quick-start) compose runs unchanged with `podman compose up -d`. Podman has no daemon, so nothing starts it again after a reboot. To bring it back, change `restart: unless-stopped` to `restart: always` in the compose (Podman's restart service only picks up `always` before Podman 6.0), then run `systemctl --user enable podman-restart.service` once. Or use Quadlet, below. If Docker Compose is installed too, `podman compose` hands off to it, and that needs Podman's socket: run `systemctl --user enable --now podman.socket` once.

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

**TelltaleDNS** uses an API token with the write scope instead of a password (see [TelltaleDNS setup](../setup/telltale.md)). Store the token where these steps store the password, and rename `BLOCKER_PASSWORD_FILE` to `BLOCKER_TOKEN_FILE`, keeping the same path.

**Blocky** has no login, and needs its query log instead (see [Blocky setup](../setup/blocky.md)). Skip the secret, leave out the `Secret=` and `BLOCKER_PASSWORD_FILE` lines, and add the folder Blocky writes its CSV query log to:

```ini
Volume=/path/to/blocky/logs:/blocky-logs:ro
```

**Updating:** with compose, `podman compose pull && podman compose up -d --force-recreate`. With Quadlet, `podman pull quay.io/m00grin/ph-intercept:latest && systemctl --user restart ph-intercept`. 2-player state stays in its volume.

---

Other platforms: **Podman** · [Kubernetes](kubernetes.md) · [TrueNAS](truenas.md) · [Proxmox VE](proxmox.md) · [Incus](incus.md) · [NixOS](nixos.md) · [Back to the README](../../README.md#other-platforms)
