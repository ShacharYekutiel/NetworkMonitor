#!/usr/bin/env bash
# Make sure apt can install the given packages; run after `apt-get update`, before `apt-get install`.
#
# Seen twice on hosted runners (2026-12-09): an image whose apt sources held only
# packages.microsoft.com and no Ubuntu archive, so `apt-get install libkrb5-dev ...` failed with
# "Unable to locate package" (exit 100). On a healthy runner every package already has a
# candidate and this script changes nothing. Otherwise it adds the Ubuntu archive for the
# runner's own release (VERSION_CODENAME from /etc/os-release; signed by the image's
# ubuntu-archive-keyring), updates once more, and fails with a clear message if a package still
# has no candidate.
#
# usage: apt-ensure-candidates.sh pkg [pkg ...]
set -euo pipefail

[ "$#" -gt 0 ] || { echo "usage: $0 package [package ...]" >&2; exit 2; }

missing() {
  local out=()
  for p in "$@"; do
    cand="$(apt-cache policy "$p" 2>/dev/null | awk '/Candidate:/ {print $2; exit}')"
    if [ -z "$cand" ] || [ "$cand" = "(none)" ]; then out+=("$p"); fi
  done
  echo "${out[*]:-}"
}

gone="$(missing "$@")"
[ -z "$gone" ] && exit 0

echo "::warning::apt has no candidate for: $gone — adding the Ubuntu archive for this runner"
# shellcheck disable=SC1090,SC1091  # the release file is the runner's own (overridable in tests)
. "${OS_RELEASE:-/etc/os-release}"
codename="${VERSION_CODENAME:-${UBUNTU_CODENAME:-}}"
if [ "${ID:-}" != "ubuntu" ] || [ -z "$codename" ]; then
  echo "::error::cannot add the Ubuntu archive: this runner is '${ID:-unknown}' with no Ubuntu codename (packages without a candidate: $gone)" >&2
  exit 1
fi
case "$(dpkg --print-architecture)" in
  amd64 | i386) main=http://archive.ubuntu.com/ubuntu; sec=http://security.ubuntu.com/ubuntu ;;
  *) main=http://ports.ubuntu.com/ubuntu-ports; sec=http://ports.ubuntu.com/ubuntu-ports ;;
esac
keyring="${UBUNTU_KEYRING:-/usr/share/keyrings/ubuntu-archive-keyring.gpg}"
[ -s "$keyring" ] || { echo "::error::$keyring is missing: cannot add a signed Ubuntu archive" >&2; exit 1; }
sudo tee "${APT_SOURCES_DIR:-/etc/apt/sources.list.d}/netmon-ubuntu-archive.sources" >/dev/null <<EOF
Types: deb
URIs: $main
Suites: $codename $codename-updates
Components: main universe
Signed-By: $keyring

Types: deb
URIs: $sec
Suites: $codename-security
Components: main universe
Signed-By: $keyring
EOF
sudo apt-get update -q

gone="$(missing "$@")"
if [ -n "$gone" ]; then
  echo "::error::still no apt candidate after adding the Ubuntu archive ($codename): $gone" >&2
  exit 1
fi
echo "apt: Ubuntu archive ($codename) added; every package has a candidate"
