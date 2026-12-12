#!/usr/bin/env bash
# The shard plan of the network-line E2E suite in CI (.github/workflows/e2e.yml, docs/conventions.md
# "E2E in CI"): which spec files of tests/e2e/specs run together in one `tests/e2e/run.sh` process.
#
#   e2e-shards.sh list N   the spec files of shard N (paths relative to tests/e2e, one per line)
#   e2e-shards.sh matrix   the shard numbers as a JSON list (the workflow's matrix)
#   e2e-shards.sh check    every numbered spec is in exactly one shard, no shard is empty
#
# Reproduce one shard locally:  tests/e2e/run.sh $(.github/scripts/e2e-shards.sh list 3)
#
# Why explicit groups and not `playwright --shard=i/N`: the specs of one run.sh process share one backend
# and database, and some depend on the data of earlier specs (23-34 share the discovery lab's devices,
# ports and templates and must run together; 24 skips "spec run out of order"). --shard cuts the ordered
# file list anywhere and balances by test COUNT, while the durations differ by two orders of magnitude
# (the 1.8.0 grouping specs 101-108 have 4-11 tests of 2-5 minutes in total each). A shard here is a
# contiguous range of spec numbers (the number before the first "-"), a union or a split of the ranges
# that are known to run standalone from a fresh database (the local batch runs 1-22, 23-34, 35-50, 51-70,
# 71-90, 91-105, 106+). Ranges are balanced by the measured per-file durations (local run of rel-1.8.1,
# minutes of Playwright time):
#   1: 01-22   ~10.0     2: 23-50   ~9.8      3: 51-70   ~11.9
#   4: 71-100  ~12.8     5: 101-105 ~16.7     6: 106-    ~14.4
# [1.10.0] part 2: 100-aws-flow-logs (shard 4, ~1.0 min) and 101-aws-flow-logs-cwl (shard 5, ~0.8 min; each
# restarts the backend twice) need the shared AWS mock of run.sh (E2E_PHASE3B=1, the default).
# [1.10.0 search] 118-aws-flow-records-upgrade (downgrade to the record store's parent revision + upgrade) must run
# before 119-aws-flow-records-store (stored records refuse that downgrade); both in shard 6, both need the AWS mock.
# 120-aws-flow-search and 121-aws-flow-rr-3343 (shard 6) need the AWS mock's flow-log and EC2 inventory stubs.
# Spec files without a leading number (e.g. the infrastructure line's i01-*) are not part of this plan.
# New specs land in the shard whose range contains their number; move a boundary when a shard grows.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SPECS="$HERE/../../tests/e2e/specs"

# shard ranges "FIRST LAST" (inclusive); the last one is open-ended
RANGES=("1 22" "23 50" "51 70" "71 100" "101 105" "106 99999")

numbered_specs() { # "N specs/FILE" per numbered spec file, sorted by name
  local f base
  for f in "$SPECS"/*.spec.ts; do
    base="${f##*/}"
    [[ "$base" =~ ^([0-9]+)- ]] || continue
    echo "$((10#${BASH_REMATCH[1]})) specs/$base"
  done
}

list() { # shard number (1-based)
  local idx=$(($1 - 1)) lo hi n path
  if [ "$idx" -lt 0 ] || [ "$idx" -ge "${#RANGES[@]}" ]; then
    echo "no shard $1 (1..${#RANGES[@]})" >&2
    exit 2
  fi
  read -r lo hi <<<"${RANGES[$idx]}"
  while read -r n path; do
    if [ "$n" -ge "$lo" ] && [ "$n" -le "$hi" ]; then echo "$path"; fi
  done < <(numbered_specs)
}

case "${1:-}" in
  list)
    list "${2:?shard number}"
    ;;
  matrix)
    seq -s, 1 "${#RANGES[@]}" | sed 's/.*/[&]/'
    ;;
  check)
    total=0
    for i in $(seq 1 "${#RANGES[@]}"); do
      c="$(list "$i" | wc -l)"
      echo "shard $i (${RANGES[$((i - 1))]}): $c spec files"
      [ "$c" -gt 0 ] || { echo "::error::e2e shard $i is empty"; exit 1; }
      total=$((total + c))
    done
    all="$(numbered_specs | wc -l)"
    dups="$(for i in $(seq 1 "${#RANGES[@]}"); do list "$i"; done | sort | uniq -d)"
    if [ -n "$dups" ]; then echo "::error::spec files in more than one shard: $dups"; exit 1; fi
    if [ "$total" -ne "$all" ]; then
      echo "::error::the shards cover $total of $all numbered spec files"; exit 1
    fi
    echo "all $all numbered spec files are in exactly one shard"
    ;;
  *)
    echo "usage: $0 list N | matrix | check" >&2
    exit 2
    ;;
esac
