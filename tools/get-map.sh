#!/usr/bin/env bash
# Downloads the map for your area into map/. Without it the server runs, too, just without a map and place names.
# Usage: tools/get-map.sh WEST,SOUTH,EAST,NORTH [folder]      for example: tools/get-map.sh -24.6,63.2,-13.4,66.6
# A country takes some GB. Needs docker, or the command pmtiles (github.com/protomaps/go-pmtiles).
set -euo pipefail
box=${1:?"west,south,east,north, for example -24.6,63.2,-13.4,66.6"}
folder=$(cd "${2:-$(dirname "$0")/../map}" && pwd)
site=https://build.protomaps.com
for days in 0 1 2 3 4 5 6; do # only the builds of the last days exist
  build=$(date -u -d "@$(($(date +%s) - days * 86400))" +%Y%m%d 2> /dev/null || date -u -r "$(($(date +%s) - days * 86400))" +%Y%m%d)
  curl -fsIL -m 20 -o /dev/null "$site/$build.pmtiles" && break
  build=
done
[ -n "$build" ] || { echo "No map build found at $site"; exit 1; }
mkdir -p "$folder/.new"
trap 'rm -rf "$folder/.new"' EXIT
echo "Map of $build, area $box"
if command -v pmtiles > /dev/null; then
  pmtiles extract "$site/$build.pmtiles" "$folder/.new/map.pmtiles" --bbox="$box" --maxzoom="${MAXZOOM:-14}"
else
  docker run --rm --user "$(id -u):$(id -g)" -v "$folder/.new:/out" protomaps/go-pmtiles extract "$site/$build.pmtiles" /out/map.pmtiles --bbox="$box" --maxzoom="${MAXZOOM:-14}"
fi
mv "$folder/.new/map.pmtiles" "$folder/map.pmtiles"
echo "Done. Restart the server to use it: docker restart local-connect"
