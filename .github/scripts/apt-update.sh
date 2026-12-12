#!/usr/bin/env bash
# `apt-get update` that survives a third-party apt source going away on a hosted runner.
#
# Seen 2026-12-11: packages.microsoft.com answered 403 for the runner image's
# microsoft-prod list ("... is no longer signed", exit 100), failing a backend shard before any
# test ran. The default mode is for steps that install only Ubuntu-archive packages (krb5), so a
# failing third-party list is not needed there. Steps: up to 3 tries with backoff (a passing
# blip changes nothing); if it still fails, every list under /etc/apt/sources.list.d that is
# not the Ubuntu archive is renamed to *.disabled (each one named in a ::warning::) and apt
# updates once more. A failure of the Ubuntu archive itself still fails the step.
#
# --strict: for a job that installs (or may install) from a third-party list, e.g. Microsoft
# packages: never disable a list; after the 3 tries fail with an explicit ::error:: instead of a
# later, misleading "Unable to locate package".
#
# --only-ubuntu: for a job whose later steps also run `apt-get update` themselves (Playwright's
# `install --with-deps`) and install only Ubuntu-archive packages: the third-party lists are
# disabled up front, for the rest of the job (each named in a ::warning::), so no later update
# can fail on them (seen 2026-12-12, e2e network shard 6/6 of 08307736: Playwright's own
# apt-get update hit the same 403 after this script had passed).
#
# usage: apt-update.sh [--strict | --only-ubuntu]
set -uo pipefail

strict=0
only_ubuntu=0
case "${1:-}" in
  --strict) strict=1 ;;
  --only-ubuntu) only_ubuntu=1 ;;
  "") ;;
  *) echo "usage: $0 [--strict | --only-ubuntu]" >&2; exit 2 ;;
esac

shopt -s nullglob
# the lists that are not the Ubuntu archive (its mirrors and keyring count as the archive)
third_party() {
  for f in /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do
    grep -qE '\.ubuntu\.com|apt-mirrors|ubuntu-archive-keyring' "$f" || echo "$f"
  done
}

if [ "$only_ubuntu" -eq 1 ]; then
  for f in $(third_party); do
    sudo mv "$f" "$f.disabled"
    echo "::warning::--only-ubuntu: disabled the third-party apt source $f for this job"
  done
fi

for i in 1 2 3; do
  if sudo apt-get update -q; then exit 0; fi
  [ "$i" -lt 3 ] && sleep $((i * 10))
done

if [ "$strict" -eq 1 ]; then
  echo "::error::apt-get update failed 3 times (--strict: third-party apt sources are needed here, none disabled)"
  exit 1
fi

disabled=()
for f in $(third_party); do
  sudo mv "$f" "$f.disabled"
  disabled+=("$f")
  echo "::warning::apt-get update kept failing; disabled the third-party apt source $f"
done
[ "${#disabled[@]}" -gt 0 ] || { echo "::error::apt-get update failed and no third-party source to disable"; exit 1; }
sudo apt-get update -q
