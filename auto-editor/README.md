# Cody

The hub's Auto Editor. The folder, the records and the login item keep the working name
`auto-editor` / `autoEdit*`; people see "Cody" (it was "Cody" for one day; cody.html forwards to cody.html).

Takes a raw talking-head video to a finished vertical reel: picks the moments, cuts the dead air,
adds the title or the graphics in the client's look, draws captions in the client's caption look,
and leaves the result waiting for a person. The hub page (`cody.html`, Post › Cody) is
the front end. The work happens on the studio Mac (the M3), in `auto-editor/runner.py`.

It is built to become the hub's one production app. The Captioning Bot and Carousel Studio move in
later as their own sections; `MIGRATION.md` says how.

## Home and the five pages

**Home** is the summary: clips delivered, what is waiting on a person, the studio Mac's queue, what
was sent back and why. A long-form video is the main item; its clips sit under it.

Open a video and a dock at the bottom moves between five pages, each with one job:

1. **Ingest.** Drop videos at the studio Mac, or paste a link (next.frame.io file or folder, f.io,
   YouTube; Vimeo is refused with a plain message until it can be fetched without a sign-in). The studio Mac fetches it. Pick the client. Optionally link the pipeline task
   (read only: Cody never writes to the pipeline).
2. **Clips.** The picked moments on a bar of the whole video, why each was picked, three on-screen
   title options, and whether the title shows on screen.
3. **Edit.** Select clips, pick a style, tier and amount of graphics (with an example of the style),
   and queue them as a batch. Change a graphic's words, remove one, or have new ones written.
4. **Caption.** The words on screen, then **Approve**, or send it back with a reason.
5. **Deliver.** Download, or send the picked clips to a Frame.io folder.

**Nothing goes to Frame.io until a person presses Approve and then presses Send.** The runner
checks the approval on the record itself and refuses a send without one.

Every send-back, skip and hand edit is kept in `autoEditFeedback` with who, why and what the clip
looked like. The last few for a client are given to Claude the next time it works for that client,
and Home shows the reasons.

The studio Mac works one thing at a time. Quick jobs go first; for the heavy ones the clients take
turns, so one client's big batch never blocks another's. One Slack note goes out per long-form
video when its clips are ready (`autoEditSettings/options.slack: false` switches it off).

## What happens to a video (M3)

1. **Listen and fix the words**: the Captioning Bot's own engine (`captioning-bot/engine`), with the
   client's terms from `captionClients/<key>`. Not copied: the runner imports it.
2. **Pick the moments** (`brain.pick_moments`): Claude reads the numbered sentences and returns
   sentence numbers. Tyler's Clipper workflow can replace this one function.
3. **Write the edit** (`brain.write_edit`): for a Full Edit, Claude reads the clip's numbered words
   and the house guide (`edit/GRAPHICS.md`) and returns graphics by word number. The runner checks
   every field, draws a storyboard, and gives Claude one chance to fix what the checks found.
4. **Cut and animate** (`edit/reel_edit.py`, `edit/clinical_light.py`, from Tyler's Edit Desk kit):
   pauses cut on the frame grid, level set, title or graphics added, then its own QA. Anything QA
   still finds is shown on the clip in the hub, never hidden.
5. **Caption**: the Captioning Bot's `layout.paginate` and `render.burn`, in the client's caption
   look, where that look puts them. Graphics, titles and captions follow Anomaly's Instagram Reel
   safe zones (constants at the top of `edit/clinical_light.py`): all text inside the safe area (full-screen cut-aways run at full scale), captions no wider than 72 percent,
   captions in the band 67 to 76 percent down, graphics just above that band and below the
   speaker's eyeline, panel and cut-away titles just below it.
6. **Ready to check.** A small copy goes to the hub's storage so anyone can watch it.

Measured on the M3 with a 40 second test video: about a minute and a half start to finish, and
7 to 15 cents of Claude per Full Edit clip.

## Looks

Only Clinical Flat · Light · Basic is built (17 graphic types). The page offers the other looks
and tiers but will not start one the studio Mac has not said it can build
(`autoEditSettings/runner.looks`).

## Records

- `captionClients/<key>`: read only here. Client tag, caption look, terms, Frame.io folders.
- `autoEditClients/<key>`: the client's brand for titles and graphics, under the same key.
- `autoEditJobs/<id>`: `kind` is `video`, `clip` or `list`. Sub-records `data/words`, `data/spec`,
  `data/storyboard`.
- `autoEditFeedback/<id>`: one send-back, skip or hand edit.
- `autoEditSettings/runner` and `/queue`: the heartbeat and the line the page shows.

Before go-live, merge `scripts/firestore-autoedit.rules` into the live rules by hand, and add the
four `autoEdit*` collections to the weekly backup.

## Install on the M3

```bash
zsh auto-editor/install.sh
```

## Try it without the hub

```bash
AUTOEDIT_LOCAL=1 /usr/bin/python3 auto-editor/runner.py
```

Then open http://localhost:8772/?local=1. Everything stays on that Mac.
http://localhost:8772/?demo=1 shows made-up records and a pretend studio Mac instead.

## FFmpeg

`ffmpeg/build.sh` builds this app's own binary from the same verified FFmpeg 9.1 archive as Content
Grabber and the Captioning Bot. It adds what cutting needs (joining pieces, audio fades, gain,
level measurement, PNG frames). No libx264 and no libass: video is encoded by Apple's hardware
encoder and captions are drawn by the Captioning Bot's engine. `edit/test_reel_edit.py` is the
kit's self-test, adjusted for that; it should end with `ALL TESTS PASSED`.

## Fonts

Inter Tight (SIL Open Font License, `fonts/InterTight-OFL.txt`) is the default for titles and
graphics. A client's own fonts are picked by name from the fonts installed on the studio Mac.
