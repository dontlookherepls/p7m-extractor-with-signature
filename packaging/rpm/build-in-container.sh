#!/usr/bin/env bash
# Build the RPM locally in a disposable Fedora container.  Results are written
# to build/rpm/ in the repository.
#
#   packaging/rpm/build-in-container.sh [--fedora VERSION] [--release RELEASE]
#
# Uses podman or docker (override with CONTAINER_ENGINE=...).

set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
fedora=${FEDORA_VERSION:-45}
release=${CI_RELEASE:-0.0.local}

while [ $# -gt 0 ]; do
  case "$1" in
    --fedora)
      fedora=${2:?--fedora needs a version}
      shift 2
      ;;
    --release)
      release=${2:?--release needs a value}
      shift 2
      ;;
    -h|--help)
      sed -n '2,8p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [ -n "${CONTAINER_ENGINE:-}" ]; then
  engine=$CONTAINER_ENGINE
elif command -v podman >/dev/null 2>&1; then
  engine=podman
elif command -v docker >/dev/null 2>&1; then
  engine=docker
else
  echo "Install podman or docker, or set CONTAINER_ENGINE." >&2
  exit 1
fi

echo "Building with $engine on Fedora $fedora (release $release)"
"$engine" run --rm \
  --env CI_RELEASE="$release" \
  --volume "$repo:/work:z" \
  "fedora:$fedora" \
  bash -lc '
    set -e
    cd /work
    dnf -q -y --setopt=install_weak_deps=False install \
      rpm-build dnf-plugins-core git tar gzip findutils
    dnf -q -y --setopt=install_weak_deps=False builddep \
      packaging/rpm/p7m-extractor.spec
    packaging/rpm/build.sh
  '
