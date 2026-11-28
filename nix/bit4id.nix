{
  lib,
  stdenv,
  fetchurl,
  dpkg,
  pcsclite,
  curl,
  openssl,
  libusb1,
  zlib,
}:

stdenv.mkDerivation {
  pname = "arubasign-pkcs11";
  version = "1.0.0";

  src = fetchurl {
    url = "https://updatesfirma.aruba.it/downloads/ArubaSign-latest-LINUX.deb"; # paste the direct .deb link here
    hash = "sha256-888EZpauqvizC7G8hlaWPWnD5KAAmWgN33N3/cLN0OE="; # replace with real hash
  };

  nativeBuildInputs = [ dpkg ];

  # CRITICAL: Do not modify ELF headers or strip symbols, or libbit4xpki.so's
  # self-integrity check will fail with CKR_GENERAL_ERROR.
  dontPatchELF = true;
  dontStrip = true;

  unpackPhase = ''
    dpkg-deb --fsys-tarfile $src | tar -x --no-same-permissions --no-same-owner
  '';

  installPhase = ''
    runHook preInstall

    mkdir -p $out/lib
    cp -r ./opt/arubasign/asp/lin-x64/driver/* $out/lib/
    ln -s ${lib.getLib curl}/lib/libcurl.so.4 $out/lib/libcurl.so

    runHook postInstall
  '';

  # Expose the required runtime library path as a helper file for wrappers
  postInstall = ''
    echo "${lib.makeLibraryPath [ stdenv.cc.cc.lib pcsclite curl openssl libusb1 zlib ]}:$out/lib" > $out/lib/ld_library_path.txt
  '';
}
