#!/usr/bin/env bash
set -euo pipefail

echo "=== Building KitsuneTube for macOS ==="
python3 -m pip install --upgrade pip -q
python3 -m pip install -r requirements.txt -q

# Build macOS .app bundle
pyinstaller --noconfirm --clean --windowed \
  --name KitsuneTube \
  --icon kitsunetube.ico \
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

echo "=== Packaging KitsuneTube-macOS.zip ==="
cd dist
rm -f KitsuneTube-macOS.zip
ditto -c -k --sequesterRsrc --keepParent KitsuneTube.app KitsuneTube-macOS.zip
echo "DONE: dist/KitsuneTube.app and dist/KitsuneTube-macOS.zip"
echo "Note: First launch on Mac may need: xattr -cr /Applications/KitsuneTube.app"
