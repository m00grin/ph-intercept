# Running ph-intercept on Kubernetes

[kubernetes/ph-intercept.yaml](../../kubernetes/ph-intercept.yaml) is one plain manifest: a Namespace, a Deployment, a ClusterIP Service on port 4653, and a small volume for 2-player state. It passes the `restricted` Pod Security Standard, which its namespace enforces, and keeps the compose file's hardening and limits. The password is read from a Secret as a file, never from an environment variable. Tested on Kubernetes 1.37 with kind and k3s.

Download it, set `BLOCKER_URL`, then:

```bash
kubectl create namespace ph-intercept --save-config
read -rsp 'Password: ' pw; printf '%s' "$pw" | kubectl -n ph-intercept create secret generic ph-intercept --from-file=BLOCKER_PASSWORD=/dev/stdin; unset pw
kubectl apply -f ph-intercept.yaml
```

- **Reaching it:** `kubectl -n ph-intercept port-forward svc/ph-intercept 4653`, put an Ingress in front, or make the Service `type: LoadBalancer`. Both are tested on k3s, with its Traefik and its built-in load balancer; the live event stream tells proxies not to buffer it, so it works through Traefik as is.
- **More settings:** add them to `env` the same way. Each secret is another key in the same Secret plus a `_FILE` entry, such as `BLOCKER2_PASSWORD_FILE` set to `/run/secrets/ph-intercept/BLOCKER2_PASSWORD`.
- **Blocky:** it has no login, so skip the Secret and delete the `BLOCKER_PASSWORD_FILE` entry. Mount the folder Blocky writes its CSV query log to at `/blocky-logs`, read-only. A folder on the node (`hostPath`) is only allowed at the `privileged` Pod Security level, so set the namespace's `pod-security.kubernetes.io/enforce` label to `privileged` for it.
- **Kustomize:** the image is pinned to a release, so use the folder at that release's tag as a base:

  ```yaml
  resources:
    - https://github.com/m00grin/ph-intercept//kubernetes?ref=v1.7.0
  patches:
    - target: {kind: Deployment, name: ph-intercept}
      patch: |
        - op: replace
          path: /spec/template/spec/containers/0/env/0/value
          value: http://192.168.1.2
  ```

- **User namespaces:** on Kubernetes 1.36 or newer, with Linux 6.3 or newer and containerd 2.0 or newer, add `hostUsers: false` to the pod spec so the container's user maps to an unprivileged one on the node. It isn't on by default because pods won't start on nodes without that support, or with NFS volumes.
- **Process limit:** Kubernetes has no per-pod setting for the compose file's 20-process cap; your cluster sets it for every pod (`podPidsLimit` in the kubelet config).

---

Other platforms: [Podman](podman.md) · **Kubernetes** · [TrueNAS](truenas.md) · [Proxmox VE](proxmox.md) · [Incus](incus.md) · [NixOS](nixos.md) · [Back to the README](../../README.md#other-platforms)
