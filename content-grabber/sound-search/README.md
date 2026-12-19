# Content Grabber: Find a sound

Paste a reel (or a sound's page) in the hub's Content Grabber, switch to **Find a sound**, press **Find reels**.
The studio Mac answers with reels that use at least the asked length of that sound, at the part of the song most
reels use, with no talking or effects over it. From each result: copy the reel link, open it, or save a 30-second
and a 45-second MP3 (saved by the Content Grabber helper on the person's own Mac).

## Pieces

| Piece | Where it runs | What it does |
|---|---|---|
| `content-grabber.html` (Find a sound side) | anyone's browser | writes one request to `soundSearches` in the hub's database, shows progress and results |
| `sound_host.py` | the studio Mac, login item `com.anomaly.sound-search` | picks up requests, asks the add-on for the reel list, fetches the long reels' sound (public, no login), listens, writes results back |
| `addon/` (Anomaly Sound Search) | Chrome on the studio Mac | opens the sound in a background tab through that Chrome's Instagram sign-in and reads the reel list. Limited to instagram.com. Never clicks, posts or follows |
| `/api/clip` in `../server.py` | each person's Mac | cuts the 30s and 45s MP3s into Downloads |

Instagram only shows "reels using this sound" to a signed-in browser, and refuses sign-ins in separate automated
windows, so the list is read through the everyday Chrome on the studio Mac. Whichever Instagram account is signed in
there does the browsing: keep it a spare account.

## How "clean" is decided

A second of a reel counts as clean music only when reels from **other accounts** carry the identical sound in that
second (two of them when enough long reels exist). Talking, effects or a different mix break the match. A reel is
shown only if it is clean from its first second through the whole asked length. Nothing is guessed from Instagram's
own labels.

## Set up on the studio Mac (once)

1. Content Grabber itself must already be installed there.
2. In Terminal: `curl -fsSL https://anomalycreativeco.github.io/content-grabber/sound-search/sound_host.py -o /tmp/sound_host.py && /usr/bin/python3 /tmp/sound_host.py --install`
3. In Chrome: `chrome://extensions`, turn on Developer mode, **Load unpacked**, choose
   `~/Applications/Content Grabber/sound-search/addon`.
4. Stay signed in to Instagram in that Chrome, and leave Chrome open.

The worker signs in to the hub's database with this Mac's existing studio sign-in (Keychain
`anomaly-studio-hub.carousel-studio`), the same one the other studio workers use. Log:
`~/Library/Application Support/Anomaly Studio Hub/sound-search/logs/worker.log`. Heartbeat: `hub/soundSearch`.

## Update

Edit, push, then on the studio Mac run the Terminal line again. If files in `addon/` changed, press the reload arrow
on the add-on's card in `chrome://extensions`.
