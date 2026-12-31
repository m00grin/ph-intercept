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
- **TelltaleDNS:** it uses an API token with the write scope instead of a password (see [TelltaleDNS setup](../setup/telltale.md)). Paste the token at the `Password:` prompt, and rename the `BLOCKER_PASSWORD_FILE` entry to `BLOCKER_TOKEN_FILE`, keeping the same path.
- **Blocky:** it has no login, so skip the Secret and delete the `BLOCKER_PASSWORD_FILE` entry. It reads the folder Blocky writes its CSV query log to, which sits on one node. A folder on the node in the pod itself (`hostPath`) would need the `privileged` Pod Security level, so hand it over as a volume instead, and the namespace stays `restricted`. Apply this with that node's name and the folder's path:

  ```yaml
  apiVersion: v1
  kind: PersistentVolume
  metadata:
    name: ph-intercept-blocky-logs
  spec:
    capacity: {storage: 1Gi}
    accessModes: [ReadOnlyMany]
    persistentVolumeReclaimPolicy: Retain
    storageClassName: ""
    claimRef: {namespace: ph-intercept, name: blocky-logs}
    local: {path: /path/to/blocky/logs}
    nodeAffinity:
      required:
        nodeSelectorTerms:
          - matchExpressions:
              - {key: kubernetes.io/hostname, operator: In, values: [CHANGE.ME]}
  ---
  apiVersion: v1
  kind: PersistentVolumeClaim
  metadata:
    name: blocky-logs
    namespace: ph-intercept
  spec:
    accessModes: [ReadOnlyMany]
    storageClassName: ""
    volumeName: ph-intercept-blocky-logs
    resources:
      requests: {storage: 1Gi}
  ```

  Then add `{name: blocky-logs, persistentVolumeClaim: {claimName: blocky-logs, readOnly: true}}` to the Deployment's `volumes` and `{name: blocky-logs, mountPath: /blocky-logs, readOnly: true}` to its `volumeMounts`. The pod then runs on that node, and Kubernetes leaves the folder's ownership alone.
- **Kustomize:** the image is pinned to a release, so use the folder at that release's tag as a base:

  ```yaml
  resources:
    - https://github.com/m00grin/ph-intercept//kubernetes?ref=v2.0.0
  patches:
    - target: {kind: Deployment, name: ph-intercept}
      patch: |
        - op: replace
          path: /spec/template/spec/containers/0/env/0/value
          value: http://192.168.1.2
  ```

- **User namespaces:** on Kubernetes 1.36 or newer, with Linux 6.3 or newer and containerd 2.0 or newer, add `hostUsers: false` to the pod spec so the container's user maps to an unprivileged one on the node. It also needs runc 1.2 or crun 1.9 or newer, and volumes on filesystems that support idmapped mounts (ext4, xfs, btrfs, tmpfs, and others, but not NFS). It isn't on by default because pods won't start on nodes without that support.
- **Updating:** each release's manifest pins that release's image. With Kustomize, change `?ref=` to the new tag and apply again; your patches carry over. Without it, download the new manifest, make your edits again (`BLOCKER_URL`, and for Blocky the volume and the removed password entry), and `kubectl apply -f ph-intercept.yaml`. The Secret and 2-player state carry over.
- **Process limit:** Kubernetes has no per-pod setting for the compose file's 20-process cap; your cluster sets it for every pod (`podPidsLimit` in the kubelet config).

---

Other platforms: [Podman](podman.md) · **Kubernetes** · [TrueNAS](truenas.md) · [Proxmox VE](proxmox.md) · [Incus](incus.md) · [NixOS](nixos.md) · [Back to the README](../../README.md#other-platforms)
