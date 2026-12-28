#!/usr/bin/env bash
# Download the pinned Python sources bundled by the RPM spec.
#
#   packaging/rpm/fetch-sources.sh [DESTINATION]
#
# DESTINATION defaults to build/rpm/SOURCES in the repository root.  Existing
# files are checked again; a missing or corrupt file is downloaded afresh.

set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
dest=${1:-"$repo/build/rpm/SOURCES"}
mkdir -p "$dest"

sources=(
  "pyhanko-0.36.2.tar.gz https://files.pythonhosted.org/packages/1a/e2/70b293eef53980e86376c257e55b9cd6ca6027838114dd90ce6bca5cb56f/pyhanko-0.36.2.tar.gz 1387ad12de8ed488f9d0303ae2a206e21d870b42629af0d0e1d6e882cc878fde"
  "pyhanko_certvalidator-0.31.4.tar.gz https://files.pythonhosted.org/packages/79/92/b2a7ccd13747156fa4cdf4b499664c051a7891ca38d000784274c8da3ba7/pyhanko_certvalidator-0.31.4.tar.gz 1d079f2a24d4086d85203ad6df2b8bdbb21a50e16ab361dbed50fc396dd01450"
  "python_pkcs11-0.9.4.tar.gz https://files.pythonhosted.org/packages/89/33/4287ebdcbdcae6f93521be56ffdd5f474b6aebda1a50df4c4b9870a140fa/python_pkcs11-0.9.4.tar.gz 3d950aadefa473b880dc75f01539133487e65ec2a97db1e955c4f6bef1bd71d5"
  "signxml-5.4.0.tar.gz https://files.pythonhosted.org/packages/ef/d7/a475e7a66653875218664885c8ee6c3d0896a9e6ddba8702d392be460667/signxml-5.4.0.tar.gz ea2cd064d6f8b512e7d9420b61f585eae1f411bb5fba4e909c4d67806c3aa704"
  "xsdata-26.12.tar.gz https://files.pythonhosted.org/packages/ee/7d/fc4b74a8bae9bdaffe343ef1206dc6944ee628caa1725c1aac05d13c34b4/xsdata-26.12.tar.gz f805b0dcd4e6cb499276ef321062bcb94f0933f4f00ba85215d878aa9a11466c"
)

for source in "${sources[@]}"; do
  read -r filename url checksum <<<"$source"
  target="$dest/$filename"

  if [ -f "$target" ] && printf '%s  %s\n' "$checksum" "$target" | sha256sum --check --status; then
    continue
  fi

  echo "Downloading $filename"
  curl --fail --location --retry 3 --output "$target.part" "$url"
  printf '%s  %s\n' "$checksum" "$target.part" | sha256sum --check --status
  mv "$target.part" "$target"
done
