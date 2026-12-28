# Fedora does not package pyHanko or several libraries it needs.  Keep the
# pinned upstream releases in a private site-packages directory instead of
# installing them into the system Python.  packaging/rpm/fetch-sources.sh
# downloads the exact sources listed below.

%global app_version 1.5.3
%global _enable_debug_packages 0
%{!?ci_release:%global ci_release 0.0.local}

Name:           p7m-extractor
Version:        %{app_version}
Release:        %{ci_release}%{?dist}
Summary:        Extract, verify and sign CAdES .p7m files
License:        GPL-3.0-or-later AND MIT AND Apache-2.0
URL:            https://github.com/dontlookherepls/p7m-extractor-with-signature
Source0:        %{name}-%{version}.tar.gz
Source1:        https://files.pythonhosted.org/packages/1a/e2/70b293eef53980e86376c257e55b9cd6ca6027838114dd90ce6bca5cb56f/pyhanko-0.36.2.tar.gz
Source2:        https://files.pythonhosted.org/packages/79/92/b2a7ccd13747156fa4cdf4b499664c051a7891ca38d000784274c8da3ba7/pyhanko_certvalidator-0.31.4.tar.gz
Source3:        https://files.pythonhosted.org/packages/89/33/4287ebdcbdcae6f93521be56ffdd5f474b6aebda1a50df4c4b9870a140fa/python_pkcs11-0.9.4.tar.gz
Source4:        https://files.pythonhosted.org/packages/ef/d7/a475e7a66653875218664885c8ee6c3d0896a9e6ddba8702d392be460667/signxml-5.4.0.tar.gz
Source5:        https://files.pythonhosted.org/packages/ee/7d/fc4b74a8bae9bdaffe343ef1206dc6944ee628caa1725c1aac05d13c34b4/xsdata-26.12.tar.gz

# Python files below /usr/share/p7m-extractor are private application and
# vendor code.  Their dependencies are declared explicitly below, not read
# from the vendored dist-info metadata by Fedora's dependency generator.
%global vendor_site %{_libdir}/%{name}/site-packages
%global __provides_exclude_from ^(%{_datadir}|%{_libdir})/%{name}/
%global __requires_exclude_from ^(%{_datadir}|%{_libdir})/%{name}/

BuildRequires:  desktop-file-utils
BuildRequires:  gcc
BuildRequires:  gettext
BuildRequires:  python3-cython
BuildRequires:  python3-devel
BuildRequires:  python3-hatch-vcs
BuildRequires:  python3-hatchling
BuildRequires:  python3-pip
BuildRequires:  python3-setuptools
BuildRequires:  python3-setuptools_scm
BuildRequires:  python3-wheel

Requires:       gtk4
Requires:       libadwaita
Requires:       libglvnd-gles
Requires:       librsvg2
Requires:       poppler-glib
Requires:       python3
Requires:       python3-aiohttp
Requires:       python3-asn1crypto
Requires:       python3-cairo
Requires:       python3-certifi
Requires:       python3-cryptography
Requires:       python3-gobject
Requires:       python3-lxml
Requires:       python3-oscrypto
Requires:       python3-requests
Requires:       python3-tzlocal
Requires:       python3-uritools

%description
A GTK 4 / libadwaita desktop application and command-line tool for
extracting, verifying, and digitally signing CAdES-BES .p7m files.

This package includes private copies of pyHanko, pyHanko CertValidator,
SignXML, xsdata, and python-pkcs11, which are not available as Fedora
packages.  A PKCS#11 driver for the smart card is not included; configure
one in the application or through P7M_PKCS11_MODULE.

%prep
%autosetup -n %{name}-%{version}

%build
mkdir -p vendor-src
for source in %{SOURCE1} %{SOURCE2} %{SOURCE3} %{SOURCE4} %{SOURCE5}; do
    tar -xzf "$source" -C vendor-src
done

%install
install -d %{buildroot}%{_datadir}/%{name}/bin
install -d %{buildroot}%{_datadir}/%{name}/src
install -d %{buildroot}%{vendor_site}
install -d %{buildroot}%{_bindir}
install -d %{buildroot}%{_datadir}/applications
install -d %{buildroot}%{_datadir}/metainfo
install -d %{buildroot}%{_datadir}/icons

install -pm 0755 bin/p7m-extractor %{buildroot}%{_datadir}/%{name}/bin/p7m-extractor
cp -a src/p7m_extractor %{buildroot}%{_datadir}/%{name}/src/

# The distribution packages are installed into a private directory.  Compiled
# dependencies (cryptography, lxml, aiohttp, PyGObject, ...) come from Fedora.
for directory in vendor-src/*/; do
    pip install -q \
        --disable-pip-version-check \
        --root-user-action=ignore \
        --no-cache-dir \
        --no-compile \
        --no-index \
        --no-deps \
        --no-build-isolation \
        --target %{buildroot}%{vendor_site} \
        "$directory"
done
rm -rf %{buildroot}%{vendor_site}/bin
find %{buildroot}%{vendor_site} -type d -name __pycache__ -prune -exec rm -rf {} +

# Keep the licences of the bundled libraries alongside the application's.
install -d %{buildroot}%{_licensedir}/%{name}/vendor
for directory in vendor-src/*/; do
    package=$(basename "$directory")
    install -d %{buildroot}%{_licensedir}/%{name}/vendor/"$package"
    for file in "$directory"LICENSE* "$directory"COPYING*; do
        if [ -f "$file" ]; then
            install -pm 0644 "$file" %{buildroot}%{_licensedir}/%{name}/vendor/"$package"/
        fi
    done
done
# The same licence files came with the installed dist-info metadata.
rm -rf %{buildroot}%{vendor_site}/*.dist-info/licenses

# The upstream launcher finds src/ next to bin/; the wrapper adds the private
# site-packages directory before starting it.
cat > %{buildroot}%{_bindir}/%{name} <<'EOF'
#!/bin/sh
PYTHONPATH="%{_libdir}/%{name}/site-packages${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec /usr/bin/python3 %{_datadir}/%{name}/bin/%{name} "$@"
EOF
chmod 0755 %{buildroot}%{_bindir}/%{name}

install -pm 0644 data/io.github.daniel_g_carrasco.p7m-extractor.desktop \
    %{buildroot}%{_datadir}/applications/
install -pm 0644 data/io.github.daniel_g_carrasco.p7m-extractor.metainfo.xml \
    %{buildroot}%{_datadir}/metainfo/
cp -a data/icons/hicolor %{buildroot}%{_datadir}/icons/

for po_file in po/*.po; do
    language=$(basename "$po_file" .po)
    install -d %{buildroot}%{_datadir}/locale/"$language"/LC_MESSAGES
    msgfmt "$po_file" -o %{buildroot}%{_datadir}/locale/"$language"/LC_MESSAGES/%{name}.mo
done

%check
desktop-file-validate data/io.github.daniel_g_carrasco.p7m-extractor.desktop

%files
%license LICENSE
%doc README.md
%{_bindir}/%{name}
%{_datadir}/%{name}/bin/p7m-extractor
%{_datadir}/%{name}/src/p7m_extractor
%{vendor_site}
%{_datadir}/applications/io.github.daniel_g_carrasco.p7m-extractor.desktop
%{_datadir}/metainfo/io.github.daniel_g_carrasco.p7m-extractor.metainfo.xml
%{_datadir}/icons/hicolor/*/apps/io.github.daniel_g_carrasco.p7m-extractor*
%lang(it) %{_datadir}/locale/it/LC_MESSAGES/%{name}.mo
%license %{_licensedir}/%{name}/vendor/*/*

%changelog
* Mon Dec 28 2026 P7M Extractor maintainers - 1.5.3-1
- Initial Fedora RPM packaging.
