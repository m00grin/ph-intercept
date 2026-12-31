#!/bin/sh
# Runs once, as root, inside a fresh Debian 13 VM to build the L4 golden image.
# Versions are pinned here; a change to this file rebuilds the golden image.
set -eux
KIND=v0.33.0
KUBECTL=v1.37.2
K3S=v1.37.2+k3s1

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends docker.io docker-cli docker-compose podman podman-compose uidmap passt \
  slirp4netns aardvark-dns netavark nftables dbus-user-session bind9-dnsutils curl ca-certificates python3 iproute2 containernetworking-plugins
usermod -aG docker lab
grep -q '^lab:' /etc/subuid || usermod --add-subuids 100000-165535 --add-subgids 100000-165535 lab
loginctl enable-linger lab

cd /tmp
curl -fsSLo kind https://github.com/kubernetes-sigs/kind/releases/download/$KIND/kind-linux-amd64
curl -fsSL https://github.com/kubernetes-sigs/kind/releases/download/$KIND/kind-linux-amd64.sha256sum | sed 's/kind-linux-amd64/kind/' | sha256sum -c
curl -fsSLo kubectl https://dl.k8s.io/release/$KUBECTL/bin/linux/amd64/kubectl
echo "$(curl -fsSL https://dl.k8s.io/release/$KUBECTL/bin/linux/amd64/kubectl.sha256)  kubectl" | sha256sum -c
curl -fsSLo k3s "https://github.com/k3s-io/k3s/releases/download/$K3S/k3s"
curl -fsSL "https://github.com/k3s-io/k3s/releases/download/$K3S/sha256sum-amd64.txt" | grep ' k3s$' | sha256sum -c
install -m 0755 kind kubectl k3s /usr/local/bin/
rm -f kind kubectl k3s

cat > /etc/systemd/system/k3s.service <<'EOF'
[Unit]
Description=k3s (L4)
After=network-online.target
[Service]
Type=notify
ExecStart=/usr/local/bin/k3s server --disable metrics-server --write-kubeconfig-mode 644
KillMode=process
Delegate=yes
LimitNOFILE=1048576
TasksMax=infinity
Restart=on-failure
EOF
systemctl daemon-reload

# Warm the caches so test runs don't download: k3s's own images, and kind's node image.
systemctl start k3s
for i in $(seq 1 120); do
  k3s kubectl get nodes 2>/dev/null | grep -q ' Ready' && break; sleep 2
done
for i in $(seq 1 120); do k3s kubectl -n kube-system get deploy coredns >/dev/null 2>&1 && break; sleep 2; done
k3s kubectl -n kube-system rollout status deploy/coredns --timeout=300s
k3s kubectl -n kube-system rollout status deploy/local-path-provisioner --timeout=300s
for i in $(seq 1 150); do k3s kubectl -n kube-system get deploy traefik >/dev/null 2>&1 && break; sleep 2; done
k3s kubectl -n kube-system rollout status deploy/traefik --timeout=300s
systemctl stop k3s
/usr/local/k3s-killall.sh 2>/dev/null || true
KIND_EXPERIMENTAL_PROVIDER=docker kind create cluster --name warm --wait 180s
KIND_EXPERIMENTAL_PROVIDER=docker kind delete cluster --name warm

apt-get clean
fstrim -av || true
