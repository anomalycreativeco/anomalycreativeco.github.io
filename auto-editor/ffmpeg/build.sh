#!/bin/zsh
# Builds the FFmpeg the Auto Editor uses on the studio Mac, from FFmpeg's own unmodified source
# code with Apple's compiler and nothing else. Same source archive and checksum as Content Grabber's
# and the Captioning Bot's builds. It is a separate binary (the Captioning Bot keeps its own): on top
# of the Captioning Bot's list it adds what cutting and animating needs: joining pieces (concat),
# audio fades, gain and level measurement, PNG frames in and out, and a test-pattern source for the
# self-test. Still no libx264 and no libass: video is encoded with Apple's hardware encoder and
# captions are drawn by the Captioning Bot's own engine.
#
#   zsh auto-editor/ffmpeg/build.sh /path/to/empty/work/folder [/path/to/ffmpeg-9.1.tar.xz] [/path/to/bin]
#
# Apple-chip only (the studio Mac is an M3). LGPL build: no --enable-gpl, no --enable-nonfree.
set -e
FF_VERSION="9.1"
FF_SHA256="1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"
FF_URL="https://ffmpeg.org/releases/ffmpeg-$FF_VERSION.tar.xz"
MIN_MACOS="11.0"

HERE="${0:A:h}"
WORK="${1:?Give a work folder: zsh build.sh /path/to/work}"
LOCAL="$2"
OUTDIR="${3:-${HERE:h}/bin}"
mkdir -p "$WORK/dl" "$WORK/src" "$WORK/build" "$OUTDIR"
JOBS=$(sysctl -n hw.ncpu)
TAR="$WORK/dl/ffmpeg-$FF_VERSION.tar.xz"
if [[ ! -f "$TAR" ]]; then
  if [[ -n "$LOCAL" && -f "$LOCAL" ]]; then cp "$LOCAL" "$TAR"; else curl -fsSL -o "$TAR" "$FF_URL"; fi
fi
got=$(shasum -a 256 "$TAR" | cut -d' ' -f1)
[[ "$got" == "$FF_SHA256" ]] || { echo "Checksum mismatch for $TAR: $got"; exit 1; }
echo "Source verified: $got"
[[ -f "$WORK/src/ffmpeg-$FF_VERSION/configure" ]] || tar -xf "$TAR" -C "$WORK/src"
SRC="$WORK/src/ffmpeg-$FF_VERSION"

FLAGS=(
  --disable-everything --disable-autodetect --disable-doc --disable-debug
  --disable-ffplay --disable-network --disable-iconv
  --enable-pthreads --enable-zlib --enable-videotoolbox --enable-audiotoolbox
  --enable-protocol=file,pipe
  --enable-demuxer=mov,matroska,mpegts,aac,mp3,wav,aiff,rawvideo,image2,pcm_s16le
  --enable-indev=lavfi
  --enable-muxer=mp4,mov,ipod,wav,null,rawvideo,image2,pcm_s16le
  --enable-decoder=h264,hevc,prores,vp9,av1,mpeg4,mjpeg,png,rawvideo,wrapped_avframe,aac,opus,mp3,alac,pcm_s16le,pcm_s24le,pcm_s32le,pcm_f32le,pcm_s16be,pcm_s24be
  --enable-encoder=h264_videotoolbox,hevc_videotoolbox,aac_at,aac,pcm_s16le,rawvideo,png
  --enable-parser=h264,hevc,vp9,av1,aac,opus,mpegaudio,mpeg4video,mjpeg,png
  --enable-bsf=h264_mp4toannexb,hevc_mp4toannexb,aac_adtstoasc,extract_extradata,vp9_superframe,vp9_superframe_split
  --enable-filter=overlay,scale,format,fps,setpts,setsar,null,copy,crop,pad,transpose,aformat,aresample,anull,pan,volumedetect,trim,atrim,asetpts,concat,afade,volume,astats,highpass,testsrc2,anullsrc
  --enable-hwaccel=h264_videotoolbox,hevc_videotoolbox,prores_videotoolbox
)
( cd "$WORK/build" && "$SRC/configure" --arch=arm64 "--cc=clang -arch arm64" $FLAGS \
    "--extra-cflags=-mmacosx-version-min=$MIN_MACOS" "--extra-ldflags=-mmacosx-version-min=$MIN_MACOS" > configure.log 2>&1 \
  && make -j$JOBS > make.log 2>&1 )
for t in ffmpeg ffprobe; do
  cp "$WORK/build/$t" "$OUTDIR/$t"; codesign --force -s - "$OUTDIR/$t"; chmod 755 "$OUTDIR/$t"
done
"$OUTDIR/ffmpeg" -hide_banner -version | head -1
echo "sha256 $(shasum -a 256 "$OUTDIR/ffmpeg" | cut -d' ' -f1) -> $OUTDIR/ffmpeg"
