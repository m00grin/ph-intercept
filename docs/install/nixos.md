# Running ph-intercept on NixOS

Tested on NixOS 26.11, with the Podman backend (the default since NixOS 22.05; on an older `system.stateVersion`, set `virtualisation.oci-containers.backend = "podman";`). Add this to your configuration. Point the second volume at a password file owned by UID 1000 with mode 0400, such as one from sops-nix or agenix. Don't put the password in `environment`, which ends up in the Nix store. Podman ignores the image's healthcheck, so it is repeated here, and `sdnotify = "healthy"` makes the service count as started once it passes.

```nix
virtualisation.oci-containers.containers.ph-intercept = {
  image = "ghcr.io/m00grin/ph-intercept:2.0.1";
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

**TelltaleDNS** uses an API token with the write scope instead of a password (see [TelltaleDNS setup](../setup/telltale.md)). Store the token where these steps store the password, and rename `BLOCKER_PASSWORD_FILE` to `BLOCKER_TOKEN_FILE`, keeping the same path.

**Blocky** has no login, and needs its query log instead (see [Blocky setup](../setup/blocky.md)). Leave out the `BLOCKER_PASSWORD_FILE` line and the password volume, and add the folder Blocky writes its CSV query log to, to `volumes`:

```nix
"/path/to/blocky/logs:/blocky-logs:ro"
```

**Updating:** change the tag in `image` to the new release and run `nixos-rebuild switch`. 2-player state stays in the `ph-intercept-data` volume.

---

Other platforms: [Podman](podman.md) · [Kubernetes](kubernetes.md) · [TrueNAS](truenas.md) · [Proxmox VE](proxmox.md) · [Incus](incus.md) · **NixOS** · [Back to the README](../../README.md#other-platforms)
