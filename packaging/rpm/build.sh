#!/usr/bin/env bash
# Build the application RPM and SRPM.  Run from a checkout on Fedora with the
# spec's BuildRequires installed (packaging/rpm/build-in-container.sh sets up a
# disposable Fedora container for you).
#
#   packaging/rpm/build.sh [OUTPUT_DIRECTORY]
#
# CI_RELEASE overrides the RPM release; it defaults to 0.0.local.  The
# workflow uses 0.<run-number>.g<commit> for snapshots of main.

set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
topdir=${1:-"$repo/build/rpm"}
spec="$repo/packaging/rpm/p7m-extractor.spec"

cd "$repo"
mkdir -p "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
topdir=$(cd "$topdir" && pwd)

version=$(sed -n 's/^__version__ = "\([^"]*\)"/\1/p' src/p7m_extractor/__init__.py)
spec_version=$(sed -n 's/^%global app_version //p' "$spec")
if [ -z "$version" ] || [ "$version" != "$spec_version" ]; then
  echo "Version mismatch: source has '$version', spec has '$spec_version'." >&2
  exit 1
fi

archive="$topdir/SOURCES/p7m-extractor-$version.tar.gz"
file_list=$(mktemp)
trap 'rm -f "$file_list"' EXIT

# Include tracked and new non-ignored files, so a developer can try a build
# before committing.  (CI checks out a clean commit, where this is just the
# tracked tree.)
while IFS= read -r -d '' path; do
  if [ -e "$path" ] || [ -L "$path" ]; then
    printf '%s\0' "$path" >>"$file_list"
  fi
done < <(git ls-files -z --cached --others --exclude-standard)

tar --create --gzip --file="$archive" \
  --directory="$repo" \
  --null --files-from="$file_list" \
  --transform="s,^,p7m-extractor-$version/,"

"$repo/packaging/rpm/fetch-sources.sh" "$topdir/SOURCES"

ci_release=${CI_RELEASE:-0.0.local}
export SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)
rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "ci_release $ci_release" \
  "$spec"

find "$topdir/RPMS" "$topdir/SRPMS" -type f -name '*.rpm' -print | sort
