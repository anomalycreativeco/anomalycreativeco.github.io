# Carousel Studio

Split-screen Instagram carousels from clients' finished long-form videos: 1080x1350 slides, two
stills stacked per slide, one transcript line on each. Slides only: no captions or hashtags.

- **Hub page:** `carousels.html` (dock: Post → Carousels). Tabs: **Home** in three parts: Queue
  (what the studio Mac is doing and the Up next line), Ready for review, and Completed (every carousel
  approved or declined, or ticked done with the checkbox on its card; untick to move it back. Archive /
  Delete live there too; it folds away behind an arrow and is grouped by client). Completed and archived
  videos leave the Review tab's video list; each video shows when it was added and by whom, and when the AI
  work finished (`doneAt` on the video). **Create** (pick a client and video), **Review** (added and
  AI-finished times under the title, then a contact sheet of every carousel's lines, then each one;
  Edit opens its lines, face choices and scores in place, and word and face changes on any slides
  wait until one Re-render sends them all; stories below the bar can be rescued;
  the download arrow on each carousel saves its finished files, the same ones that go to Frame.io,
  as one zip to the Downloads folder of whichever computer pressed it: a `download` job that a
  separate thread on the studio Mac answers right away, even mid-video, by copying the files into
  `carousels/<id>/download/` in pieces, which it clears again after 30 minutes),
  **Archive** (archived videos: Open, Unarchive, Delete). Client settings are on the gear; the
  Studio Mac pill opens its panel (queue, storage, log). The current job's progress shows under
  the tabs on every screen. Archive is for anyone; Delete is owners only and refused once anything
  from the video was approved or uploaded. Works on a phone for review and approval.
  **Leads** (owners, carousel approvers, and the hub's managers/admins) drag or arrow videos in
  Home → Up next to change the order, take a waiting video out with ✕ (the job becomes `cancelled`,
  the runner never starts it and clears the video's record and any downloaded source), and change
  client settings. The studio-wide Slack channel and the approvers list (client settings →
  Approvers, saved to `carouselSettings/access`) stay owners only.
- **Runner:** `carousel-studio/runner.py` on the studio Mac (the M3). It works the
  `carouselJobs` queue in Firestore, so anyone can start a carousel from any computer.
- **Engine:** `carousel-studio/engine/` (scan, faces, textcheck, stories, render, pipeline),
  grown out of the split-carousel tool's `carousel.py`.

## What happens to a video

1. **Pick client and video** (hub). The list comes from the client's Frame.io source folders; a
   YouTube link also works for guest podcasts.
2. **Download and transcribe** (M3). faster-whisper, about 35 s per minute of video.
3. **Find people and camera angles** (M3, `scan.py`). Faces are found with YuNet and recognised
   with SFace, so the count of people doesn't depend on the set. Each person's samples are grouped
   into camera angles by framing and background. Side-by-side video calls are found when two people
   share the screen, and each person's tile is cut out at its border. Burned-in captions turn on
   text avoidance; zoom is set from the face size. With two people the hub asks once who the client
   is; after that the M3 recognises the client's face on its own (kept only on the M3).
4. **Find, write and rank stories** (Claude, `stories.py`). Three separate passes: find every
   thread, write each one (hook, build, payoff), then grade them 1 to 10 on hook, build, payoff,
   stands alone and faithful. The bar: an average of 7.0 or more, plus the hard checks below.
   Approvals and declines (with reasons) are fed back as examples, per client.
5. **Pick calm frames** (M3, `faces.py`). The frame doesn't have to be when the line is said:
   candidates come from around the line and from the calmest faces anywhere in the video, each
   panel its own moment. A gesture (pointing, counting, holding something up) is only kept on a
   frame from near its line; Claude's panel look swaps one from elsewhere for the next calm frame.
   MediaPipe's face landmarker reads each candidate:
   eyes closed or half shut, mid-word, odd expression, looking away (relative to that camera),
   eyes down, blur. (Sources are stripped files, so on-screen text isn't checked.) Slide 1 shows both people, or both angles of one person;
   later panels show whoever says the line, and one person's two angles alternate top and bottom.
   Only talking-head shots where the person is fully in frame: Claude looks once per video at two
   panels from each camera angle, cropped exactly as the carousel crops them, and turns down any
   camera where the person ends up small in a corner with a desk or paper filling the panel, plus
   writing, whiteboard and cutaway angles (kept on the video as `angleOk`). Single frames cut off by
   the edge, framed unlike that camera normally is, or whose face lands near the panel's edge are
   marked down too, and any panel Claude's final look turns down takes the next good frame. Claude then looks once more at every pinned face.
6. **Render** (M3, `render.py`) with the client's look.
7. **Review and approve** (hub). One sheet per video. Approvers: `carouselSettings/access`.
   Decline drops a carousel; its reasons teach the grader.
8. **Upload and tell Slack** (M3). Into the client's output folder, one folder per carousel named
   by topic, files `topic-01.png …`. One Slack message per batch, headed "Carousel Studio · client",
   in the studio-wide notifications channel (#api-notifications; client settings → Slack, where
   emptying it falls back to each client's own channel). A refused post is kept, retried every few
   minutes, and its reason shows under Review.

## Checks

- **Copy from the transcript** (`textcheck.py`): each line is matched to where it was said near its
  timing (joined sentences are matched one by one). Light rewording for flow is fine and shown as
  "Reworded" (a few ordinary words a line). A number or name never said, or more than a light touch,
  fails the story; trimmed hedges or negatives ("probably", "not", "almost") are flagged.
- **About them and Terms** (Clients tab): a short bio and the client's own vocabulary (peptide names,
  brands; "heard = correct" for what Whisper mishears). Claude reads both before every video, Whisper
  is primed with the terms, and the copy check never flags a listed term.
- One highlight per slide, 1 to 3 words; 4 to 14 words a panel; fits at the client's size.
- Slide 1 has both people when there are two.

## Client configuration (`carouselClients/<key>`)

Look (text colour, highlight box/colour/none, font, size, lines, divider, last-slide line),
Frame.io source folders, output folder (link, or path with `{Month YYYY}`), per-carousel folder,
file naming and type, when to upload, Slack channel, rules, Whisper spellings. Nothing about
cameras. Seeds for Josh Holyfield, Stephen Dunn and General are in `seed-clients.json`.

General is for videos from any channel (say, a Modern Wisdom episode): Stephen's look with
white text in Avenir Next Bold, no usual folder (paste a YouTube or Frame.io link), no Slack,
and uploads only when someone presses Upload. `"general": true` makes the studio Mac skip its
face memory, so every two-person video asks who the main speaker is (labelled Guest; the other
is the Host). The runner adds any missing seeded client when it starts.

## Storage on the M3

Source videos are deleted 7 days after the last carousel from them is approved or dropped, never
while one is in progress; half-finished downloads straight away. Folder cap 150 GB, keeping 50 GB
free; the oldest idle video goes first. Face choices leave Firestore once a carousel is uploaded (or declined for 30 days);
full-size slides 90 days after upload. The runner only deletes inside its own work folder.

## Go-live checklist

**In a browser (any Mac)**
1. (No key file: your organization blocks service-account keys, so the M3 signs in with Google
   in step 8 instead.)
2. **Firestore rules.** Firestore Database → Rules. Paste the block from
   `scripts/firestore-carousels.rules` inside `match /databases/{database}/documents { ... }`,
   keep everything already there, Publish.
3. **Anthropic API key.** console.anthropic.com → API keys → Create key. Copy it.
4. **Slack bot token.** api.slack.com/apps → Create New App → From scratch, "Carousel Studio",
   the Anomaly workspace → OAuth & Permissions → Bot Token Scopes: `chat:write` and
   `chat:write.public` (posts in public client channels without an invite) → Install to
   Workspace → copy the Bot User OAuth Token (`xoxb-…`).

**On the M3**
5. Get the code: in Terminal,
   `cd ~/Desktop/Anomaly-Studio-Hub && git fetch origin claude/split-carousels-34f8c4 && git worktree add ~/carousel-studio-src origin/claude/split-carousels-34f8c4`
   (a separate folder, so the M3's own hub checkout is untouched).
6. `zsh ~/carousel-studio-src/carousel-studio/install.sh` (a few minutes: Python packages, face
   models, starts the runner at login, opens its settings page).
7. MLS Studio must be signed in to Frame.io on the M3 (MLS Studio → Settings → Connect Frame.io);
   Carousel Studio uses that sign-in.
8. At http://localhost:8767: press **Sign in with Google** and pick an owner account (info@ or
   daniel@), paste the Anthropic key and the Slack token, Save, then restart:
   `launchctl kickstart -k gui/$(id -u)/com.anomaly.carousel-studio`.
   The page should say "connected to the hub · Claude ready · Slack ready" and show the account.
9. Keep the M3 plugged in. The runner keeps it awake while it's running.

**Try it, then go live**
10. On the M3 open http://localhost:8767/carousels.html, sign in with Google, Start → a Josh or
    Stephen video → Make carousels. Approve one and check its Frame.io folder and Slack message.
11. Push to `main` so Carousel Studio appears in the Studio Hub dock.

## Install on the M3

```bash
zsh carousel-studio/install.sh
```

Then at http://localhost:8767: Sign in with Google as an owner account, and paste the Anthropic
API key and the Slack bot token (`chat:write`, `chat:write.public`). Everything goes to the
Keychain. Frame.io
uses MLS Studio's sign-in on the same Mac. Before go-live, merge `scripts/firestore-carousels.rules`
into the live rules by hand.

## Test without Firestore

```bash
/usr/bin/python3 carousel-studio/runner.py --local --stub import sdunn "~/Desktop/Claude/SDUNN/Split Carousels"
/usr/bin/python3 carousel-studio/runner.py --local --stub
```

Open http://localhost:8767/carousels.html?local=1 (add `&as=someone@anomalycreativestudio.com`
to see another person's view). `--stub` uses the imported carousels as drafts instead of calling Claude.
