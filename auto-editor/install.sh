#!/bin/zsh
# Install the Cody (Auto Editor) runner on the studio Mac (the M3). Run from the hub repo:
#   zsh auto-editor/install.sh
# Run it again after pulling a new version of the hub to update the copy.
# It copies the runner to ~/Applications (macOS keeps background apps out of the Desktop), with the
# Captioning Bot's engine beside it (the same code, not a second version), builds this app's own
# FFmpeg from the official source if this Mac doesn't have it yet, and starts the runner at login.
# It asks for no keys: those come from the Shared Connection and the Keychain, as for the Captioning Bot.
set -e
HERE="${0:A:h}"
REPO="${HERE:h}"
PY=/usr/bin/python3
APP="$HOME/Applications/Auto Editor"
DATA="$HOME/Library/Application Support/Anomaly Studio Hub/auto-editor"
mkdir -p "$APP/auto-editor" "$APP/captioning-bot" "$DATA/logs" "$HOME/Library/LaunchAgents"
T9WORK="/Volumes/T9/Studio Hub/Cody"      # every working file lives on the T9 drive; nothing is made under /Volumes when it is unplugged
OLDWORK="$HOME/Movies/Auto Editor"

echo "1/4 Python packages (your user only)"
$PY -c "import faster_whisper, PIL, anthropic" 2>/dev/null || $PY -m pip install --user -q --upgrade faster-whisper pillow anthropic

echo "2/4 Copy to ~/Applications"
rsync -a --delete --exclude "__pycache__" --exclude "bin" "$HERE/" "$APP/auto-editor/"
rsync -a --delete --exclude "__pycache__" --exclude "bin" --exclude "ffmpeg" "$REPO/captioning-bot/" "$APP/captioning-bot/"
cp "$REPO/shared-connection/studio_connect.py" "$APP/captioning-bot/"   # the Shared Connection client
cp "$REPO/cody.html" "$REPO/logomark.png" "$REPO/logomark-white.png" "$APP/"

echo "3/4 FFmpeg (this app's own build; the Captioning Bot's is not touched)"
if [[ ! -x "$APP/auto-editor/bin/ffmpeg" ]]; then
  WORK=$(mktemp -d)
  zsh "$HERE/ffmpeg/build.sh" "$WORK" "$REPO/content-grabber/ffmpeg/source/ffmpeg-9.1.tar.xz" "$APP/auto-editor/bin"
  rm -rf "$WORK"
fi

# The speaker cut-out tool, for big type that sits behind the speaker. Optional: without it those graphics are left out.
if [[ ! -x "$APP/auto-editor/bin/matte" || "$HERE/edit/matte.swift" -nt "$APP/auto-editor/bin/matte" ]] && command -v swiftc >/dev/null; then
  mkdir -p "$APP/auto-editor/bin"
  if ! swiftc -O "$HERE/edit/matte.swift" -o "$APP/auto-editor/bin/matte" 2>/dev/null; then
    # Some Command Line Tools installs carry a leftover module map that stops the compile. Hide it for this one build.
    WORK=$(mktemp -d); : > "$WORK/empty.modulemap"
    print -r -- '{ "version": 0, "roots": [ { "name": "/Library/Developer/CommandLineTools/usr/include/swift", "type": "directory", "contents": [ { "name": "module.modulemap", "type": "file", "external-contents": "'"$WORK"'/empty.modulemap" } ] } ] }' > "$WORK/overlay.yaml"
    swiftc -O -vfsoverlay "$WORK/overlay.yaml" "$HERE/edit/matte.swift" -o "$APP/auto-editor/bin/matte" 2>/dev/null || echo "   (the speaker cut-out tool could not be built; everything else works)"
    rm -rf "$WORK"
  fi
fi

# The face finder, so a vertical crop of a podcast stays on whoever is speaking. Optional: without it the crop sits on the middle.
if [[ ! -x "$APP/auto-editor/bin/faces" || "$HERE/edit/faces.swift" -nt "$APP/auto-editor/bin/faces" ]] && command -v swiftc >/dev/null; then
  mkdir -p "$APP/auto-editor/bin"
  if ! swiftc -O "$HERE/edit/faces.swift" -o "$APP/auto-editor/bin/faces" 2>/dev/null; then
    WORK=$(mktemp -d); : > "$WORK/empty.modulemap"
    print -r -- '{ "version": 0, "roots": [ { "name": "/Library/Developer/CommandLineTools/usr/include/swift", "type": "directory", "contents": [ { "name": "module.modulemap", "type": "file", "external-contents": "'"$WORK"'/empty.modulemap" } ] } ] }' > "$WORK/overlay.yaml"
    swiftc -O -vfsoverlay "$WORK/overlay.yaml" "$HERE/edit/faces.swift" -o "$APP/auto-editor/bin/faces" 2>/dev/null || echo "   (the face finder could not be built; clips are framed on the middle)"
    rm -rf "$WORK"
  fi
fi

echo "4/4 Start at login"
PLIST="$HOME/Library/LaunchAgents/com.anomaly.auto-editor.plist"
# Start the runner with the real Python program, not the /usr/bin/python3 stand-in: macOS decides what a background
# program may touch (the T9 drive) by the program that was started, and the stand-in is not the one given Full Disk Access.
REALPY=$($PY -c "import sys,os;p=os.path.join(sys.base_prefix,'Resources','Python.app','Contents','MacOS','Python');print(p if os.path.exists(p) else '/usr/bin/python3')")
sed -e "s#__PYTHON__#$REALPY#g" -e "s#__RUNNER__#$APP/auto-editor/runner.py#g" -e "s#__LOGS__#$DATA/logs#g" "$HERE/com.anomaly.auto-editor.plist" > "$PLIST"
launchctl unload "$PLIST" 2>/dev/null || true
if [[ -d "$OLDWORK" ]]; then                # the move to the T9: bring over anything made since the last copy, while the runner is stopped
  if mount | grep -q " on /Volumes/T9 "; then
    echo "   Bringing Cody's working files up to date on the T9"
    mkdir -p "$T9WORK" && rsync -a "$OLDWORK/" "$T9WORK/"
  else
    echo "   The T9 drive is not plugged in. Cody will start, and every job will say so until it is."
  fi
fi
launchctl load "$PLIST"
sleep 4
curl -s http://localhost:8772/health && echo "\nDone. Cody is running. Open it in the Studio Hub (Post > Cody)."
