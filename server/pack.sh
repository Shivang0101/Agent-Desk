#!/usr/bin/env bash
# Builds both images and puts them in one file with everything else that the server needs: pack.sh VERSION FILE
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
version=$1 file=$2
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
for part in backend console; do
  docker build --quiet --provenance=false --tag "agent-desk-$part:$version" "$part" >/dev/null
done
docker save "agent-desk-backend:$version" "agent-desk-console:$version" | gzip -6 >"$work/images.tar.gz"
tar -cf "$file" -C "$work" images.tar.gz -C "$PWD" server local/elasticmq.conf
echo "$file: $(du -h "$file" | cut -f1)"
