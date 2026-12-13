#!/bin/zsh
# Install the Carousel Studio runner on the studio Mac (the M3). Run from the hub repo:
#   zsh carousel-studio/install.sh
# Run it again after pulling a new version of the hub to update the copy.
# Installs the Python packages for the Mac's own Python, downloads the two face models
# (checked against known checksums), and starts the runner at login. Then open
# http://localhost:8767 to paste the keys.
set -e
HERE="${0:A:h}"
PY=/usr/bin/python3
DATA="$HOME/Library/Application Support/Anomaly Studio Hub/carousel-studio"
MODELS="$DATA/models"
mkdir -p "$MODELS" "$HOME/Library/LaunchAgents" "$DATA/logs"

if ! $PY -c "import sys" 2>/dev/null; then
  echo "This Mac's Python isn't installed yet. Run: xcode-select --install   then run this script again."; exit 1
fi
echo "1/4 Python packages (your user only)"
$PY -m pip install --user -q --upgrade faster-whisper opencv-python-headless pillow numpy "mediapipe==1.3.0" anthropic

echo "2/4 Face models"
fetch() {  # url file sha256
  if [[ -f "$MODELS/$2" ]] && [[ "$(shasum -a 256 "$MODELS/$2" | cut -d' ' -f1)" == "$3" ]]; then return; fi
  curl -sSfL -o "$MODELS/$2.part" "$1"
  if [[ "$(shasum -a 256 "$MODELS/$2.part" | cut -d' ' -f1)" != "$3" ]]; then
    rm -f "$MODELS/$2.part"; echo "Checksum mismatch for $2, not installed."; exit 1
  fi
  mv "$MODELS/$2.part" "$MODELS/$2"
}
fetch https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task \
  face_landmarker.task 64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff
fetch https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx \
  face_recognition_sface_2021dec.onnx 0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79

echo "3/4 Copy to ~/Applications and start at login"
# macOS keeps background apps out of the Desktop, so the runner runs from a copy (like MLS Studio).
APP="$HOME/Applications/Carousel Studio"
mkdir -p "$APP"
rsync -a --delete --exclude "__pycache__" "$HERE/" "$APP/carousel-studio/"
rsync -a --delete --exclude "__pycache__" "${HERE:h}/mls-studio/" "$APP/mls-studio/"
rsync -a --delete --exclude "__pycache__" "${HERE:h}/shared-connection/" "$APP/shared-connection/"
cp "${HERE:h}/carousels.html" "${HERE:h}/logomark.png" "${HERE:h}/logomark-white.png" "$APP/"   # page to try before it's live
PLIST="$HOME/Library/LaunchAgents/com.anomaly.carousel-studio.plist"
sed -e "s#__PY__#$PY#g" -e "s#__RUNNER__#$APP/carousel-studio/runner.py#g" -e "s#__LOGS__#$DATA/logs#g" \
  "$HERE/com.anomaly.carousel-studio.plist" > "$PLIST"
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"

echo "4/4 Settings"
sleep 3
open http://localhost:8767
echo "Done. On that page: Sign in with Google (info@ or daniel@), paste the Anthropic key, then restart:"
echo "  launchctl kickstart -k gui/$(id -u)/com.anomaly.carousel-studio"
