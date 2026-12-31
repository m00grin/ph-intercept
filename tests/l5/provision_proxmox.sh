#!/bin/sh
# Runs once, as root, in a fresh Debian 13 VM: Proxmox VE 9 the documented way (on top of Debian 13,
# no-subscription repository), plus Docker for the ad-blockers and a registry.
set -eux
export DEBIAN_FRONTEND=noninteractive
KEY_SHA256=136673be77aba35dcce385b28737689ad64fd785a797e57897589aed08db6e45

# Proxmox wants the hostname to resolve to a non-loopback address, and cloud-init must leave it alone.
printf 'preserve_hostname: true\nmanage_etc_hosts: false\n' > /etc/cloud/cloud.cfg.d/99-pve.cfg
hostnamectl set-hostname pve
sed -i '/ l4$/d; / pve$/d' /etc/hosts
echo '10.0.2.15 pve.l5.test pve' >> /etc/hosts

apt-get update
apt-get install -y --no-install-recommends curl ca-certificates
curl -fsSLo /usr/share/keyrings/proxmox-archive-keyring.gpg https://enterprise.proxmox.com/debian/proxmox-archive-keyring-trixie.gpg
echo "$KEY_SHA256  /usr/share/keyrings/proxmox-archive-keyring.gpg" | sha256sum -c
cat > /etc/apt/sources.list.d/pve-install-repo.sources <<'X'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
X
echo 'postfix postfix/main_mailer_type select No configuration' | debconf-set-selections
echo 'grub-pc grub-pc/install_devices multiselect /dev/vda' | debconf-set-selections
apt-get update
apt-get full-upgrade -y
apt-get install -y proxmox-ve postfix open-iscsi chrony
apt-get remove -y os-prober || true
apt-get install -y --no-install-recommends docker.io docker-cli bind9-dnsutils python3 iproute2
usermod -aG docker lab

# A bridge for containers, separate from the VM's own network.
cat > /etc/network/interfaces <<'X'
auto lo
iface lo inet loopback

auto vmbr0
iface vmbr0 inet static
	address 10.88.0.1/24
	bridge-ports none
	bridge-stp off
	bridge-fd 0

source /etc/network/interfaces.d/*
X
mkdir -p /etc/systemd/system/docker.service.d
cat > /etc/systemd/system/docker.service.d/vmbr0.conf <<'X'
[Service]
ExecStartPost=/bin/sh -c 'iptables -I DOCKER-USER -i vmbr0 -j ACCEPT; iptables -I DOCKER-USER -o vmbr0 -j ACCEPT'
X
systemctl daemon-reload
pveversion
apt-get clean
fstrim -av || true
