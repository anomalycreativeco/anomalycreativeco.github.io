#!/bin/zsh
# Install the Captioning Bot runner on the studio Mac (the M3). Run from the hub repo:
#   zsh captioning-bot/install.sh
# Run it again after pulling a new version of the hub to update the copy.
# It copies the runner to ~/Applications (macOS keeps background apps out of the Desktop),
# builds FFmpeg from its official source if this Mac doesn't have the bot's copy yet, and
# starts the runner at login. It asks for no keys: those come from Studio Connections.
set -e
HERE="${0:A:h}"
PY=/usr/bin/python3
APP="$HOME/Applications/Captioning Bot"
DATA="$HOME/Library/Application Support/Anomaly Studio Hub/captioning-bot"
mkdir -p "$APP/captioning-bot" "$DATA/logs" "$HOME/Library/LaunchAgents"

echo "1/4 Python packages (your user only)"
$PY -c "import faster_whisper, PIL, anthropic" 2>/dev/null || $PY -m pip install --user -q --upgrade faster-whisper pillow anthropic

echo "2/4 Copy to ~/Applications"
rsync -a --delete --exclude "__pycache__" --exclude "bin" "$HERE/" "$APP/captioning-bot/"
cp "${HERE:h}/shared-connection/studio_connect.py" "$APP/captioning-bot/"   # the Shared Connection client
cp "${HERE:h}/captions.html" "${HERE:h}/logomark.png" "${HERE:h}/logomark-white.png" "$APP/"

echo "3/4 FFmpeg"
if [[ ! -x "$APP/captioning-bot/bin/ffmpeg" ]]; then
  WORK=$(mktemp -d)
  zsh "$HERE/ffmpeg/build.sh" "$WORK" "${HERE:h}/content-grabber/ffmpeg/source/ffmpeg-9.1.tar.xz" "$APP/captioning-bot/bin"
  rm -rf "$WORK"
fi

echo "4/4 Start at login"
PLIST="$HOME/Library/LaunchAgents/com.anomaly.captioning-bot.plist"
sed -e "s#__RUNNER__#$APP/captioning-bot/runner.py#g" -e "s#__LOGS__#$DATA/logs#g" "$HERE/com.anomaly.captioning-bot.plist" > "$PLIST"
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
sleep 3
curl -s http://localhost:8769/health && echo "\nDone. The Captioning Bot is running. Open it in the Studio Hub (Post > Captioning Bot)."
