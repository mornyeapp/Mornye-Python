#!/usr/bin/env bash
# Builds Mornye's Flatpak bundle from Mornye's wheel.
#
#   bash packaging/linux/package_flatpak.sh <mornye.whl> <version> <output.flatpak>
#
# <mornye.whl> is the package built from this checkout (`pip wheel --no-deps
# .`), installed with its dependencies onto the GNOME runtime's Python;
# <version> is the release tag (v2.2.9) and <output.flatpak> the bundle to
# write. Needs flatpak; flatpak-builder, the runtime and the SDK come from
# Flathub. Install the result with:
#
#   flatpak install --user Mornye-Linux-x86_64.flatpak
#
# and Mornye is in the application menu.
set -euo pipefail

usage() {
  echo "Usage: bash packaging/linux/package_flatpak.sh <mornye.whl> <version> <output.flatpak>" >&2
  exit 1
}
[ "$#" -eq 3 ] || usage
WHEEL="$1"
VERSION="${2#v}"
OUTPUT="$3"
case "$WHEEL" in
  *.whl) [ -f "$WHEEL" ] || { echo "No wheel at $WHEEL" >&2; exit 1; } ;;
  *) echo "Not a wheel: $WHEEL" >&2; exit 1 ;;
esac

APP_ID="app.mornye.Mornye"
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SRC="$HERE/flatpak"
WORK="$ROOT/build/flatpak"
TREE="$WORK/tree"
ICON="$ROOT/build/icons/mornye.png"
[ -f "$ICON" ] || python "$ROOT/packaging/make_icons.py"

# A fresh tree each time (build/flatpak is this script's own folder).
rm -rf "$WORK/tree" "$WORK/app" "$WORK/repo"
mkdir -p "$TREE/wheels" "$TREE/bin" "$TREE/share/applications" "$TREE/share/metainfo"
cp "$WHEEL" "$TREE/wheels/"
install -m755 "$SRC/mornye.sh" "$TREE/bin/mornye"
install -m644 "$SRC/$APP_ID.desktop" "$TREE/share/applications/$APP_ID.desktop"

# The release being built, for software centers.
python - "$SRC/$APP_ID.metainfo.xml" "$TREE/share/metainfo/$APP_ID.metainfo.xml" "$VERSION" <<'PY'
import datetime
import sys

source, target, version = sys.argv[1:]
text = open(source, encoding="utf-8").read()
today = datetime.date.today().isoformat()
release = f'  <releases>\n    <release version="{version}" date="{today}"/>\n  </releases>\n'
open(target, "w", encoding="utf-8").write(text.replace("</component>", release + "</component>"))
PY

# The icon at the sizes desktops look for.
python - "$ICON" "$TREE/share/icons/hicolor" "$APP_ID" <<'PY'
import sys
from pathlib import Path

from PIL import Image

icon, base, app_id = sys.argv[1:]
image = Image.open(icon).convert("RGBA")
for size in (512, 256, 128, 64, 48, 32):
    out = Path(base) / f"{size}x{size}" / "apps" / f"{app_id}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    image.resize((size, size), Image.LANCZOS).save(out)
PY

cp "$SRC/$APP_ID.yml" "$WORK/"
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
# Flathub's own flatpak-builder, not the distribution's: the one Ubuntu
# 22.04 ships (1.2) still runs appstream-compose, which the 24.08 SDK no
# longer has ("execvp appstream-compose: No such file or directory").
# FLATPAK_BUILDER picks another, e.g. FLATPAK_BUILDER=flatpak-builder.
if [ -n "${FLATPAK_BUILDER:-}" ]; then
  read -ra BUILDER <<<"$FLATPAK_BUILDER"
else
  flatpak install --user -y --noninteractive flathub org.flatpak.Builder
  BUILDER=(flatpak run org.flatpak.Builder)
fi
# The runtime and SDK installed from here, not by the builder: from its
# sandbox it asks the host's flatpak over the session bus, which a CI runner
# does not have ("Cannot autolaunch D-Bus without X11 $DISPLAY").
manifest_value() {
  sed -n "s/^$1: *'\{0,1\}\([^']*\)'\{0,1\} *$/\1/p" "$SRC/$APP_ID.yml"
}
RUNTIME_VERSION="$(manifest_value runtime-version)"
flatpak install --user -y --noninteractive flathub \
  "$(manifest_value runtime)//$RUNTIME_VERSION" "$(manifest_value sdk)//$RUNTIME_VERSION"
"${BUILDER[@]}" --user --install-deps-from=flathub --disable-rofiles-fuse \
  --state-dir="$ROOT/build/flatpak-builder" --repo="$WORK/repo" --force-clean \
  "$WORK/app" "$WORK/$APP_ID.yml"
mkdir -p "$(dirname "$OUTPUT")"
flatpak build-bundle \
  --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
  "$WORK/repo" "$OUTPUT" "$APP_ID"
echo "Created $OUTPUT"
