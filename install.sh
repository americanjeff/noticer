#!/bin/sh
set -eu

repo="${NOTICER_REPO:-americanjeff/noticer}"
if [ "$#" -gt 0 ] && [ -n "$1" ]; then
    api_url="https://api.github.com/repos/$repo/releases/tags/v${1#v}"
else
    api_url="https://api.github.com/repos/$repo/releases/latest"
fi

if ! command -v curl >/dev/null 2>&1; then
    echo "noticer: curl is required" >&2
    exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
    echo "noticer: python3 is required" >&2
    exit 1
fi
if [ "$(id -u)" -ne 0 ] && ! command -v sudo >/dev/null 2>&1; then
    echo "noticer: run as root or install sudo" >&2
    exit 1
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

curl -fsSL -H "Accept: application/vnd.github+json" "$api_url" -o "$work/release.json"
asset_url=$(python3 - "$work/release.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    release = json.load(handle)
for asset in release.get("assets", []):
    name = asset.get("name", "")
    if name.startswith("noticer_") and name.endswith(".deb"):
        print(asset["browser_download_url"])
        break
PY
)
if [ -z "$asset_url" ]; then
    echo "noticer: no .deb package found in the GitHub release" >&2
    exit 1
fi

deb="$work/${asset_url##*/}"
curl -fL "$asset_url" -o "$deb"

if [ "$(id -u)" -eq 0 ]; then
    apt-get update -qq
    apt-get install -y "$deb"
else
    sudo apt-get update -qq
    sudo apt-get install -y "$deb"
fi
