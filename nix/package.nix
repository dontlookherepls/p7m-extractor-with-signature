{
  lib,
  callPackage,
  python3Packages,
  wrapGAppsHook4,
  gobject-introspection,
  gtk4,
  libadwaita,
  librsvg,
  poppler_gi,
  gettext,
  withSignatureVerification ? true,
  bit4id ? callPackage ./bit4id.nix { },
  src ? ../.,
}:

python3Packages.buildPythonApplication {
  pname = "p7m-extractor";
  version = "1.5.3";

  # The repo runs directly from bin/p7m-extractor + src/p7m_extractor without pyproject.toml
  format = "other";

  inherit src;

  nativeBuildInputs = [
    wrapGAppsHook4
    gobject-introspection
    gettext
  ];

  buildInputs = [
    gtk4
    libadwaita
    librsvg
    poppler_gi
  ];

  propagatedBuildInputs =
    with python3Packages;
    [
      pygobject3
      pycairo
      pyhanko
      python-pkcs11
      asn1crypto
    ]
    ++ lib.optionals withSignatureVerification (
      [
        pyhanko-certvalidator
        cryptography
        certifi
        lxml
        aiohttp
        signxml
        requests
        xsdata
      ]
      ++ (pyhanko.optional-dependencies.etsi or [ ])
    );

  # Prevent double-wrapping between buildPythonApplication and wrapGAppsHook4
  dontWrapGApps = true;
  dontWrapPythonPrograms = true;

  pythonMetadataCheckPhase = "true";
  preFixup = ''
    makeWrapperArgs+=(
      "''${gappsWrapperArgs[@]}"
      --prefix LD_LIBRARY_PATH : "$(cat ${bit4id}/lib/ld_library_path.txt)"
      --set-default P7M_PKCS11_MODULE "${bit4id}/lib/libbit4xpki.so"
    )
  '';

  postFixup = ''
    wrapPythonProgramsIn "$out/share/p7m-extractor/bin" "$out $pythonPath"
  '';

  installPhase = ''
    runHook preInstall

    mkdir -p $out/bin $out/share/p7m-extractor

    # Copy source tree and entrypoint
    cp -r src $out/share/p7m-extractor/
    cp -r bin $out/share/p7m-extractor/
    chmod +x $out/share/p7m-extractor/bin/p7m-extractor

    for dir in assets style impronte; do
      if [ -d "$dir" ]; then
        cp -r "$dir" $out/share/p7m-extractor/
      fi
    done

    # Expose binary in $out/bin while preserving relative paths to src/
    ln -s $out/share/p7m-extractor/bin/p7m-extractor $out/bin/p7m-extractor

    # Desktop entries, icons, AppStream metadata, and MIME info if present in data/
    if [ -d data ]; then
      mkdir -p $out/share/applications $out/share/metainfo
      find data -name "*.desktop" -exec cp {} $out/share/applications/ \;
      find data -name "*.metainfo.xml" -exec cp {} $out/share/metainfo/ \;
      mime_files=$(find data -name "*.xml" ! -name "*.metainfo.xml")
      if [ -n "$mime_files" ]; then
        mkdir -p $out/share/mime/packages
        echo "$mime_files" | xargs cp -t $out/share/mime/packages/
      fi
      if [ -d data/icons ]; then
        mkdir -p $out/share/icons
        cp -r data/icons/* $out/share/icons/
      fi
    fi

    # Compile gettext translations and expose them where i18n.py looks (PACKAGE_DIR.parent.parent/locale)
    if [ -d po ]; then
      for po_file in po/*.po; do
        [ -e "$po_file" ] || continue
        lang=$(basename "$po_file" .po)
        mkdir -p "$out/share/locale/$lang/LC_MESSAGES"
        msgfmt "$po_file" -o "$out/share/locale/$lang/LC_MESSAGES/p7m-extractor.mo"
      done
      if [ -d "$out/share/locale" ]; then
        ln -s "$out/share/locale" "$out/share/p7m-extractor/locale"
      fi
    fi

    runHook postInstall
  '';

  meta = with lib; {
    description = "Extract and sign CAdES .p7m digitally signed files";
    homepage = "https://github.com/dontlookherepls/p7m-extractor-with-signature";
    license = licenses.gpl3Plus;
    mainProgram = "p7m-extractor";
    platforms = platforms.linux;
  };
}
