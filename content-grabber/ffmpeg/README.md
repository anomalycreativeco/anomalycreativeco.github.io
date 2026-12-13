# The FFmpeg that Content Grabber ships

`content-grabber/bin/ffmpeg` is **FFmpeg 9.1 with LAME 4.1**, built by Anomaly Creative on 2026-12-13 from
the projects' own unmodified source code, using Apple's compiler (Xcode command-line tools) and
nothing else. No third-party pre-built binary is involved. One file runs on both Apple-chip and
Intel Macs (macOS 11 or newer).

It is a deliberately small build: it can read MP4/WebM, decode VP9, H.264, HEVC, AAC and Opus,
encode H.264 through Apple's VideoToolbox, AAC through Apple's AudioToolbox and MP3 through LAME,
and write MP4, M4A, MP3 and WAV. It has no network code.

## Where the source came from

| | Official download | SHA-256 |
|---|---|---|
| FFmpeg 9.1 | https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz | `1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433` |
| LAME 4.1 | https://downloads.sourceforge.net/project/lame/lame/4.1/lame-4.1.tar.gz | `9e429838b6f7d222c1c8b13aba22adf51a3dbb5e85ef835a1a9dc3d17967bb11` |

Both checksums match the values Homebrew pins for the same releases. The exact archives that were
compiled are kept next to this file in `source/`, so the source is available from the same place
as the binary.

## Rebuild it

```bash
zsh content-grabber/ffmpeg/build.sh /path/to/an/empty/work/folder
```

`build.sh` downloads both archives, refuses to continue if a checksum differs, builds for arm64
and x86_64 and joins them. The full configuration is in that script and is also printed by
`bin/ffmpeg -version`. After a rebuild, bump `APP_VERSION` in `server.py` and run `release.sh`
so installed helpers pick up the new file.

The Intel half is compiled without hand-written assembly (no assembler ships with the
command-line tools), so it is slower than the Apple-chip half but produces the same result. It was
cross-compiled on an Apple-chip Mac and has not been run on an Intel Mac.

## Licence

FFmpeg is built here without `--enable-gpl` and without `--enable-nonfree`, so it is licensed under
the GNU Lesser General Public License version 2.1 or later (`LICENSE-FFmpeg-LGPLv2.1.txt`). LAME is
licensed under the GNU Library General Public License version 2 or later (`LICENSE-LAME-LGPL.txt`).
Neither was modified. FFmpeg is a trademark of Fabrice Bellard, originator of the FFmpeg project.
Content Grabber runs FFmpeg as a separate program; it is not linked into the helper.
