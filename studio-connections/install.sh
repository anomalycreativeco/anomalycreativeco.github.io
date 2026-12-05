#!/bin/zsh
# Install or update Studio Connections on this Mac (any studio Mac that runs hub apps).
# Run from the hub repo:   zsh studio-connections/install.sh
# Copies the service to ~/Applications/Studio Connections, starts it at login, and opens its page.
# The first time, it copies the keys and sign-ins MLS Studio and Carousel Studio already have on
# this Mac (they keep their copies). Nothing to pip-install: only macOS's own Python and openssl.
set -e
HERE="${0:A:h}"
PY=/usr/bin/python3
APP="$HOME/Applications/Studio Connections"
DATA="$HOME/Library/Application Support/Anomaly Studio Hub/connections"
if ! $PY -c "import sys" 2>/dev/null; then
  echo "This Mac's Python isn't installed yet. Run: xcode-select --install   then run this script again."; exit 1
fi
mkdir -p "$APP" "$DATA/logs" "$HOME/Library/LaunchAgents"
cp "$HERE/connections.py" "$HERE/service.py" "$APP/"
cp "${HERE:h}/carousel-studio/store.py" "$APP/"
PLIST="$HOME/Library/LaunchAgents/com.anomaly.studio-connections.plist"
sed -e "s#__PY__#$PY#g" -e "s#__SERVICE__#$APP/service.py#g" -e "s#__LOGS__#$DATA/logs#g" \
  "$HERE/com.anomaly.studio-connections.plist" > "$PLIST"
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
sleep 3
open http://localhost:8760
echo "Studio Connections is running. If the page says the Studio Hub isn't signed in, press Sign in with Google there (info@ or daniel@)."
echo "Everything else is managed from the Studio Hub: gear → Connections."
