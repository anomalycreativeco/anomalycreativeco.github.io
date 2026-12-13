#!/bin/zsh
# Builds the small FFmpeg that Content Grabber ships (content-grabber/bin/ffmpeg) from official source
# code, with Apple's compiler and nothing else. No third-party binary is involved.
#
#   zsh content-grabber/ffmpeg/build.sh /path/to/empty/work/folder
#
# What it does: downloads the official FFmpeg release from ffmpeg.org and the official LAME (MP3)
# release from the LAME project on SourceForge, checks each against the SHA-256 below (the same
# values Homebrew pins for these releases), and builds a minimal LGPL FFmpeg with only what the
# downloader needs: read MP4/WebM/MPEG-TS, decode VP9/H.264/HEVC/AAC/Opus, encode H.264 with Apple's
# VideoToolbox, AAC with Apple's AudioToolbox and MP3 with LAME, write MP4/M4A/MP3/WAV.
# It builds once for Apple chips and once for Intel and joins the two into one universal file.
# Needs only the Xcode command-line tools (clang, make). Takes a few minutes.
set -e
FF_VERSION="9.1"
FF_SHA256="1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"
FF_URL="https://ffmpeg.org/releases/ffmpeg-$FF_VERSION.tar.xz"
LAME_VERSION="4.1"
LAME_SHA256="9e429838b6f7d222c1c8b13aba22adf51a3dbb5e85ef835a1a9dc3d17967bb11"
LAME_URL="https://downloads.sourceforge.net/project/lame/lame/$LAME_VERSION/lame-$LAME_VERSION.tar.gz"
MIN_MACOS="11.0"

HERE="${0:A:h}"
WORK="${1:?Give a work folder: zsh build.sh /path/to/work}"
mkdir -p "$WORK/dl" "$WORK/src" "$WORK/arm64" "$WORK/x86_64"
JOBS=$(sysctl -n hw.ncpu)

fetch() {  # url file sha256
  [[ -f "$2" ]] || curl -fsSL -o "$2" "$1"
  local got=$(shasum -a 256 "$2" | cut -d' ' -f1)
  [[ "$got" == "$3" ]] || { echo "Checksum mismatch for $2: $got"; exit 1; }
  echo "Source verified: ${2:t} $got"
}
fetch "$FF_URL" "$WORK/dl/ffmpeg-$FF_VERSION.tar.xz" "$FF_SHA256"
fetch "$LAME_URL" "$WORK/dl/lame-$LAME_VERSION.tar.gz" "$LAME_SHA256"
[[ -f "$WORK/src/ffmpeg-$FF_VERSION/configure" ]] || tar -xf "$WORK/dl/ffmpeg-$FF_VERSION.tar.xz" -C "$WORK/src"
[[ -f "$WORK/src/lame-$LAME_VERSION/configure" ]] || tar -xf "$WORK/dl/lame-$LAME_VERSION.tar.gz" -C "$WORK/src"
SRC="$WORK/src/ffmpeg-$FF_VERSION"
LSRC="$WORK/src/lame-$LAME_VERSION"

FLAGS=(
  --disable-everything --disable-autodetect --disable-doc --disable-debug
  --disable-ffplay --disable-ffprobe --disable-network --disable-iconv
  --enable-pthreads --enable-zlib --enable-videotoolbox --enable-audiotoolbox --enable-libmp3lame
  --enable-protocol=file,pipe
  --enable-demuxer=mov,matroska,mpegts,aac,mp3,wav
  --enable-muxer=mp4,mov,ipod,mp3,wav,null
  --enable-decoder=vp9,vp8,h264,hevc,av1,aac,opus,vorbis,mp3,pcm_s16le,pcm_s24le,pcm_f32le
  --enable-encoder=h264_videotoolbox,aac_at,aac,libmp3lame,pcm_s16le,pcm_s24le
  --enable-parser=vp9,vp8,h264,hevc,av1,aac,opus,vorbis,mpegaudio
  --enable-bsf=vp9_superframe,vp9_superframe_split,h264_mp4toannexb,hevc_mp4toannexb,aac_adtstoasc,extract_extradata
  --enable-filter=scale,format,aformat,aresample,anull,null,volumedetect,ssim,psnr
  --enable-hwaccel=h264_videotoolbox,hevc_videotoolbox,av1_videotoolbox
)

build() {  # arch  lame-host  extra ffmpeg flags…
  local arch=$1 host=$2; shift 2
  local B="$WORK/$arch"
  echo "Building LAME for $arch…"
  mkdir -p "$B/lame-build"
  ( cd "$B/lame-build" && "$LSRC/configure" --host=$host --prefix="$B/lame" --disable-shared --enable-static --disable-frontend --disable-decoder --disable-analyzer-hooks --disable-dependency-tracking \
      CC="clang -arch $arch" CFLAGS="-O2 -mmacosx-version-min=$MIN_MACOS" LDFLAGS="-mmacosx-version-min=$MIN_MACOS" > configure.log 2>&1 \
    && make -j$JOBS > make.log 2>&1 && make install > install.log 2>&1 )
  echo "Building FFmpeg for $arch…"
  mkdir -p "$B/ffmpeg-build"
  ( cd "$B/ffmpeg-build" && "$SRC/configure" --arch=$arch "--cc=clang -arch $arch" "$@" $FLAGS \
      "--extra-cflags=-mmacosx-version-min=$MIN_MACOS -I../lame/include" \
      "--extra-ldflags=-mmacosx-version-min=$MIN_MACOS -L../lame/lib" > configure.log 2>&1 \
    && make -j$JOBS > make.log 2>&1 )
}
build arm64 aarch64-apple-darwin
# No assembler for Intel comes with the command-line tools, so the Intel half is plain C (slower, same result).
build x86_64 x86_64-apple-darwin --target-os=darwin --enable-cross-compile --disable-x86asm

OUT="${HERE:h}/bin/ffmpeg"
mkdir -p "${OUT:h}"
lipo -create "$WORK/arm64/ffmpeg-build/ffmpeg" "$WORK/x86_64/ffmpeg-build/ffmpeg" -output "$OUT"
codesign --force -s - "$OUT"
chmod 755 "$OUT"
lipo -archs "$OUT"
"$OUT" -hide_banner -version | head -2
echo "sha256 $(shasum -a 256 "$OUT" | cut -d' ' -f1)  $(stat -f %z "$OUT") bytes  -> $OUT"
