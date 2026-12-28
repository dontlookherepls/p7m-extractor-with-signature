# p7m-extractor-with-signature

A Linux desktop (GTK 4 / libadwaita) and CLI tool for **extracting**, **verifying**, and **digitally signing** CAdES-BES `.p7m` files using a PKCS#11 smart card.

> This fork focuses on Linux with Nix (`flake.nix`). Flatpak and Windows installers are not maintained here.

## Features

- **Extract** original documents from `.p7m` files (including nested signatures)
- **Verify** signatures online (ETSI/EUTL trusted lists via `pyHanko`) or offline (integrity check only)
- **Sign** documents as CAdES-BES `.p7m` using a PKCS#11 smart card (defaulting to Bit4ID / `libbit4xpki.so`)

## Fedora RPM packages

Every push to `main` builds RPM and SRPM packages for Fedora 44 and Fedora 45 in the [Fedora RPM](.github/workflows/rpm.yml) workflow. The packages are workflow artifacts, kept for 30 days and not GPG-signed. Each snapshot is versioned as `<app version>-0.<run number>.g<commit>`.

1. Open the latest **Fedora RPM** run in the repository's **Actions** tab.
2. Download and unzip `rpm-fedora-45-<run number>` (or the Fedora 44 artifact).
3. Install the RPM and its dependencies:

   ```sh
   sudo dnf install ./RPMS/x86_64/p7m-extractor-*.x86_64.rpm
   ```

The RPM bundles pyHanko and the other Python libraries that Fedora does not package. It does **not** include a smart-card PKCS#11 driver: install and configure your card reader's driver, make sure `pcscd` is running, and select the driver in the application or set `P7M_PKCS11_MODULE`.

To build locally in a disposable Fedora container (Podman or Docker), run:

```sh
packaging/rpm/build-in-container.sh --fedora 45
```

The RPM and SRPM are written to `build/rpm/`. See [packaging/rpm](packaging/rpm) for the spec and helper scripts.

## Installation (Nix / NixOS)

The easiest way to install is via the provided [flake.nix](flake.nix). Only `x86_64-linux` is configured.

### Run directly

```sh
nix run github:dontlookherepls/p7m-extractor-with-signature
```

Or from a local checkout:

```sh
nix run .
```

### NixOS module

Add the flake to your inputs, then import `nixosModules.default`:

```nix
{
  inputs.p7m-extractor.url = "github:dontlookherepls/p7m-extractor-with-signature";

  outputs = { nixpkgs, p7m-extractor, ... }: {
    nixosConfigurations.your-host = nixpkgs.lib.nixosSystem {
      modules = [
        p7m-extractor.nixosModules.default
        {
          programs.p7m-extractor = {
            enable = true;
            withSignatureVerification = true; # default
          };
        }
      ];
    };
  };
}
```

Enabling the NixOS module automatically turns on `services.pcscd.enable = true` and adds `p7m-extractor` to `environment.systemPackages`.

### Home Manager module

```nix
imports = [ p7m-extractor.homeManagerModules.default ];

programs.p7m-extractor = {
  enable = true;
  withSignatureVerification = true; # default
};
```

> On Home Manager (outside NixOS), make sure `pcscd` is running on your host for smart-card detection.

### Overlay

`overlays.default` exposes both `pkgs.bit4id` and `pkgs.p7m-extractor`.

### PKCS#11 driver notes

- The Nix package sets `P7M_PKCS11_MODULE` to `${bit4id}/lib/libbit4xpki.so` by default.
- To use a different smart-card driver, configure the module path in the app settings or set `P7M_PKCS11_MODULE=/path/to/driver.so`.
- [nix/bit4id.nix](nix/bit4id.nix) fetches `ArubaSign-latest-LINUX.deb` without patching ELF headers or stripping symbols (required so `libbit4xpki.so`'s self-integrity check passes). If upstream replaces that file, update the URL and hash in `nix/bit4id.nix`.

## Usage

### Graphical interface (GTK 4)

```sh
p7m-extractor
# or explicitly:
p7m-extractor --gui
```

Smart-card signing (`.p7m` creation) is available from the GUI and requires a connected reader/card with a qualified (non-repudiation) certificate and your PIN.

### Command line

Extract one or more `.p7m` files (folders are scanned recursively):

```sh
p7m-extractor invoice.xml.p7m
p7m-extractor --overwrite folder/
```

Verify signatures without extracting:

```sh
p7m-extractor --verify invoice.xml.p7m
p7m-extractor --verify --offline invoice.xml.p7m
```

Other options:

```sh
p7m-extractor --version
p7m-extractor --check-update
```

## Credits & License

- Original `p7m-extractor` by [Daniel Garrasco](https://github.com/daniel-g-carrasco).
- Licensed under [GPL-3.0-or-later](LICENSE).
