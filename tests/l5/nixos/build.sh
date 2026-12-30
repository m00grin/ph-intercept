#!/bin/sh
# Builds the NixOS test image inside nixos/nix (KVM passed through). Usage: build.sh <workdir> <out.qcow2>
set -eu
work=$1; out=$2
docker run --rm -e OWNER="$(id -u):$(id -g)" --device /dev/kvm --label ph-intercept-test=l5-nixos-build -v "$work":/cfg nixos/nix:latest sh -c '
  set -e
  cp -r /cfg /build && cd /build
  nix --extra-experimental-features "nix-command flakes" --option system-features "kvm nixos-test benchmark big-parallel" build .#image -o result -L 2>&1 | tail -20
  cp -L result/nixos.qcow2 /cfg/nixos.qcow2 && cp flake.lock /cfg/flake.lock
  chown "$OWNER" /cfg/nixos.qcow2 /cfg/flake.lock && chmod 0644 /cfg/nixos.qcow2 /cfg/flake.lock
'
mv "$work/nixos.qcow2" "$out"
