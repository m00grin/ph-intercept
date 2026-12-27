# Running ph-intercept on Proxmox VE

Tested on Proxmox VE 9.3; OCI containers need 9.1 or newer. Run this in the host's shell, as root. The first line is the same as **Pull from OCI Registry** on a storage's **CT Templates**. Pick a free container ID (120 here), use your own storage names if they aren't `local` and `local-lvm`, and set `BLOCKER_URL` as in the Quick Start:

```bash
pvesh create /nodes/$(hostname)/storage/local/oci-registry-pull --reference ghcr.io/m00grin/ph-intercept:latest
install -d -o 101000 -g 101000 -m 0700 /srv/ph-intercept-data
install -d -o 101000 -g 101000 -m 0500 /srv/ph-intercept
read -rsp 'Password: ' pw; printf '%s' "$pw" | install -o 101000 -g 101000 -m 0400 /dev/stdin /srv/ph-intercept/password; unset pw
pct create 120 local:vztmpl/ph-intercept_latest.tar --hostname ph-intercept --unprivileged 1 \
  --memory 128 --swap 0 --cores 1 --cpulimit 1 --net0 name=eth0,bridge=vmbr0,ip=dhcp \
  --rootfs local-lvm:1 --mp0 /srv/ph-intercept-data,mp=/app/data --mp1 /srv/ph-intercept,mp=/mnt,ro=1
cat >> /etc/pve/lxc/120.conf <<'EOF'
lxc.environment.runtime: BLOCKER_URL=http://CHANGE.ME
lxc.environment.runtime: BLOCKER_PASSWORD_FILE=/mnt/password
lxc.cgroup2.pids.max: 20
lxc.cap.keep: none
EOF
pct start 120
```

It gets its own IP from DHCP, on port 4653. This keeps the compose file's limits, drops every capability, saves 2-player state in a folder on the host, and reads the password from a file, so it stays out of the container's config. Its root can't be read-only, because Proxmox writes the network settings into it on every start, and Proxmox's config refuses `lxc.no_new_privs`; the image has no setuid programs, so with no capabilities there is nothing for it to gain. Proxmox calls these containers a tech preview; Docker or Podman in a VM or LXC works too.

**TelltaleDNS** uses an API token with the write scope instead of a password (see [TelltaleDNS setup](../setup/telltale.md)). Store the token where these steps store the password, and rename `BLOCKER_PASSWORD_FILE` to `BLOCKER_TOKEN_FILE`, keeping the same path.

**Blocky** has no login, and needs its query log instead (see [Blocky setup](../setup/blocky.md)). In the block above, leave out the password lines (the second `install` line, for `/srv/ph-intercept`, and the `read`) and the `BLOCKER_PASSWORD_FILE` line, and change `--mp1` to the folder Blocky writes its CSV query log to, read-only at `/blocky-logs`:

```text
--mp1 /path/to/blocky/logs,mp=/blocky-logs,ro=1
```

**Updating:** Proxmox can't update these containers in place, so remove the container and the old image, then run the block above again without the `read` line (the password file stays):

```bash
pct stop 120 && pct destroy 120
pveam remove local:vztmpl/ph-intercept_latest.tar
```

2-player state is in `/srv/ph-intercept-data`, so it carries over. The new container gets a new MAC address, so if your router reserves its IP, update the reservation.

---

Other platforms: [Podman](podman.md) · [Kubernetes](kubernetes.md) · [TrueNAS](truenas.md) · **Proxmox VE** · [Incus](incus.md) · [NixOS](nixos.md) · [Back to the README](../../README.md#other-platforms)
