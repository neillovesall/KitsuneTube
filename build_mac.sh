#!/usr/bin/env bash
set -euo pipefail

echo "=== Building KitsuneTube for macOS ==="
python3 -m pip install --upgrade pip -q
python3 -m pip install -r requirements.txt -q

# Convert icon PNG -> native macOS .icns for Dock/Finder
ICON_ARG="--icon kitsunetube.ico"
if [ -f "assets/kitsunetube_icon.png" ]; then
  python3 -c "from PIL import Image; Image.open('assets/kitsunetube_icon.png').convert('RGBA').save('kitsunetube.icns', format='ICNS')" && ICON_ARG="--icon kitsunetube.icns" || true
fi

# Build standalone GUI .app (no Terminal window on launch)
pyinstaller --noconfirm --clean --windowed \
  --name KitsuneTube \
  $ICON_ARG \
  --add-data "assets:assets" \
  --hidden-import bs4 \
  --hidden-import PySide6.QtSvg \
  --hidden-import PySide6.QtMultimedia \
  --hidden-import PySide6.QtMultimediaWidgets \
  --hidden-import truststore \
  --hidden-import PIL.Image \
  --hidden-import Crypto.Cipher.AES \
  --osx-bundle-identifier "app.kitsunetube.client" \
  main.py

# Ad-hoc sign (required for Apple Silicon Macs to launch without "damaged" error!)
echo "=== Ad-hoc signing KitsuneTube.app ==="
xattr -cr dist/KitsuneTube.app || true
codesign --force --deep --sign - dist/KitsuneTube.app

# Build drag-to-Applications .dmg installer AND zip
echo "=== Packaging KitsuneTube-macOS.dmg & .zip ==="
cd dist
rm -rf dmg_stage KitsuneTube-macOS.dmg KitsuneTube-macOS.zip
mkdir -p dmg_stage
cp -R KitsuneTube.app dmg_stage/
ln -s /Applications dmg_stage/Applications
hdiutil create -volname "KitsuneTube" -srcfolder dmg_stage -ov -format UDZO KitsuneTube-macOS.dmg
rm -rf dmg_stage
ditto -c -k --sequesterRsrc --keepParent KitsuneTube.app KitsuneTube-macOS.zip
echo "DONE: dist/KitsuneTube-macOS.dmg and dist/KitsuneTube-macOS.zip"
