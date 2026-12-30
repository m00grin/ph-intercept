# The test VM around the README block: SSH for the harness, Docker for the ad-blockers, and the
# probe's tools. The firewall is off so the app can reach the "LAN" ad-blockers on this same VM.
{ modulesPath, pkgs, ... }: {
  imports = [ "${modulesPath}/profiles/qemu-guest.nix" ];
  boot.loader.grub.device = "/dev/vda";
  boot.growPartition = true;
  fileSystems."/" = { device = "/dev/disk/by-label/nixos"; fsType = "ext4"; autoResize = true; };
  networking.hostName = "nixos-l5";
  networking.useDHCP = true;
  networking.firewall.enable = false;
  services.openssh.enable = true;
  services.openssh.settings.PasswordAuthentication = false;
  users.users.lab = {
    isNormalUser = true;
    uid = 1001;
    extraGroups = [ "wheel" "docker" ];
    openssh.authorizedKeys.keyFiles = [ ./l4_key.pub ];
  };
  security.sudo.wheelNeedsPassword = false;
  virtualisation.docker.enable = true;
  environment.systemPackages = with pkgs; [ dnsutils python3 iproute2 curl ];
  system.stateVersion = "26.11";
}
