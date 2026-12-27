# Running ph-intercept on TrueNAS

Tested on TrueNAS 25.10. Go to **Apps → Discover → ⋮ → Install via YAML** and paste the [Quick Start](../../README.md#quick-start) compose with your `BLOCKER_URL`, and replace `${BLOCKER_PASSWORD}` with the password itself in quotes, since there is no `.env` file (write any `$` in it as `$$`). For TelltaleDNS, uncomment `BLOCKER_TOKEN` and put the API token there the same way, and delete the `BLOCKER_PASSWORD` line (see [TelltaleDNS setup](../setup/telltale.md)). For Blocky, delete that line instead and fill in the Blocky volume line (see [Blocky setup](../setup/blocky.md)), with a folder on one of your pools.

**Updating:** TrueNAS checks for newer images on its own. When it finds one, ph-intercept shows **Update** in **Apps → Installed**: click it to pull the new image and restart. **Restart App** alone keeps the image you have. 2-player state stays in its volume.

---

Other platforms: [Podman](podman.md) · [Kubernetes](kubernetes.md) · **TrueNAS** · [Proxmox VE](proxmox.md) · [Incus](incus.md) · [NixOS](nixos.md) · [Back to the README](../../README.md#other-platforms)
