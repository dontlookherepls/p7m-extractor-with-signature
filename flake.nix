{
  description = "Extract and sign CAdES .p7m digitally signed files";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      supportedSystems = [ "x86_64-linux" ];
      forAllSystems = nixpkgs.lib.genAttrs supportedSystems;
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
    };
}
