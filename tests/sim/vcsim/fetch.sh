#!/usr/bin/env bash
# [infra-S1] S1-Q0 — get the pinned vcsim binary (govmomi, see VERSION). Interface: tests/sim/vcsim/README.md.
#
#   fetch.sh [--auto | --release | --build] [--savemodel]
#   fetch.sh --print-path
#
# Prints the ABSOLUTE path of the vcsim binary as the LAST line of stdout (progress goes to stderr).
#   --auto        (default) VCSIM_BIN if set; else the cached binary; else the release tarball when VERSION has its
#                 SHA-256; else the module-proxy build.
#   --release     only the GitHub release tarball, verified against RELEASE_SHA256 of VERSION (exit 3 on a mismatch,
#                 exit 4 while the SHA-256 is still the TODO placeholder or the download fails).
#   --build       only the build from the Go module proxy with GOTOOLCHAIN pinned (exit 5 on failure).
#   --savemodel   additionally build tools/savemodel (govc's object.save, for models/regen.sh) and print its path
#                 as the last line instead.
#   --print-path  print the path the binary would have (VCSIM_BIN or the cache) and exit 0 if it exists, 1 if not.
#
# Environment:
#   VCSIM_BIN       an existing vcsim binary to use as is (e.g. a local build); nothing is downloaded.
#   VCSIM_CACHE     cache directory (default ${XDG_CACHE_HOME:-$HOME/.cache}/netmon-vcsim/<tag>); the binary is
#                   <cache>/bin/vcsim. Nothing is installed system-wide.
#   VCSIM_GO        the bootstrap go command for --build (default: go on PATH; needs Go >= 1.21 for GOTOOLCHAIN).
#   VCSIM_GOPROXY   module proxy for --build (default https://proxy.golang.org). GOSUMDB stays sum.golang.org.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
. "$HERE/VERSION"

MODE=auto
SAVEMODEL=0
PRINT_PATH=0
for arg in "$@"; do
  case "$arg" in
    --auto) MODE=auto ;;
    --release) MODE=release ;;
    --build) MODE=build ;;
    --savemodel) SAVEMODEL=1 ;;
    --print-path) PRINT_PATH=1 ;;
    -h | --help) sed -n '2,24p' "$0"; exit 0 ;;
    *) echo "fetch.sh: unknown argument: $arg" >&2; exit 2 ;;
  esac
done

CACHE="${VCSIM_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/netmon-vcsim/$GOVMOMI_TAG}"
CACHED_BIN="$CACHE/bin/vcsim"
log() { echo "fetch.sh: $*" >&2; }

is_vcsim() { # vcsim -h exits 2; match on its flag list (no pipe: SIGPIPE + pipefail)
  local help
  [ -x "$1" ] || return 1
  help="$("$1" -h 2>&1 || true)"
  case "$help" in *"-load"*) return 0 ;; *) return 1 ;; esac
}

if [ "$PRINT_PATH" = 1 ]; then
  if [ -n "${VCSIM_BIN:-}" ]; then echo "$VCSIM_BIN"; [ -x "$VCSIM_BIN" ]; exit $?; fi
  echo "$CACHED_BIN"
  [ -x "$CACHED_BIN" ]
  exit $?
fi

# --------------------------------------------------------------------------------------------------------------
# Go environment of the module-proxy build: everything inside the cache, toolchain pinned, checksum DB on.
go_env() {
  export GOTOOLCHAIN="$GO_TOOLCHAIN"
  export GOPATH="$CACHE/gopath" GOMODCACHE="$CACHE/gopath/pkg/mod" GOCACHE="$CACHE/gocache"
  export GOPROXY="${VCSIM_GOPROXY:-https://proxy.golang.org}" GOSUMDB=sum.golang.org
  export GOFLAGS= GONOSUMDB= GONOSUMCHECK= GONOSUMVERIFY= GOPRIVATE= GONOPROXY= GOINSECURE=
  export CGO_ENABLED=0 GO111MODULE=on GOENV=off
  GO="${VCSIM_GO:-go}"
  command -v "$GO" > /dev/null || { log "no 'go' command for the module-proxy build (set VCSIM_GO)"; exit 5; }
}

# Download one module version into the module cache (verified against sum.golang.org by go itself) and check its
# hash against the one pinned in VERSION. Prints the extracted directory.
download_module() { # module version expected_sum
  local json dir sum
  json="$(cd "$CACHE" && "$GO" mod download -json "$1@$2")" || { log "go mod download $1@$2 failed"; exit 5; }
  dir="$(printf '%s\n' "$json" | sed -n 's/^[[:space:]]*"Dir": "\(.*\)",\{0,1\}$/\1/p')"
  sum="$(printf '%s\n' "$json" | sed -n 's/^[[:space:]]*"Sum": "\(.*\)",\{0,1\}$/\1/p')"
  if [ "$sum" != "$3" ]; then log "module hash of $1@$2 is '$sum', VERSION pins '$3'"; exit 5; fi
  [ -d "$dir" ] || { log "module directory of $1@$2 missing"; exit 5; }
  echo "$dir"
}

# govmomi and the nested vcsim module side by side (vcsim's go.mod: replace github.com/vmware/govmomi => ../).
prepare_source() {
  local gdir vdir src="$CACHE/src"
  if [ -f "$src/.complete" ] && [ "$(cat "$src/.complete")" = "$GOVMOMI_COMMIT" ]; then return 0; fi
  mkdir -p "$CACHE"
  log "downloading $GOVMOMI_MODULE@$GOVMOMI_TAG and $VCSIM_MODULE@$VCSIM_MODULE_VERSION (toolchain $GO_TOOLCHAIN)"
  gdir="$(download_module "$GOVMOMI_MODULE" "$GOVMOMI_TAG" "$GOVMOMI_MODULE_SUM")"
  vdir="$(download_module "$VCSIM_MODULE" "$VCSIM_MODULE_VERSION" "$VCSIM_MODULE_SUM")"
  rm -rf "$src"
  mkdir -p "$src"
  cp -R "$gdir" "$src/govmomi"
  chmod -R u+w "$src/govmomi"
  rm -rf "$src/govmomi/vcsim"
  cp -R "$vdir" "$src/govmomi/vcsim"
  chmod -R u+w "$src/govmomi/vcsim"
  echo "$GOVMOMI_COMMIT" > "$src/.complete"
}

build_vcsim() {
  go_env
  prepare_source
  log "building vcsim ($GOVMOMI_TAG) with $GO_TOOLCHAIN"
  mkdir -p "$CACHE/bin"
  (cd "$CACHE/src/govmomi/vcsim" && "$GO" build -trimpath \
    -ldflags "-X main.buildVersion=$GOVMOMI_TAG -X main.buildCommit=$GOVMOMI_COMMIT" \
    -o "$CACHE/bin/vcsim.tmp" .) || { log "vcsim build failed"; exit 5; }
  mv -f "$CACHE/bin/vcsim.tmp" "$CACHED_BIN"
  echo "build $GOVMOMI_TAG $GO_TOOLCHAIN" > "$CACHE/bin/vcsim.origin"
  rm -rf "$CACHE/gocache" # build cache only (~400 MB); the module cache and toolchain stay for --savemodel
}

fetch_release() {
  case "$RELEASE_SHA256" in
    [0-9a-f]*) [ "${#RELEASE_SHA256}" = 64 ] || { log "RELEASE_SHA256 in VERSION is not 64 hex digits"; return 4; } ;;
    *) log "RELEASE_SHA256 in VERSION is still the placeholder (TODO for DevOps): release path unavailable"; return 4 ;;
  esac
  command -v curl > /dev/null || { log "curl missing"; return 4; }
  local dl
  dl="$(mktemp -d)"
  log "downloading $RELEASE_URL"
  if ! curl -fsSL --retry 3 --proto '=https' -o "$dl/$RELEASE_ASSET" "$RELEASE_URL"; then
    rm -rf "$dl"; log "download failed"; return 4
  fi
  local got
  got="$(sha256sum "$dl/$RELEASE_ASSET" | cut -d' ' -f1)"
  if [ "$got" != "$RELEASE_SHA256" ]; then
    rm -rf "$dl"; log "SHA-256 mismatch: got $got, VERSION pins $RELEASE_SHA256"; return 3
  fi
  mkdir -p "$dl/x" "$CACHE/bin"
  tar -xzf "$dl/$RELEASE_ASSET" -C "$dl/x" vcsim
  mv -f "$dl/x/vcsim" "$CACHED_BIN"
  chmod 0755 "$CACHED_BIN"
  echo "release $RELEASE_ASSET sha256=$got" > "$CACHE/bin/vcsim.origin"
  rm -rf "$dl"
}

build_savemodel() {
  go_env
  prepare_source
  local work="$CACHE/savemodel"
  rm -rf "$work"
  mkdir -p "$work" "$CACHE/bin"
  cp "$HERE/tools/savemodel/main.go" "$work/main.go"
  cat > "$work/go.mod" << EOF
module netmon.test/vcsim-savemodel

go 1.25.0

require github.com/vmware/govmomi v0.0.0-00010101000000-000000000000

replace github.com/vmware/govmomi => $CACHE/src/govmomi
EOF
  log "building vcsim-savemodel (object.save) from $GOVMOMI_TAG"
  (cd "$work" && GOFLAGS=-mod=mod "$GO" build -trimpath -o "$CACHE/bin/vcsim-savemodel" .) \
    || { log "savemodel build failed"; exit 5; }
  rm -rf "$CACHE/gocache"
}

# --------------------------------------------------------------------------------------------------------------
BIN=""
if [ -n "${VCSIM_BIN:-}" ] && [ "$MODE" = auto ]; then
  is_vcsim "$VCSIM_BIN" || { log "VCSIM_BIN=$VCSIM_BIN is not an executable vcsim"; exit 1; }
  BIN="$VCSIM_BIN"
  log "using VCSIM_BIN=$BIN (not downloaded, not checksummed here)"
elif [ "$MODE" = auto ] && is_vcsim "$CACHED_BIN"; then
  BIN="$CACHED_BIN"
  log "using cached $BIN ($(cat "$CACHE/bin/vcsim.origin" 2> /dev/null || echo 'origin unknown'))"
else
  case "$MODE" in
    release) fetch_release || exit $? ;;
    build) build_vcsim ;;
    auto)
      rc=0
      fetch_release || rc=$?
      if [ "$rc" = 3 ]; then exit 3; fi # a checksum mismatch is never papered over by a build
      if [ "$rc" != 0 ]; then log "falling back to the module-proxy build"; build_vcsim; fi
      ;;
  esac
  is_vcsim "$CACHED_BIN" || { log "no usable vcsim at $CACHED_BIN"; exit 5; }
  BIN="$CACHED_BIN"
fi

if [ "$SAVEMODEL" = 1 ]; then
  build_savemodel
  echo "$BIN" >&2
  echo "$CACHE/bin/vcsim-savemodel"
else
  echo "$BIN"
fi
