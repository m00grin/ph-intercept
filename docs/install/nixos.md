# Running ph-intercept on NixOS

Tested on NixOS 26.05. Add this to your configuration. Point the second volume at a password file owned by UID 1000 with mode 0400, such as one from sops-nix or agenix. Don't put the password in `environment`, which ends up in the Nix store. Podman ignores the image's healthcheck, so it is repeated here, and `sdnotify = "healthy"` makes the service count as started once it passes.

```nix
virtualisation.oci-containers.containers.ph-intercept = {
  image = "ghcr.io/m00grin/ph-intercept:1.7.0";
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

**Updating:** change the tag in `image` to the new release and run `nixos-rebuild switch`. 2-player state stays in the `ph-intercept-data` volume.

---

Other platforms: [Podman](podman.md) · [Kubernetes](kubernetes.md) · [TrueNAS](truenas.md) · [Proxmox VE](proxmox.md) · [Incus](incus.md) · **NixOS** · [Back to the README](../../README.md#other-platforms)
