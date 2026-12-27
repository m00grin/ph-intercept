# Running ph-intercept on Incus

Tested on Incus 7.7 with a `dir` storage pool; this needs Incus 6.8 or newer (OCI images, and a volume's starting owner), with `skopeo` on the host, which Incus uses to pull OCI images. Replace `default` with your storage pool's name if it's different. This keeps the compose file's hardening and limits, saves 2-player state on a storage volume, and reads the password from a file, so it stays out of `incus config show`. Set `BLOCKER_URL` as in the Quick Start:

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

It gets its own IP, on port 4653; to use the host's port instead, add `incus config device add ph-intercept web proxy listen=tcp:0.0.0.0:4653 connect=tcp:127.0.0.1:4653`.

**TelltaleDNS** uses an API token with the write scope instead of a password (see [TelltaleDNS setup](../setup/telltale.md)). Store the token where these steps store the password, and rename `BLOCKER_PASSWORD_FILE` to `BLOCKER_TOKEN_FILE`, keeping the same path.

**Blocky** has no login, and needs its query log instead (see [Blocky setup](../setup/blocky.md)). In the block above, leave out the `install` and `read` lines, `BLOCKER_PASSWORD_FILE`, and the `secrets` device, and add the folder Blocky writes its CSV query log to, read-only at `/blocky-logs`, before the first `incus start`:

```bash
incus config device add ph-intercept blocky-logs disk source=/path/to/blocky/logs path=/blocky-logs readonly=true
```

**Updating:** Incus keeps its own copy of the image, so refresh that first, then rebuild with the root writable for the first start, as when installing:

```bash
incus stop ph-intercept
incus image refresh "$(incus config get ph-intercept volatile.base_image)"
incus config set ph-intercept raw.lxc="$(printf 'lxc.cap.keep = none\nlxc.no_new_privs = 1')"
incus rebuild quay:m00grin/ph-intercept:latest ph-intercept
incus start ph-intercept
incus stop ph-intercept
incus config set ph-intercept raw.lxc="$(printf 'lxc.rootfs.options = idmap=container,ro\nlxc.cap.keep = none\nlxc.no_new_privs = 1')"
incus start ph-intercept
```

Its settings, devices, and 2-player volume carry over.

---

Other platforms: [Podman](podman.md) · [Kubernetes](kubernetes.md) · [TrueNAS](truenas.md) · [Proxmox VE](proxmox.md) · **Incus** · [NixOS](nixos.md) · [Back to the README](../../README.md#other-platforms)
