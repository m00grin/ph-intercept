{
  description = "ph-intercept L5: a NixOS 26.11 test VM with the README's oci-containers block";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  outputs = { nixpkgs, ... }:
    let
      system = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = [ ./configuration.nix ./ph-intercept.nix ];
      };
    in {
      packages.x86_64-linux.image = import "${nixpkgs}/nixos/lib/make-disk-image.nix" {
        pkgs = nixpkgs.legacyPackages.x86_64-linux;
        lib = nixpkgs.lib;
        config = system.config;
        format = "qcow2";
        diskSize = 12288;
        partitionTableType = "legacy";
      };
    };
}
