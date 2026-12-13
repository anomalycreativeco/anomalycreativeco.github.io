# Captioning Bot

Puts captions on videos, many at a time, in each client's look and with each client's terms
spelled right. The hub page (`captions.html`, Post › Captioning Bot) is the front end. The work
happens on the studio Mac (the M3), in `captioning-bot/runner.py`.

It replaced the Instagram post-caption writer that used to live at `captions.html` (Daniel,
2026-12-13). That page is in the repo's history if it is ever wanted back.

## What happens to a video

1. **Hand it over** (hub). Pick a client, paste one or more Frame.io folder links (optionally
   looking in the folders inside them) or, sitting at the studio Mac, drop videos or a folder.
   Tick the videos, set the folder the captioned copies go to, press Run captions. The page can
   be closed.
2. **Listen** (M3, `engine/transcribe.py`). faster-whisper, with a start and end time for every
   word. About 15 seconds per minute of video.
3. **Fix the words** (`engine/correct.py`). First the client's own "when the bot hears this,
   write that" list is applied as written. Then Claude Opus 5.5 reads the numbered words with the
   client's field description and term list and returns edits by word number, so every word on
   screen keeps a real time. It also marks natural phrase breaks, and flags anything it could not
   settle from the text instead of guessing between two real terms. About 2 cents a short.
4. **Draw** (`engine/layout.py`, `engine/render.py`). Words are grouped into short captions,
   drawn in the client's look, and laid over the picture with FFmpeg. Captions sit on the footage,
   never in a black bar. The sound is copied untouched. About 5 seconds per minute of video.
5. **Hand it back.** Frame.io videos go to the client's captioned-videos folder as
   `<name> - captioned.mp4`. Dropped videos are saved on the studio Mac in
   `Movies/Captioning Bot/captioned/<client>/<date>/`.
6. **Tell Slack** when the batch is finished (one note per batch, to the client's channel).
   Notes are written but not sent until Slack notes are switched on (`captionSettings/options`,
   `slack: true`).

One video failing never stops the rest. A failed video says why in plain words and has a
Try again button.

## Fixing a miss

**Edit words** on any finished video opens its words. Words the bot fixed are underlined, spots
it wants a person to listen to are shaded. Change a word and press Re-draw captions; only the
drawing is redone. Ticking **Always fix this for <client>** saves the fix to that client, so the
same miss does not come back.

## What the bot knows about a client (`captionClients/<key>`)

Kept in the hub's database, never in this repo: the look (font, size, colors, outline, shadow,
spoken-word highlight, position, words per line, capitals, punctuation), a short description of
what the client talks about, the client's terms spelled the right way, the heard → correct list,
the two Frame.io folders and the Slack channel. `seed-clients.json` only holds the starting
General look and Josh Holyfield's terms. A client whose notes must stay private goes in
`~/Library/Application Support/Anomaly Studio Hub/captioning-bot/seed-clients.json` on the M3,
or is typed into the hub.

## Keys and sign-ins

The bot holds none. `shared.py` is its only door to the outside. Slack and Frame.io go through
the Shared Connection (`shared-connection/README.md`) with its `studio_connect.py` client. The
Claude key and the Mac's Google sign-in to the hub are the ones Carousel Studio already keeps in
the M3's Keychain (Daniel, 2026-12-13). If a connection is down, the job says so in plain words.

## Install on the M3

```bash
zsh captioning-bot/install.sh
```

Before go-live, merge `scripts/firestore-captions.rules` into the live rules by hand.

## Try it without the hub

```bash
CAPTION_LOCAL=1 /usr/bin/python3 captioning-bot/runner.py
```

Then open http://localhost:8769. Everything stays on that Mac.

## Findings worth keeping

- Claude cannot take audio or video, only text, images and documents. Hence the listen step.
- Do not prime the speech-to-text with the client's term list. On the Josh Holyfield test a
  46-term list made it invent repeated lines and write "A-MOTS-C" for AMPK. Plain listening plus
  Claude's fix is cleaner.
- Peptide talk sometimes trips a safety check on Opus 5.5; the request then re-runs on Claude's
  fallback model inside the same call (`fallbacks: "default"`), so the video still gets done.
- The FFmpeg here is built from FFmpeg's own source (`ffmpeg/build.sh`, same verified archive as
  Content Grabber) with the overlay filter added. Apple-chip only.
