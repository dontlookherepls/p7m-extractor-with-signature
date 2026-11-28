{
  description = "Extract and sign CAdES .p7m digitally signed files";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      supportedSystems = [ "x86_64-linux" ];
      forAllSystems = nixpkgs.lib.genAttrs supportedSystems;

      mkModule = isNixOS: { config, lib, pkgs, ... }:
        let
          cfg = config.programs.p7m-extractor;
          pkg = self.packages.${pkgs.stdenv.hostPlatform.system}.p7m-extractor.override {
            inherit (cfg) withSignatureVerification;
          };
        in
        {
          options.programs.p7m-extractor = {
            enable = lib.mkEnableOption "p7m-extractor with smart-card CAdES signing";

            withSignatureVerification = lib.mkOption {
              type = lib.types.bool;
              default = true;
              description = "Enable ETSI/EUTL digital signature verification via pyHanko.";
            };
          };

          config = lib.mkIf cfg.enable (
            if isNixOS then {
              services.pcscd.enable = true;
              environment.systemPackages = [ pkg ];
            } else {
              home.packages = [ pkg ];
            }
          );
        };
    in
    {
      packages = forAllSystems (system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          bit4id = pkgs.callPackage ./nix/bit4id.nix { };
          p7m-extractor = pkgs.callPackage ./nix/package.nix {
            src = self;
            bit4id = self.packages.${system}.bit4id;
          };
          default = self.packages.${system}.p7m-extractor;
        }
      );

      overlays.default = final: prev: {
        bit4id = final.callPackage ./nix/bit4id.nix { };
        p7m-extractor = final.callPackage ./nix/package.nix {
          src = self;
          inherit (final) bit4id;
        };
      };

      nixosModules.default = mkModule true;
      homeManagerModules.default = mkModule false;
    };
}
