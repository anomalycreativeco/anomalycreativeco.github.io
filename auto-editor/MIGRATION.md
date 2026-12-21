# Moving the Captioning Bot and Carousel Studio into this app

Short version: they move in as two more sections of the same page, on the same runner, and their
records stay exactly where they are. Nothing is copied and nothing is renamed.

## What is already shared (done in this milestone)

- **One client list.** The Auto Editor reads `captionClients` for the client tag, caption look,
  terms and Frame.io folders, and never writes it. Its own brand data sits beside it in
  `autoEditClients/<same key>`, because `captions.html` saves a client as a whole record and would
  wipe extra fields.
- **One engine.** `auto-editor/runner.py` imports `captioning-bot/shared.py`, `store.py` and
  `engine/` as they are. There is no second copy of the listening, word fixing or caption drawing.
- **One FFmpeg that can do both jobs.** The Auto Editor's build is the Captioning Bot's list plus
  more, so the Captioning Bot can run on it the day they merge.

## Step 1: Captioning Bot becomes the "Captions only" section

1. Add a section switch at the top of `darkroom.html` (Edit · Captions · Carousels). The Captions
   section is today's `captions.html` screens, moved in as they are.
2. Move the caption job handling (`job_list`, `job_caption`, batches, the Slack note) from
   `captioning-bot/runner.py` into the Auto Editor runner as a second queue. It keeps reading and
   writing `captionClients`, `captionBatches`, `captionJobs` and `captionSettings`. No record moves.
3. Client settings become one sheet with two halves: caption look and terms (saved to
   `captionClients`) and brand for edits (saved to `autoEditClients`).
4. Stop the `com.anomaly.captioning-bot` login item and free port 8769. `captions.html` becomes a
   one-line page that sends people to the new section, so old links and the hub menu keep working.
5. Firestore rules do not change. The weekly backup does not change.

Check before switching: run the same three videos through both and compare the files; confirm the
Slack note still posts once per batch; confirm a video waiting for approval in the old page is
still waiting in the new one.

## Step 2: Carousel Studio becomes the "Carousels" section

Same pattern, larger job: `carousels.html` is 1,300 lines with its own runner (port 8767), its own
sign-in screen on the runner and its own Keychain entries, which the other apps borrow.

1. Move the page in as the Carousels section. It keeps its `carousel*` collections.
2. Move its runner's job handling into the Auto Editor runner as a third queue.
3. Leave the Keychain entries (`anomaly-studio-hub.carousel-studio`) where they are. Every app
   reads the Claude key and the hub sign-in from there; renaming them would sign the M3 out.
4. Stop `com.anomaly.carousel-studio` and free port 8767.

## Order and risk

Captions first: it already shares everything, so the move is small. Carousels second, after a week
of the merged runner working without trouble. Each step is done in a clone, shown with `?demo=1`,
and pushed only on Daniel's word. Both tools are used daily, so each move happens outside working
hours and the old login item stays installed (stopped, not removed) for a week as the way back.

## Not decided yet

- The app's name once all three sections are in.
- Whether one runner means one video at a time across all three sections (simplest, what this
  plan assumes) or one at a time per section.
