#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
output_dir="${1:-$root/dist}"
version=$(python3 - "$root/pyproject.toml" <<'PY'
import sys
import tomllib

with open(sys.argv[1], "rb") as handle:
    print(tomllib.load(handle)["project"]["version"])
PY
)

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
pkg="$work/noticer"

install -d \
    "$pkg/DEBIAN" \
    "$pkg/opt/noticer/lib" \
    "$pkg/usr/bin" \
    "$pkg/lib/systemd/system" \
    "$pkg/usr/share/doc/noticer"

python3 -m pip install --quiet --no-compile --target "$pkg/opt/noticer/lib" "$root"
rm -rf "$pkg/opt/noticer/lib/bin"
find "$pkg/opt/noticer/lib" -name '*.so' -delete
find "$pkg/opt/noticer/lib" -name '__pycache__' -type d -prune -exec rm -rf {} +

install -m 0755 "$root/packaging/noticer" "$pkg/usr/bin/noticer"
install -m 0644 "$root/deploy/noticer.service" \
    "$pkg/lib/systemd/system/noticer.service"
install -m 0644 "$root/README.md" "$pkg/usr/share/doc/noticer/README.md"
install -m 0755 "$root/packaging/postinst" "$pkg/DEBIAN/postinst"
install -m 0755 "$root/packaging/prerm" "$pkg/DEBIAN/prerm"
install -m 0755 "$root/packaging/postrm" "$pkg/DEBIAN/postrm"

installed_size=$(du -sk "$pkg/opt" "$pkg/usr" "$pkg/lib" | awk '{sum += $1} END {print sum}')
cat > "$pkg/DEBIAN/control" <<EOF
Package: noticer
Version: $version
Section: video
Priority: optional
Architecture: all
Depends: python3 (>= 3.12), python3-picamera2, python3-numpy, python3-pil, ffmpeg
Installed-Size: $installed_size
Maintainer: americanjeff <americanjeff@users.noreply.github.com>
Homepage: https://github.com/americanjeff/noticer
Description: Camera live view, motion clips, and history retention for Raspberry Pi
 noticer provides a web interface with a live MJPEG view, motion-triggered
 H.264 recordings, clip history, and support for Raspberry Pi and USB cameras.
EOF

mkdir -p "$output_dir"
output="$output_dir/noticer_${version}_all.deb"
dpkg-deb --root-owner-group --build "$pkg" "$output" >/dev/null
echo "$output"
