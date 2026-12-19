// Runs inside an Instagram tab this add-on opened. It reads which reels use one sound, with each reel's length and
// where in the song it starts, by asking Instagram's own list a page at a time. It never clicks, posts or follows.
async function soundScan(job, report) {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const fail = kind => report({ job: job.id, done: true, error: kind });
  const scripts = () => Array.from(document.querySelectorAll("script")).map(s => s.textContent).join("\n");
  const deep = (o, key) => {
    let out;
    const walk = x => {
      if (out !== undefined || !x || typeof x !== "object") return;
      if (key in x && x[key] !== null) { out = x[key]; return; }
      for (const k in x) walk(x[k]);
    };
    walk(o);
    return out;
  };
  try {
    let dtsg = "", lsd = "";
    for (let i = 0; i < 40 && !(dtsg && lsd); i++) {
      if (/\/accounts\/login/.test(location.pathname)) return fail("signedout");
      const h = scripts();
      dtsg = (h.match(/"DTSGInitialData",\[\],\{"token":"([^"]+)"/) || [])[1] || "";
      lsd = (h.match(/"LSD",\[\],\{"token":"([^"]+)"/) || [])[1] || "";
      if (!(dtsg && lsd)) await sleep(500);
    }
    if (!dtsg || !lsd) return fail(document.cookie.includes("ds_user_id=") ? "page" : "signedout");

    let id = job.audioId || "";
    for (let i = 0; i < 40 && !id; i++) {
      const a = document.querySelector('a[href*="/reels/audio/"]');
      const m = a && (a.getAttribute("href") || "").match(/\/reels\/audio\/(\d+)/);
      if (m) id = m[1];
      else await sleep(500);
    }
    if (!id) return fail("nosound");

    const items = new Map();
    let sound = null, next = "", pages = 0, long = 0, more = true, total = 0;
    const done = () => report({ job: job.id, done: true, audioId: id, sound: sound, total: total, pages: pages, items: Array.from(items.values()) });
    while (more && pages < job.maxPages && long < job.want) {
      const body = new URLSearchParams({ audio_cluster_id: id, original_sound_audio_asset_id: id, max_id: next, __a: "1", __d: "www", fb_dtsg: dtsg, lsd: lsd });
      const res = await fetch("/api/v1/clips/music/", { method: "POST", credentials: "include",
        headers: { "Content-Type": "application/x-www-form-urlencoded", "X-FB-LSD": lsd }, body: body.toString() });
      let j = null;
      try { j = JSON.parse((await res.text()).replace(/^for \(;;\);/, "")); } catch (e) { j = null; }
      const p = j && j.payload;
      if (!p || !Array.isArray(p.items)) { if (pages) break; return fail(res.status === 429 ? "rate" : "page"); }
      if (!sound) {
        const meta = p.metadata || {};
        const asset = (meta.music_info && meta.music_info.music_asset_info) || null;
        const orig = meta.original_sound_info || null;
        const hl = (asset && asset.highlight_start_times_in_ms) || [];
        sound = asset ? { title: asset.title || "", artist: asset.display_artist || "", ms: asset.duration_in_ms || 0, startMs: hl.length ? hl[0] : 0, music: true }
          : { title: (orig && orig.original_audio_title) || "Original audio", artist: (orig && orig.ig_artist && orig.ig_artist.username) || "", ms: (orig && orig.duration_in_ms) || 0, startMs: 0, music: false };
        total = (p.media_count && p.media_count.clips_count) || 0;
      }
      for (const it of p.items) {
        const m = it.media || it;
        if (!m || !m.code || items.has(m.code)) continue;
        const seconds = Math.round((+m.video_duration || 0) * 10) / 10;
        const startMs = +(deep(m.clips_metadata || {}, "audio_asset_start_time_in_ms") || 0);
        items.set(m.code, { code: m.code, seconds: seconds, startMs: startMs, user: (m.user && m.user.username) || "", plays: +(m.play_count || m.ig_play_count || 0) });
        if (seconds >= job.minSeconds && Math.abs(startMs - sound.startMs) <= 1500) long++;
      }
      pages++;
      next = (p.paging_info && p.paging_info.max_id) || "";
      more = !!(p.paging_info && p.paging_info.more_available && next);
      report({ job: job.id, pages: pages, reels: items.size, long: long });
      if (more) await sleep(1100 + Math.random() * 500);
    }
    return done();
  } catch (e) {
    return report({ job: job.id, done: true, error: "page", detail: String(e).slice(0, 160) });
  }
}
