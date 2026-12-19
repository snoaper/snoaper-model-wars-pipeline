#!/bin/sh
# Builds "Snoaper Model Wars Pipeline.app" and installs it in ~/Applications. Run from anywhere: ./app/build.sh
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(cd "$HERE/.." && pwd)"
BUILD="$(mktemp -d "${TMPDIR:-/tmp}/mwp-app.XXXXXX")"
NAME="Snoaper Model Wars Pipeline"
APP="$BUILD/$NAME.app"
DEST="$HOME/Applications"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" "$DEST"

/usr/bin/swiftc -O -o "$APP/Contents/MacOS/$NAME" "$HERE/ModelWarsPipeline.swift" -framework Cocoa -framework WebKit

/usr/bin/swiftc -O -o "$BUILD/icon" "$HERE/icon.swift" -framework Cocoa
"$BUILD/icon" "$BUILD/icon.png"
mkdir "$BUILD/AppIcon.iconset"
for s in 16 32 128 256 512; do
  /usr/bin/sips -z $s $s "$BUILD/icon.png" --out "$BUILD/AppIcon.iconset/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2))
  /usr/bin/sips -z $d $d "$BUILD/icon.png" --out "$BUILD/AppIcon.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
/usr/bin/iconutil -c icns "$BUILD/AppIcon.iconset" -o "$APP/Contents/Resources/AppIcon.icns"

/usr/bin/python3 -I - "$APP/Contents/Info.plist" "$PROJECT" "$NAME" <<'PY'
import plistlib, sys
plistlib.dump({
    "CFBundleName": sys.argv[3], "CFBundleDisplayName": sys.argv[3],
    "CFBundleIdentifier": "uk.snoaper.model-wars-pipeline", "CFBundleExecutable": sys.argv[3],
    "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1.0", "CFBundleVersion": "1",
    "CFBundleIconFile": "AppIcon", "LSMinimumSystemVersion": "13.0", "NSHighResolutionCapable": True,
    "LSApplicationCategoryType": "public.app-category.developer-tools",
    "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    "MWPProjectPath": sys.argv[2],
}, open(sys.argv[1], "wb"))
PY
/usr/bin/codesign --force --sign - "$APP" >/dev/null 2>&1
rm -rf "$DEST/$NAME.app"
/usr/bin/ditto "$APP" "$DEST/$NAME.app"
rm -rf "$DEST/Model Wars Pipeline.app"   # the app's name before 19 December 2026
rm -rf "$BUILD"
echo "installed: $DEST/$NAME.app"
