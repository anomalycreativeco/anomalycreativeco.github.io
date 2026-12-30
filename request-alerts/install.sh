#!/bin/zsh
# Install Client Request Alerts on the studio Mac (the M3). Run from the hub repo:
#   zsh request-alerts/install.sh
# Run it again after pulling a new version of the hub to update the copy.
# It asks for no keys: it uses the studio key and the hub sign-in this Mac already has.
set -e
HERE="${0:A:h}"
APP="$HOME/Applications/Client Request Alerts"
DATA="$HOME/Library/Application Support/Anomaly Studio Hub/request-alerts"
mkdir -p "$APP" "$DATA/logs" "$HOME/Library/LaunchAgents"
cp "$HERE/runner.py" "${HERE:h}/captioning-bot/store.py" "${HERE:h}/shared-connection/studio_connect.py" "$APP/"
security find-generic-password -s anomaly-studio-hub.carousel-studio -a firebase_refresh >/dev/null 2>&1 || { echo "This Mac isn't signed in to the hub. Is this the studio M3?"; exit 1; }
/usr/bin/python3 "$APP/studio_connect.py" status
PLIST="$HOME/Library/LaunchAgents/com.anomaly.request-alerts.plist"
sed -e "s#__RUNNER__#$APP/runner.py#g" -e "s#__LOGS__#$DATA/logs#g" "$HERE/com.anomaly.request-alerts.plist" > "$PLIST"
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
sleep 3
tail -2 "$DATA/logs/runner.log"
echo "Done. Set the channel in the Studio Hub: gear, Connections, Client requests."
