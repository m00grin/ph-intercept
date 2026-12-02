# Running ph-intercept on TrueNAS

Tested on TrueNAS 25.10. Go to **Apps → Discover → ⋮ → Install via YAML** and paste the [Quick Start](../../README.md#quick-start) compose with your `BLOCKER_URL`, and replace `${BLOCKER_PASSWORD}` with the password itself, since there is no `.env` file.

**Updating:** in **Apps → Installed**, select ph-intercept and click **Restart App**. TrueNAS pulls the newest image as it restarts, and 2-player state stays in its volume.

---

Other platforms: [Podman](podman.md) · [Kubernetes](kubernetes.md) · **TrueNAS** · [Proxmox VE](proxmox.md) · [Incus](incus.md) · [NixOS](nixos.md) · [Back to the README](../../README.md#other-platforms)
