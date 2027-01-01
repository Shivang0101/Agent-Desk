#!/usr/bin/env bash
# The crowd test: the setup of the small server, on this machine, with made-up people and a pretend AI. Needs Linux with Docker,
# root for the memory limit, and images of the version (VERSION, from `docker build`). It has its own name, passwords and data,
# and touches no other Agent Desk on this machine.
#
#   sudo VERSION=local bash local/crowd/crowd.sh up            start it, with MEMORY_MB=650 and CPUS=2 for all parts together
#   python local/crowd/crowd.py --people 50                    let 50 people work with it, and measure
#   sudo VERSION=local bash local/crowd/crowd.sh down          stop it and delete its data
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
state=${STATE:-/tmp/desk-crowd}
export VERSION=${VERSION:-local}
compose() {
  docker compose --project-name desk-crowd --env-file "$state/env" --project-directory "$here/../../server" \
    --file "$here/../../server/compose.yaml" --file "$state/crowd.yaml" "$@"
}

limit() { # MEMORY_MB and CPUS for everything together, as on one small server
  local memory=$((${MEMORY_MB:-650} * 1048576)) cpus=${CPUS:-2}
  if [[ -e /sys/fs/cgroup/cgroup.controllers ]]; then
    mkdir -p /sys/fs/cgroup/desk-crowd
    echo "$memory" >/sys/fs/cgroup/desk-crowd/memory.max
    awk -v c="$cpus" 'BEGIN { printf "%d 100000\n", c * 100000 }' >/sys/fs/cgroup/desk-crowd/cpu.max
  else
    mkdir -p /sys/fs/cgroup/{memory,cpu}/desk-crowd
    echo "$memory" >/sys/fs/cgroup/memory/desk-crowd/memory.limit_in_bytes
    awk -v c="$cpus" 'BEGIN { printf "%d\n", c * 100000 }' >/sys/fs/cgroup/cpu/desk-crowd/cpu.cfs_quota_us
  fi
}

case ${1:-} in
  up)
    mkdir -p "$state"
    if [[ ! -f $state/env ]]; then
      secret() { openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n'; }
      {
        echo "SITE=localhost"
        echo "MASTER_KEY=$(secret)="
        for name in INTERNAL_TOKEN POSTGRES_PASSWORD APP_OWNER_PASSWORD APP_API_PASSWORD APP_WORKER_PASSWORD APP_GUARD_PASSWORD; do
          echo "$name=$(secret)"
        done
      } >"$state/env"
    fi
    sed "s#\\.:/crowd:ro#$here:/crowd:ro#" "$here/compose.yaml" >"$state/crowd.yaml" # paths count from server/
    limit
    compose up --detach --wait postgres
    compose run --rm database-roles
    compose run --rm migrate
    compose up --detach
    compose run --rm --no-deps -T migrate python -m app.cli create-workspace "Crowd" Olive --examples | grep -o 'join#.*' >"$state/owner"
    echo "Ready. The owner's invitation is in $state/owner"
    ;;
  limit) limit ;;
  compose) compose "${@:2}" ;;
  down)
    compose down --volumes --remove-orphans
    rm -rf "$state"
    ;;
  *) sed -n '2,9p' "${BASH_SOURCE[0]}" ;;
esac
