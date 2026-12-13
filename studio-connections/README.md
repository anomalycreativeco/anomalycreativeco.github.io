# Studio Connections

> **Superseded for Slack and Frame.io (2026-12-13).** Those two now go through the one
> **shared connection** (`shared-connection/README.md`): no Mac holds a Slack token or a Frame.io
> sign-in. What is described below still works where it is installed, but new apps must not use it
> for Slack or Frame.io.

One place per studio Mac for the keys and sign-ins every hub app uses: **Claude** (Anthropic API
key), **Frame.io** (Adobe sign-in), **Slack** (bot token) and the **Studio Hub** itself (Google
sign-in as an owner account). MLS Studio, Carousel Studio and any new app read them from here and
fall back to their own settings when Studio Connections isn't installed.

Managed in the hub: **gear → Connections** (owners only). Each Mac shows what's connected, as which
account, and when it was last checked. Keys typed there are sealed in the browser to the Mac they're
for (RSA-OAEP + AES-256-CBC + HMAC-SHA256, `connections-seal.js` ↔ `connections.open_sealed`), so
Firestore only ever holds scrambled text and each Mac's Keychain holds the real thing. **Connect
Frame.io** runs the Adobe sign-in in your browser on any computer; Adobe returns to `connect.html`,
which seals the one-time code to that Mac, and the Mac finishes the sign-in itself.

## Pieces

- `connections.py`: the library apps import (Keychain service `anomaly-studio-hub.connections`,
  Frame.io token refresh behind a file lock so two apps never refresh at once, checks, sealing).
- `service.py`: runs at login (`com.anomaly.studio-connections`). Publishes the Mac to
  `studioMacs/<id>` (name, public key, which connections work, never a key), applies what the hub
  left in `studioMacs/<id>/inbox`, re-checks every 10 minutes. Page at http://localhost:8760 for
  the one step that has to happen on the Mac: **Sign in with Google** to the hub.
- Hub side: the Connections tab in `index.html`, `connections-seal.js`, `connect.html`.
- Rules: `scripts/firestore-connections.rules` (merge by hand into the live rules).

## Install on a Mac

```bash
zsh studio-connections/install.sh
```

The first run copies what MLS Studio and Carousel Studio already have on that Mac (Frame.io
sign-in, Claude key, Slack token, hub sign-in); they keep their copies. If the page says the hub
isn't signed in, press **Sign in with Google** there.

## One-time setup

1. **Firestore rules:** paste the full rules file with the Studio Connections block and Publish.
2. **Adobe Developer Console** → the Frame.io project → Credentials → OAuth Web App → Redirect URI
   pattern: allow `https://anomalycreativeco.github.io/connect.html` as well as the existing
   `https://localhost:8766/callback` (MLS Studio's own sign-in keeps working).
3. Push to `main` so the Connections tab and `connect.html` are live.

## Test without Firestore

```bash
STUDIO_CONNECTIONS_DATA=/tmp/sc STUDIO_CONNECTIONS_LOCALDB=/tmp/scdb STUDIO_CONNECTIONS_PORT=8761 \
  /usr/bin/python3 studio-connections/service.py
```

Test runs use the Keychain service `anomaly-studio-hub.connections.test` and never copy the real
sign-ins unless `STUDIO_CONNECTIONS_MIGRATE=1`.
