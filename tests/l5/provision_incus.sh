#!/bin/sh
# Runs once, as root, in a fresh Debian 13 VM: Incus (latest stable, from the Incus maintainers'
# own repository; Debian's 6.0 LTS has no OCI support) plus Docker for the ad-blockers and a registry.
set -eux
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends curl ca-certificates gnupg docker.io docker-cli bind9-dnsutils python3 iproute2
install -d -m 0755 /etc/apt/keyrings
curl -fsSL https://pkgs.zabbly.com/key.asc -o /etc/apt/keyrings/zabbly.asc
gpg --show-keys --with-colons /etc/apt/keyrings/zabbly.asc | grep -q '^fpr:::::::::4EFC590696CB15B87C73A3AD82CC8797C838DCFD:'
cat > /etc/apt/sources.list.d/zabbly-incus-stable.sources <<'X'
Enabled: yes
Types: deb
URIs: https://pkgs.zabbly.com/incus/stable
Suites: trixie
Components: main
Architectures: amd64
Signed-By: /etc/apt/keyrings/zabbly.asc
X
apt-get update
apt-get install -y --no-install-recommends incus skopeo umoci nftables dnsmasq-base
usermod -aG docker,incus-admin lab
incus admin init --minimal
# Docker's FORWARD policy is DROP, which would cut the Incus bridge off; let it through.
mkdir -p /etc/systemd/system/docker.service.d
cat > /etc/systemd/system/docker.service.d/incus.conf <<'X'
[Service]
ExecStartPost=/bin/sh -c 'iptables -I DOCKER-USER -i incusbr0 -j ACCEPT; iptables -I DOCKER-USER -o incusbr0 -j ACCEPT'
X
systemctl daemon-reload
systemctl restart docker
incus --version
apt-get clean
fstrim -av || true
