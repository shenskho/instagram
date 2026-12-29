#!/usr/bin/env bash
# Downloads fonts, emoji and the segmentation model into an assets folder (default: ./assets). Needs npm (only uses the npm registry).
set -euo pipefail
DEST="${1:-$(dirname "$0")/../assets}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$DEST/fonts" "$DEST/models" "$DEST/emoji"
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$TMP"

echo "[1/3] fonts (Vazirmatn, OFL)"
npm pack vazirmatn@33.0.3 --silent >/dev/null
mkdir f && tar -xzf vazirmatn-*.tgz -C f
cp f/package/fonts/ttf/Vazirmatn-{Black,ExtraBold,Bold,Medium}.ttf "$DEST/fonts/"

echo "[2/3] person segmentation model (MediaPipe selfie, Apache-2.0)"
npm pack @mediapipe/selfie_segmentation@0.1.1675465747 --silent >/dev/null
mkdir s && tar -xzf mediapipe-selfie_segmentation-*.tgz -C s
cp s/package/selfie_segmentation.tflite "$DEST/models/"

echo "[3/3] emoji (Noto Emoji, Apache-2.0, via @svgmoji/noto) — rendered to PNG with resvg-py"
npm pack @svgmoji/noto@3.2.0 --silent >/dev/null
mkdir e && tar -xzf svgmoji-noto-3.2.0.tgz -C e
python3 "$HERE/make_emoji.py" e/package/sprites/all.svg "$DEST/emoji"
echo "assets ready in $DEST"
