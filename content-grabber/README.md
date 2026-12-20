# Content Grabber

Paste a public Instagram reel, YouTube Short or YouTube video link in the Studio Hub and get two files in your Downloads folder:

1. **the sound as an MP3** (320 kbps), and
2. **the video at the largest size the site has**, with its sound, as an H.264 MP4 that opens in
   QuickTime, Premiere, CapCut and Final Cut.

Hub page: `content-grabber.html` (Post › Content Grabber). Team setup sheet: `content-grabber/team-setup.html`.

## Why it needs a helper on each Mac

The hub is a static website. A web page cannot fetch video from Instagram, and Instagram refuses
requests from servers, so the work happens on the person's own Mac, on their own connection.

Instagram's ready-made file is **720p**. When a reel was uploaded in high quality there is also a
**1080 × 1920** version, but it comes as two separate streams (picture and sound) and the picture
is VP9, which QuickTime, Premiere and Final Cut cannot open. The helper fetches both streams,
joins them and converts the picture to H.264. When nothing larger than the ready-made file exists,
it saves that file untouched.

After saving, the helper **reads both files back** and reports what is in them: the video's size in
pixels and whether it has a sound track, and the MP3's length, bitrate and loudness. The page shows
those measured facts. A file that fails its check is not kept.

Instagram stores reel audio at a modest quality (about 60 kbps AAC). The MP3 is saved at 320 kbps
so nothing more is lost, but it cannot be better than Instagram's own copy.

**YouTube** offers H.264 up to 1080p and sound at about 130 kbps. Videos up to 10 minutes are saved
at the largest size there is (converted if that size only exists as VP9). Longer videos are saved at
the largest H.264 size without converting, and the page says so when a bigger version exists. On
videos with dubbed tracks the original language is used.

**Public posts only.** The helper never reads a browser's Instagram or YouTube login. Private
accounts, stories, photo posts, carousels, playlists and live streams show a plain message instead.

## Pieces

| File | What it is |
|---|---|
| `server.py` | The helper. Python standard library only, run with `/usr/bin/python3`. Listens on `127.0.0.1:8768`, answers only the Studio Hub's pages, one download at a time. Also the installer (`--install`), uninstaller (`--uninstall`) and a command-line downloader (`--get URL`). |
| `install.sh` | The one line people paste. Downloads `server.py` and runs `server.py --install`. |
| `bin/ffmpeg` | FFmpeg, built by us from official source. See `ffmpeg/README.md`. |
| `version.json` | Written by `release.sh`: version, note, and the checksum of everything a Mac downloads. |
| `release.sh` | Run before every commit that changes the helper. |
| `team-setup.html` | One page for team members. |

yt-dlp is not in this repo. The installer downloads the official `yt-dlp_macos` from
https://github.com/yt-dlp/yt-dlp/releases and checks it against the checksum in `version.json`.
After that the helper keeps yt-dlp current with yt-dlp's own updater (weekly, and when Instagram
starts refusing), because Instagram changes its site often.

On each Mac: app in `~/Applications/Content Grabber`, login item
`~/Library/LaunchAgents/com.anomaly.content-grabber.plist`, log and history in
`~/Library/Application Support/Anomaly Studio Hub/content-grabber`.

## Add a team member

Send them `https://anomalycreativeco.github.io/content-grabber/team-setup.html`. They open IG
Downloader in the hub, copy the install line, paste it into Terminal, and choose Allow when Chrome
and macOS ask. Nothing has to be done on the hub side. Who sees Content Grabber in the hub is set in
the hub's gear › Access, like every other tool.

## Release an update

1. Change `server.py` and bump `APP_VERSION` in it. That is the only place the version lives.
2. `zsh content-grabber/release.sh "One line for the team"`
3. Commit `server.py` and `version.json` (and `bin/ffmpeg` if it was rebuilt), pull with rebase, push.
4. Check the live `content-grabber/version.json` shows the new version.

Installed helpers check the hub every six hours and whenever someone opens the page; they update
themselves when nothing is downloading and restart. Nobody has to reinstall.

To start new installs from a newer yt-dlp, change the three `YTDLP_` values at the top of
`release.sh` (from the yt-dlp release page and its `SHA2-256SUMS` file) and release.

## Remove it from a Mac

```bash
/usr/bin/python3 ~/Applications/IG\ Downloader/server.py --uninstall
```

Then drag `~/Applications/Content Grabber` to the Trash.

## Test without installing

```bash
IGDL_BIN=/path/with/ffmpeg/and/yt-dlp IGDL_DATA=/tmp/igdl IGDL_SAVE_DIR=/tmp/igdl-out \
  /usr/bin/python3 content-grabber/server.py --get "https://www.instagram.com/reel/…/"
```

`content-grabber.html?demo=1` shows every state of the page with sample data and no helper;
`?demo=setup` shows the setup card.

Uses [FFmpeg](https://ffmpeg.org) (LGPL v2.1+), [LAME](https://lame.sourceforge.io) (LGPL) and
[yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense).

## War Room (helper 1.3)

The hub's War Room page asks the helper what a public Instagram link is, so a pasted reel plays for everyone in the room.
`POST /api/resolve {"link": ..., "want": "meta"}` reads the post's public embed page (account, caption, a still, a carousel's slides).
`"want": "video"` returns the address of the reel's ready-made video file. Nothing is saved on the Mac, and no login is used.
