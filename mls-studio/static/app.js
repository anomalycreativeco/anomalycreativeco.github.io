/* MLS Studio — page logic. Talks only to the local server at /api. */
(function () {
  const $ = (id) => document.getElementById(id);
  const state = {
    cfg: null, models: [], transforms: [], source: null, balance: null,
    fio: { account_id: "", workspace_id: "", project_id: "", folder_id: "", path: [], root: null, trail: [] },
    picked: null, jobs: [], polling: null,
  };

  const APP_VERSION = "1.25";
  // theme: the hub passes ?theme=light|dark when it embeds the page; standalone it follows the system unless toggled
  const THEMES = ["auto", "light", "dark"], THEME_LABEL = { auto: "◐", light: "☀", dark: "☾" }, THEME_TITLE = { auto: "Theme: follows the system", light: "Theme: light", dark: "Theme: dark" };
  const params = new URLSearchParams(location.search);
  function applyTheme(t) { if (t === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.setAttribute("data-theme", t); $("btn-theme").textContent = THEME_LABEL[t]; $("btn-theme").title = THEME_TITLE[t]; }
  let theme = "auto"; try { theme = localStorage.getItem("mls.theme") || "auto"; } catch (e) {}
  if (params.get("theme") === "dark" || params.get("theme") === "light") theme = params.get("theme");
  if (params.get("embedded") === "1") document.body.classList.add("embedded");
  // The Studio Hub page that embeds this one may hand over the signed-in person's sign-in token, once, so this Mac can
  // get its own key for the studio's shared Frame.io + Slack connection. Only the hub's own pages are listened to.
  const HUB_PAGES = ["https://anomalycreativeco.github.io", "http://localhost:8790", "http://127.0.0.1:8790"];
  let enrolling = false;
  window.addEventListener("message", async (e) => {
    if (!e.data) return;
    if (e.data.theme === "dark" || e.data.theme === "light") applyTheme(e.data.theme);
    if (typeof e.data.studioToken === "string" && HUB_PAGES.includes(e.origin) && !enrolling && state.cfg && !state.cfg.studio_connected) {
      enrolling = true;
      try { const d = await api("POST", "/api/studio/enroll", { idToken: e.data.studioToken }); state.cfg = d.config; await loadConfig(); await loadJobs(); }
      catch (err) { banner("Couldn't connect this Mac to the studio's Frame.io and Slack: " + esc(err.message)); }
      enrolling = false;
    }
  });
  const inHub = window.parent !== window;
  const askHubForSignIn = () => { if (inHub) window.parent.postMessage({ mlsStudio: "sign-in?" }, "*"); };
  // The team's jobs: the Studio Hub page around this one reads every Mac's jobs and passes them in.
  window.addEventListener("message", (e) => { if (e.data && e.data.teamJobs && HUB_PAGES.includes(e.origin)) { state.team = e.data.teamJobs; renderTeam(); } });
  // A Mac that is not connected posts no Slack note, so say so where it cannot be missed.
  function connectNote() {
    const c = state.cfg, el = $("connect-note");
    if (!c || c.studio_connected || c.dry_run) { el.innerHTML = ""; return; }
    el.innerHTML = `<div class="err"><b>This Mac isn't connected to the studio's Slack yet, so no delivery notes are being posted.</b> ` + (inHub
      ? "Make sure you are signed in to the Studio Hub, then reload this page. If this message stays, tell Daniel."
      : `Open MLS Studio inside the Studio Hub once and it connects itself: <a href="${esc(c.hub_page)}" target="_blank" rel="noopener">open it in the Studio Hub ↗</a>`) + "</div>";
  }
  applyTheme(theme);
  $("btn-theme").onclick = () => { theme = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length]; try { localStorage.setItem("mls.theme", theme); } catch (e) {} applyTheme(theme); };
  async function api(method, path, body) {
    const r = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
    const data = await r.json().catch(() => ({ error: r.status === 404
      ? "The server is running an older version than this page. Stop it with Ctrl-C and start it again, then reload."
      : "Bad response from the local server (HTTP " + r.status + ")" }));
    if (!r.ok || data.error) throw new Error(data.error || ("HTTP " + r.status));
    return data;
  }
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  function banner(html, kind) { $("banner").innerHTML = html ? `<div class="${kind || "flag"}">${html}</div>` : ""; }
  // A newer copy on the Studio Hub: say so, and take it in one click (the server swaps itself and restarts).
  function renderUpdate(u) {
    const el = $("update-bar");
    if (!u || !u.available) { el.innerHTML = ""; return; }
    const what = `<b>MLS Studio v${esc(u.latest)} is ready</b> (this Mac has v${esc(u.current)}).${u.notes ? " " + esc(u.notes) : ""}`;
    el.innerHTML = u.can_update
      ? `<div class="flag">${what} <button class="btn sm primary" id="update-now" style="margin-left:8px">Update now</button></div>`
      : `<div class="flag">${what} To update, press Control-C in the Terminal window running MLS Studio and paste: <code>curl -fsSL https://anomalycreativeco.github.io/mls-studio/install.sh | zsh</code></div>`;
    const b = $("update-now");
    if (b) b.onclick = async () => {
      b.disabled = true; b.textContent = "Updating…";
      try {
        await api("POST", "/api/update", {});
        el.innerHTML = `<div class="flag"><b>Updating to v${esc(u.latest)}…</b> MLS Studio restarts by itself; this page reloads in a few seconds.</div>`;
        const t = setInterval(async () => { try { const c = await api("GET", "/api/config"); if (c.version === u.latest) { clearInterval(t); location.reload(); } } catch (e) { /* restarting */ } }, 1500);
      } catch (err) { b.disabled = false; b.textContent = "Update now"; banner(esc(err.message), "err"); }
    };
  }
  setInterval(async () => { try { renderUpdate(await api("GET", "/api/update")); } catch (e) { /* offline */ } }, 15 * 60 * 1000);
  function setDot(id, ok, text) { const el = $(id); el.innerHTML = `<i class="dot ${ok === null ? "" : ok ? "ok" : "bad"}"></i>${text}`; }

  // ---------------------------------------------------------------- config --
  async function loadConfig() {
    state.cfg = await api("GET", "/api/config");
    const c = state.cfg;
    $("mls-limit").value = c.mls_limit_kb || 3999;
    fillNamingLists();
    $("appver").textContent = "v" + (c.version || APP_VERSION);
    renderUpdate(c.update);
    if (c.update && !c.update.latest) setTimeout(async () => { try { renderUpdate(await api("GET", "/api/update")); } catch (e) { /* offline */ } }, 8000);  // first check still in flight
    $("s-redirect").textContent = c.frameio_redirect_uri;
    if (c.dry_run) banner("<b>Dry run.</b> AutoHDR and Frame.io are simulated; nothing is uploaded and no credits are spent.", "flag");
    if (c.version !== APP_VERSION) { banner("<b>Restart needed.</b> This page is newer than the server behind it. In the terminal press Ctrl-C, run the start command again, then reload this page.", "flag"); return; }
    const ahReady = c.dry_run || (c.autohdr_client_id && c.secrets.autohdr_client_secret);
    const fioReady = c.dry_run || c.studio_connected || (c.frameio_client_id && c.secrets.frameio_client_secret && (c.frameio_mode === "s2s" || c.secrets.frameio_connected));
    if (!c.studio_connected && !c.dry_run) { askHubForSignIn(); setTimeout(connectNote, inHub ? 6000 : 0); } else connectNote();
    if (inHub) window.parent.postMessage({ mlsStudio: "team?" }, "*");
    setDot("status-autohdr", ahReady ? null : false, "AutoHDR");
    setDot("status-frameio", fioReady ? null : false, "Frame.io");
    const slackReady = c.studio_connected;
    setDot("status-slack", slackReady ? (c.slack_notify === false ? null : true) : false, "Slack" + (slackReady && c.slack_notify === false ? " · off" : ""));
    if (ahReady) loadModels().catch((e) => { setDot("status-autohdr", false, "AutoHDR"); banner("AutoHDR: " + esc(e.message) + ' — check <a href="#" id="open-settings-link">Settings</a>.'); });
    else banner('AutoHDR and Frame.io keys are not set up yet. Open <a href="#" id="open-settings-link">Settings</a> to add them (one time).');
    if (fioReady) loadAccounts().catch((e) => { setDot("status-frameio", false, "Frame.io"); $("fio-hint").textContent = e.message; });
    if (c.last_source && !state.source) { $("src-manual").value = c.last_source; }
    document.body.addEventListener("click", (e) => { if (e.target.id === "open-settings-link") { e.preventDefault(); openSettings(); } });
  }

  async function loadModels() {
    const d = await api("GET", "/api/autohdr/models");
    state.models = d.models; state.transforms = d.transforms;
    const me = await api("GET", "/api/autohdr/me").catch(() => null);
    state.balance = me ? me.credit_balance : null;
    setDot("status-autohdr", true, "AutoHDR" + (state.balance != null ? " · " + state.balance + " cr" : ""));
    fillModels("indoor-model", "indoor", state.cfg.default_indoor_model_id);
    fillModels("outdoor-model", "outdoor", state.cfg.default_outdoor_model_id);
    estimate();
  }
  // a look that bills its own per-photo price: every creator look, plus house looks priced above 1 credit (the Embers)
  const premium = (m) => m.type === "custom" || (m.style_credit_cost || 1) > 1;
  function fillModels(selId, slot, def) {
    const sel = $(selId);
    sel.innerHTML = '<option value="">Account default</option>';
    const groups = { House: [], Creator: [] };
    // AutoHDR tags a look "indoor", "outdoor" or "indoor/outdoor"; a blank tag also means either slot.
    // Matching the tag exactly dropped every two-slot look (Kasl, Editorial, Aura, Fuse, the Embers).
    const fits = (m) => !m.variant || String(m.variant).split("/").map((v) => v.trim()).includes(slot);
    state.models.filter(fits).forEach((m) => (m.type === "custom" ? groups.Creator : groups.House).push(m));
    for (const g of ["House", "Creator"]) {
      if (!groups[g].length) continue;
      const og = document.createElement("optgroup"); og.label = g === "House" ? "House looks" : "Creator looks (bill per photo)";
      groups[g].forEach((m) => {
        const o = document.createElement("option");
        o.value = m.id; o.textContent = m.name + (m.description ? " — " + m.description : "") + (premium(m) ? " · " + m.style_credit_cost + " cr" : "");
        og.appendChild(o);
      });
      sel.appendChild(og);
    }
    if (def) sel.value = String(def);
  }

  // ---------------------------------------------------------------- source --
  async function pick() {
    const r = await api("POST", "/api/pick-folder");
    if (r.cancelled) return;
    await scan(r.path);
  }
  async function scan(path) {
    try {
      const info = await api("POST", "/api/scan", { path });
      state.source = info;
      $("src-path").textContent = info.path; $("src-manual").value = info.path;
      prefillNaming(info.name);
      const chips = info.files.slice(0, 14).map((f) => `<span class="chip">${esc(f.name)}</span>`).join("") + (info.count > 14 ? `<span class="chip">+${info.count - 14} more</span>` : "");
      $("src-info").innerHTML = `<div class="stat"><b>${info.count}</b> photos · ${info.total_mb} MB${info.raw_count ? ` · <b>${info.raw_count}</b> RAW` : ""}${Object.keys(info.skipped || {}).length ? ` · <span style="color:var(--warn)">not photos, left out: ${esc(Object.entries(info.skipped).map(([k, v]) => `${v} ${k}`).join(", "))}</span>` : ""}${info.subfolders.length ? ` · subfolders ignored: ${esc(info.subfolders.join(", "))}` : ""}</div><div class="chipset" style="margin-top:8px">${chips}</div>`;
      if (info.raw_count && info.raw_count < info.count) $("src-info").innerHTML += `<p class="flag" style="margin-top:10px"><b>Mixed folder.</b> RAW and finished files together. AutoHDR takes both as camera files; the MLS resize only works on finished JPEG/PNG/HEIC/TIFF.</p>`;
      if (!info.count) $("src-info").innerHTML = `<div class="err">No photos found in that folder.</div>`;
      document.querySelector('input[name=kind][value=raw]').checked = true;
      estimate();
    } catch (e) { $("src-info").innerHTML = `<div class="err">${esc(e.message)}</div>`; state.source = null; estimate(); }
  }

  // --------------------------------------------------------------- frameio --
  const FOLDER_SVG = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M3 6.5A2.5 2.5 0 0 1 5.5 4h4.2c.6 0 1.2.2 1.6.7l1.2 1.3h6A2.5 2.5 0 0 1 21 8.5v9a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 17.5v-11Z"/></svg>';
  const FILE_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><rect x="4" y="5" width="16" height="14" rx="2"/><path d="m4 16 4.5-4.5 3.5 3.5 2.5-2.5L20 17"/><circle cx="15.5" cy="9.5" r="1.5"/></svg>';
  try { state.fio.view = localStorage.getItem("mls.fioView") || "grid"; } catch (e) { state.fio.view = "grid"; }
  state.fio.cache = {};

  async function loadAccounts() {
    const d = await api("GET", "/api/frameio/accounts");
    const sel = $("fio-account");
    sel.innerHTML = d.accounts.map((a) => `<option value="${esc(a.id)}">${esc(a.display_name || a.name || a.id)}</option>`).join("");
    setDot("status-frameio", true, "Frame.io");
    const last = state.cfg.frameio_last_folder;
    if (last && d.accounts.some((a) => a.id === last.account_id)) sel.value = last.account_id;
    state.fio.account_id = sel.value;
    await loadWorkspaces(last);
  }
  async function loadWorkspaces(last) {
    const d = await api("GET", `/api/frameio/workspaces?account_id=${encodeURIComponent(state.fio.account_id)}`);
    const sel = $("fio-workspace");
    sel.innerHTML = d.workspaces.map((w) => `<option value="${esc(w.id)}">${esc(w.name)}</option>`).join("");
    if (last && d.workspaces.some((w) => w.id === last.workspace_id)) sel.value = last.workspace_id;
    state.fio.workspace_id = sel.value;
    await loadProjects(last);
  }
  async function loadProjects(last) {
    const d = await api("GET", `/api/frameio/projects?account_id=${encodeURIComponent(state.fio.account_id)}&workspace_id=${encodeURIComponent(state.fio.workspace_id)}`);
    state.fio.projects = d.projects; state.fio.trail = []; state.fio.project_id = ""; state.fio.cache = {};
    renderPicker();
    if (last && last.project_id && d.projects.some((p) => p.id === last.project_id)) await openTrail(last.trail || [], last.project_id);
  }
  async function loadChildren(id) {
    if (!state.fio.cache[id]) {
      state.fio.cache[id] = { loading: true, folders: [], files: [] };
      renderPicker();
      try { state.fio.cache[id] = await api("GET", `/api/frameio/children?account_id=${encodeURIComponent(state.fio.account_id)}&folder_id=${encodeURIComponent(id)}`); }
      catch (e) { state.fio.cache[id] = { folders: [], files: [], error: e.message }; }
    }
    return state.fio.cache[id];
  }
  // trail = [{id, name}] from the project's root folder down to the folder we are in
  async function openTrail(trail, projectId) {
    state.fio.trail = trail.slice(); state.fio.project_id = projectId;
    renderPicker();
    for (const t of trail) await loadChildren(t.id);
    renderPicker();
    if (trail.length) usePicked();
  }
  function openProject(p) { return openTrail([{ id: p.root_folder_id, name: p.name }], p.id); }
  function openFolder(parentLevel, item) { return openTrail(state.fio.trail.slice(0, parentLevel + 1).concat([{ id: item.id, name: item.name }]), state.fio.project_id); }

  function renderPicker() {
    const f = state.fio;
    $("fio-projects").innerHTML = (f.projects || []).length
      ? f.projects.map((p) => `<div class="item ${f.project_id === p.id ? "sel" : ""}" data-project="${esc(p.id)}"><span>${esc(p.name)}</span></div>`).join("")
      : '<div class="item empty">No projects in this workspace</div>';
    document.querySelectorAll("#fio-view button").forEach((b) => b.classList.toggle("on", b.dataset.view === f.view));
    if (!f.trail.length) { $("fio-crumbs").innerHTML = '<span class="small">Choose a project</span>'; $("fio-body").innerHTML = '<div class="fempty">Pick a project on the left, or paste a next.frame.io link above.</div>'; return; }
    $("fio-crumbs").innerHTML = f.trail.map((t, i) => i < f.trail.length - 1 ? `<a data-i="${i}">${esc(t.name)}</a><span>›</span>` : `<b>${esc(t.name)}</b>`).join("");
    if (f.view === "columns") renderCols(); else renderGrid();
  }
  function renderGrid() {
    const cur = state.fio.trail[state.fio.trail.length - 1];
    const c = state.fio.cache[cur.id];
    const level = state.fio.trail.length - 1;
    if (!c || c.loading) { $("fio-body").innerHTML = '<div class="fempty">Loading…</div>'; return; }
    if (c.error) { $("fio-body").innerHTML = `<div class="fempty">${esc(c.error)}</div>`; return; }
    if (!c.folders.length && !c.files.length) { $("fio-body").innerHTML = '<div class="fempty">Empty folder. Deliver here and the shoot folder is created inside it.</div>'; return; }
    const folders = c.folders.map((d) => `<div class="tile" data-level="${level}" data-id="${esc(d.id)}" title="${esc(d.name)}"><div class="thumb">${FOLDER_SVG}</div><div class="name">${esc(d.name)}</div></div>`).join("");
    const files = (c.files || []).map((x) => `<div class="tile file" title="${esc(x.name)}"><div class="thumb">${x.thumb ? `<img src="${esc(x.thumb)}" alt="" loading="lazy">` : FILE_SVG}</div><div class="name">${esc(x.name)}</div></div>`).join("");
    $("fio-body").innerHTML = `<div class="tiles">${folders}${files}</div>`;
  }
  function renderCols() {
    const f = state.fio;
    const html = f.trail.map((t, i) => {
      const c = f.cache[t.id] || { loading: true, folders: [], files: [] };
      const selId = (f.trail[i + 1] || {}).id;
      let body;
      if (c.loading) body = '<div class="item empty">Loading…</div>';
      else if (c.error) body = `<div class="item empty">${esc(c.error)}</div>`;
      else if (!c.folders.length) body = '<div class="item empty">No subfolders. Deliver here.</div>';
      else body = c.folders.map((d) => `<div class="item ${selId === d.id ? "sel" : ""}" data-level="${i}" data-id="${esc(d.id)}"><span>${esc(d.name)}</span><span class="chev">›</span></div>`).join("");
      const foot = c.loading ? "" : `<div class="colfoot">${c.folders.length} folder${c.folders.length === 1 ? "" : "s"}${c.file_count ? ` · ${c.file_count} file${c.file_count === 1 ? "" : "s"}` : ""}</div>`;
      return `<div class="col"><div class="colhead" title="${esc(t.name)}">${esc(t.name)}</div><div class="items">${body}</div>${foot}</div>`;
    }).join("");
    $("fio-body").innerHTML = `<div class="cols">${html}</div>`;
    const el = $("fio-body").firstElementChild; el.scrollLeft = el.scrollWidth;
  }
  function usePicked(obj) {
    if (!obj && !state.fio.trail.length) return;
    const cur = state.fio.trail[state.fio.trail.length - 1];
    state.picked = obj || { account_id: state.fio.account_id, workspace_id: state.fio.workspace_id, project_id: state.fio.project_id, folder_id: cur.id, path: state.fio.trail.map((t) => t.name).join(" / "), trail: state.fio.trail.slice(), project_name: state.fio.trail[0].name };
    $("fio-picked").hidden = false;
    $("fio-picked").textContent = "Output folder: " + state.picked.path;
    suggestClient(); renderNaming();
    estimate();
  }
  async function useLink() {
    const url = $("fio-link").value.trim();
    if (!url) return;
    $("fio-hint").textContent = "Looking up that link…";
    try {
      const r = await api("POST", "/api/frameio/resolve", { url });
      $("fio-hint").textContent = "";
      if (r.account_id !== state.fio.account_id) { $("fio-account").value = r.account_id; state.fio.account_id = r.account_id; await loadWorkspaces(r); }
      else if (r.workspace_id && r.workspace_id !== state.fio.workspace_id) { $("fio-workspace").value = r.workspace_id; state.fio.workspace_id = r.workspace_id; await loadProjects(r); }
      else await openTrail(r.trail, r.project_id);
      if (!state.picked || state.picked.folder_id !== r.folder_id) usePicked(r);
    } catch (e) { $("fio-hint").textContent = e.message; }
  }

  // --------------------------------------------------------------- naming --
  // House standard: Client - Address_Shoot type  (RCH - 1208 Barcroft_Interior MLS). The server composes the
  // final name from these three fields; this mirrors it for the live preview.
  // the words already in use across the team's Frame.io folders
  const STANDARD_TYPES = ["MLS", "Interior MLS", "Exteriors", "Twilights", "Drone", "Reshoot", "Exterior Reshoot", "Interior Reshoot", "Staging", "Updated Exteriors"];
  const tidy = (v) => String(v || "").replace(/\s+/g, " ").trim();
  function naming() { return { client: tidy($("nm-client").value), address: tidy($("nm-address").value), type: tidy($("nm-type").value) }; }
  function namingComplete() { const n = naming(); return !!(n.client && n.address && n.type); }
  function composeName(n) { const safe = (v) => v.replace(/[\/\\:]+/g, "-"); return `${safe(n.client)} - ${safe(n.address)}_${safe(n.type)}`; }
  function renderNaming() {
    const n = naming(), el = $("nm-preview");
    const shown = { client: n.client || "Client", address: n.address || "Address", type: n.type || "Shoot type" };
    let html = "Shoot name: <b>" + esc(composeName(shown)) + "</b>" + (namingComplete() ? "" : " <span class=\"small\">— fill in all three</span>");
    // Frame.io files by address with the shoot type beneath it; the client is already the project.
    if (state.picked && $("do-frameio").checked) {
      const chain = frameioChain(shown, state.picked);
      const c = state.cfg || {}, sets = [c.highres_folder_name || "High Res"].concat($("do-resize").checked ? [c.mls_folder_name || "MLS"] : []);
      html += "<br>Frame.io: <b>" + esc([state.picked.path].concat(chain).join(" / ")) + "</b> / " + esc(sets.join(" + "));
    }
    el.innerHTML = html;
  }
  // mirrors frameio_chain() in server.py
  function frameioChain(n, picked) {
    if (!$("fio-shootfolder").checked) return [];
    const norm = (v) => tidy(v).toLowerCase(), trail = picked.trail || [], here = trail.length ? trail[trail.length - 1].name : "";
    const chain = [];
    if (norm(here) !== norm(n.address)) chain.push(n.address);
    if (norm(n.type) !== "mls") chain.push(n.type);
    return chain;
  }
  function fillNamingLists() {
    const c = state.cfg || {};
    const opt = (v) => `<option value="${esc(v)}"></option>`;
    $("nm-clients").innerHTML = (c.clients || []).map(opt).join("");
    const seen = new Set(STANDARD_TYPES.map((t) => t.toLowerCase()));
    $("nm-types").innerHTML = STANDARD_TYPES.concat((c.shoot_types || []).filter((t) => !seen.has(String(t).toLowerCase()))).map(opt).join("");
    renderNaming();
  }
  // A folder already named to the standard fills the fields; anything else is left for the editor to type.
  function prefillNaming(folderName) {
    const m = /^(.+?) - (.+)_([^_]+)$/.exec(folderName || "");
    if (m) { if (!$("nm-client").value) $("nm-client").value = m[1].trim(); if (!$("nm-address").value) $("nm-address").value = m[2].trim(); if (!$("nm-type").value) $("nm-type").value = m[3].trim(); }
    renderNaming();
  }
  // Picking the Frame.io folder suggests the client: the name last used with that project, else the project's name.
  function suggestClient() {
    const el = $("nm-client"), p = state.picked;
    if (!p || (el.value && el.dataset.auto !== "1")) return;
    const known = ((state.cfg || {}).client_by_project || {})[p.project_id];
    const guess = known || p.project_name || ((p.trail || [])[0] || {}).name || "";
    if (guess) { el.value = guess; el.dataset.auto = "1"; renderNaming(); }
  }

  // -------------------------------------------------------------- re-edit --
  // "This set should have been a different look": re-render some or all of a finished shoot's photos with
  // another AutoHDR look. Runs as its own job (re-render -> download -> MLS resize -> Frame.io).
  const re = { job: null, names: [], picked: new Set() };
  function reLook() { return state.models.find((m) => String(m.id) === $("re-look").value) || null; }
  function renderReEstimate() {
    const n = re.picked.size, m = reLook();
    $("re-count").textContent = `${n} of ${re.names.length} photos ticked`;
    $("re-run").disabled = !n || !m;
    $("re-run").textContent = n ? `Re-edit ${n} photo${n === 1 ? "" : "s"}` : "Re-edit";
    if (!m) { $("re-est").textContent = "Pick a look."; return; }
    const cost = m.style_credit_cost || 1, total = cost * n;
    $("re-est").innerHTML = `<b>${n}</b> × ${cost} credit${cost === 1 ? "" : "s"} = <b>${total}</b> credit${total === 1 ? "" : "s"}, charged by AutoHDR when the re-edit is submitted (failed photos are refunded)` + (state.balance != null ? ` · balance ${state.balance}` : "");
  }
  function openReedit(job) {
    const r = job.results || {};
    re.job = job; re.names = (r.highres_files || []).map((p) => p.split("/").pop()); re.picked = new Set(re.names);
    $("re-title").textContent = job.name + " · AutoHDR shoot #" + r.photoshoot_id;
    $("re-msg").innerHTML = "";
    const slotNote = (m) => (m.variant === "indoor" ? " (interior)" : m.variant === "outdoor" ? " (exterior)" : "");
    const groups = { House: [], Creator: [] };
    state.models.forEach((m) => (m.type === "custom" ? groups.Creator : groups.House).push(m));
    $("re-look").innerHTML = '<option value="">Choose a look…</option>' + ["House", "Creator"].map((g) => groups[g].length
      ? `<optgroup label="${g === "House" ? "House looks" : "Creator looks"}">` + groups[g].map((m) => `<option value="${m.id}">${esc(m.name + slotNote(m) + (m.description ? " — " + m.description : "") + " · " + (m.style_credit_cost || 1) + " cr")}</option>`).join("") + "</optgroup>" : "").join("");
    $("re-grid").innerHTML = re.names.map((n, i) => `<label class="thumb on" data-i="${i}"><img loading="lazy" alt="" src="/api/jobs/${encodeURIComponent(job.id)}/thumb?name=${encodeURIComponent(n)}" onerror="this.style.display='none'"><input type="checkbox" checked><span>${esc(n)}</span></label>`).join("");
    $("re-resize").checked = (job.options || {}).do_resize !== false;
    const hasFio = !!((job.frameio || {}).folder_id);
    $("re-frameio").checked = hasFio; $("re-frameio").disabled = !hasFio;
    renderReEstimate();
    $("reedit-dlg").showModal();
  }
  function setRePicked(names) {
    re.picked = new Set(names);
    $("re-grid").querySelectorAll(".thumb").forEach((t) => { const on = re.picked.has(re.names[+t.dataset.i]); t.classList.toggle("on", on); t.querySelector("input").checked = on; });
    renderReEstimate();
  }
  $("re-grid").addEventListener("change", (e) => {
    const t = e.target.closest(".thumb"); if (!t) return;
    const n = re.names[+t.dataset.i]; if (e.target.checked) re.picked.add(n); else re.picked.delete(n);
    t.classList.toggle("on", e.target.checked); renderReEstimate();
  });
  $("re-all").onclick = () => setRePicked(re.names);
  $("re-none").onclick = () => setRePicked([]);
  $("re-look").onchange = renderReEstimate;
  $("re-cancel").onclick = () => $("reedit-dlg").close();
  $("re-run").onclick = async () => {
    const m = reLook(); if (!m || !re.picked.size) return;
    $("re-run").disabled = true;
    try {
      const job = await api("POST", `/api/jobs/${re.job.id}/reedit`, { model_id: m.id, model_name: m.name, cost: m.style_credit_cost || 1,
        names: re.names.filter((n) => re.picked.has(n)), do_resize: $("re-resize").checked, do_frameio: $("re-frameio").checked });
      $("reedit-dlg").close();
      banner(`Started <b>${esc(job.name)}</b>.`, "picked");
      await loadJobs();
    } catch (e) { $("re-msg").innerHTML = `<div class="err">${esc(e.message)}</div>`; renderReEstimate(); }
  };

  // ------------------------------------------------------------- estimate --
  function opts() {
    return {
      do_autohdr: $("do-autohdr").checked, do_resize: $("do-resize").checked, do_frameio: $("do-frameio").checked,
      kind: document.querySelector("input[name=kind]:checked").value,
      indoor_model_id: $("indoor-model").value ? +$("indoor-model").value : null,
      outdoor_model_id: $("outdoor-model").value ? +$("outdoor-model").value : null,
      enhancements: { grass: $("enh-grass").checked, declutter: $("enh-declutter").checked, fireplace: $("enh-fireplace").checked, tv_replacement: $("enh-tv").checked, tv_mode: $("enh-tv-mode").value },
      reedit_prompt: $("reedit").value.trim(), mls_limit_kb: +$("mls-limit").value || 3999,
      indoor_model_name: ($("indoor-model").selectedOptions[0] || {}).textContent.split(" — ")[0] || null,
      outdoor_model_name: ($("outdoor-model").selectedOptions[0] || {}).textContent.split(" — ")[0] || null,
    };
    if (!o.indoor_model_id) o.indoor_model_name = null;
    if (!o.outdoor_model_id) o.outdoor_model_name = null;
  }
  function estimate() {
    const o = opts();
    $("step-edit").classList.toggle("off", !o.do_autohdr);
    $("fio-area").style.display = o.do_frameio ? "" : "none";
    const parts = [];
    let ok = !!(state.source && state.source.count);
    if (!state.source) parts.push("Choose a folder to begin.");
    else {
      parts.push(`<b>${state.source.count}</b> files`);
      if (o.do_autohdr) {
        let per = 1; const costs = [];
        for (const id of [o.indoor_model_id, o.outdoor_model_id]) { const m = state.models.find((x) => x.id === id); if (m && premium(m)) costs.push(m.style_credit_cost); }
        if (o.reedit_prompt) per += 1;
        const hi = per + (costs.length ? Math.max(...costs) : 0);
        parts.push(o.kind === "raw" ? "AutoHDR HDR edit" : "AutoHDR enhance");
        parts.push(`≈ <b>${per === hi ? per : per + "–" + hi}</b> credit${hi > 1 ? "s" : ""} per finished photo${o.kind === "raw" ? " (brackets merge, so photos &lt; files)" : ""}` + (state.balance != null ? ` · balance ${state.balance}` : ""));
      }
      if (o.do_resize) parts.push(`MLS set under ${o.mls_limit_kb} KB`);
      if (o.do_frameio) { parts.push(state.picked ? `→ Frame.io: ${esc(state.picked.path)}` : "<span style='color:var(--warn)'>pick a Frame.io folder</span>"); if (!state.picked) ok = false; }
      if (!(o.do_autohdr || o.do_resize || o.do_frameio)) { parts.push("<span style='color:var(--warn)'>turn on at least one stage</span>"); ok = false; }
    }
    if (state.source && !namingComplete()) { parts.push("<span style='color:var(--warn)'>name the shoot: client, address and shoot type</span>"); ok = false; }
    $("est").innerHTML = parts.join(" · ");
    $("btn-run").disabled = !ok;
  }

  async function run() {
    $("btn-run").disabled = true;
    try {
      const o = opts();
      const job = await api("POST", "/api/jobs", { source: state.source.path, naming: naming(), options: o, frameio: state.picked ? Object.assign({}, state.picked, { create_shoot_folder: $("fio-shootfolder").checked, share: $("fio-share").checked, share_downloads: $("fio-share-dl").checked }) : null });
      banner(`Started <b>${esc(job.name)}</b>. You can close this tab; the job keeps running while the server is up.`, "picked");
      await loadJobs();
    } catch (e) { banner(esc(e.message), "err"); }
    estimate();
  }

  // ------------------------------------------------------------------ jobs --
  async function loadJobs() {
    const d = await api("GET", "/api/jobs");
    state.jobs = d.jobs; renderJobs();
    const active = d.jobs.some((j) => j.status === "running" || j.status === "queued");
    const wanted = active ? 3000 : 10000;
    if (state.pollingEvery !== wanted) { if (state.polling) clearInterval(state.polling); state.polling = setInterval(loadJobs, wanted); state.pollingEvery = wanted; }
  }
  const STEP_LABEL = { notify: "Posting to Slack", create: "Creating shoot", upload: "Uploading to AutoHDR", commit: "Committing", process: "AutoHDR processing", reedit: "Re-editing", restyle: "Re-editing with the new look", download: "Downloading high-res", resize: "Resizing for MLS", frameio: "Uploading to Frame.io", done: "Done" };
  function renderJobs() {
    const el = $("jobs");
    if (!state.jobs.length) { el.innerHTML = '<p class="small">No jobs yet.</p>'; return; }
    el.innerHTML = state.jobs.map((j) => {
      const p = j.progress || {}; const pct = p.total ? Math.round((p.current / p.total) * 100) : 0;
      const running = j.status === "running";
      const r = j.results || {};
      const links = [];
      if (r.highres_dir) links.push(`<a href="#" data-open="${esc(r.highres_dir)}">Open High Res</a>`);
      if (r.mls_dir) links.push(`<a href="#" data-open="${esc(r.mls_dir)}">Open MLS</a>`);
      if (r.share_url) links.push(`<a href="${esc(r.share_url)}" target="_blank" rel="noopener">Share link (client) ↗</a>`);
      if (r.share_error) links.push(`<span class="small" style="color:var(--amber)">Share link failed: ${esc(r.share_error)}</span>`);
      if (r.frameio_shoot_url) links.push(`<a href="${esc(r.frameio_shoot_url)}" target="_blank" rel="noopener">Frame.io folder ↗</a>`);
      for (const k in r.frameio_links || {}) if (r.frameio_links[k] && !r.frameio_shoot_url) links.push(`<a href="${esc(r.frameio_links[k])}" target="_blank" rel="noopener">Frame.io › ${esc(k)} ↗</a>`);
      if (r.photoshoot_id) links.push(`<span class="small">AutoHDR shoot #${esc(r.photoshoot_id)}</span>`);
      if (r.slack_posted) links.push(`<span class="small">Slack: posted</span>`);
      if (r.slack_error && !r.slack_posted) links.push(`<span class="small" style="color:var(--amber)">Slack failed: ${esc(r.slack_error)}</span>`);
      const noNote = j.status === "done" && !r.slack_posted && (r.slack_skipped === "not_connected" || r.slack_error);
      const noteFlag = noNote ? `<div class="flag"><b>No Slack note was posted for this delivery.</b> ${r.slack_error ? esc(r.slack_error) : "This Mac wasn't connected to the studio's Slack when it finished."} <button class="btn sm primary" data-act="notify" data-id="${j.id}" style="margin-left:8px">Post the Slack note</button></div>` : "";
      const failedResize = (r.resize_failed || []).length ? `<div class="flag"><b>${r.resize_failed.length} could not get under the limit:</b> ${esc(r.resize_failed.join(", "))}</div>` : "";
      const rsJob = (j.options || {}).restyle;
      // through 1.12 a re-edit delivered the earlier look again; the real re-render is still in AutoHDR
      const stale = rsJob && j.status === "done" && r.restyle_jobs && !r.restyle_promoted;
      const staleFlag = stale ? `<div class="flag"><b>This re-edit delivered the first edit again.</b> AutoHDR made the new look but MLS Studio (before 1.13) downloaded the old version. The re-edited photos are still in AutoHDR and already paid for. <button class="btn sm primary" data-act="refetch" data-id="${j.id}" style="margin-left:8px">Fetch the re-edited photos</button></div>` : "";
      const lostFlag = (r.restyle_lost_edits || []).length ? `<div class="flag"><b>${r.restyle_lost_edits.length} had an edit on top of the first look that a fresh render does not carry over — check them:</b> ${esc(r.restyle_lost_edits.join(", "))}</div>` : "";
      const btns = [];
      if (running) btns.push(`<button class="btn sm" data-act="cancel" data-id="${j.id}">Cancel</button>`);
      if (["failed", "interrupted", "cancelled"].includes(j.status)) btns.push(`<button class="btn sm primary" data-act="resume" data-id="${j.id}">Resume</button>`);
      if (j.status === "done" && r.photoshoot_id && (r.highres_files || []).length) btns.push(`<button class="btn sm" data-reedit="${j.id}" title="Re-render some or all of these photos with a different look">Re-edit…</button>`);
      if (!running) btns.push(`<button class="btn sm danger" data-act="delete" data-id="${j.id}">Remove</button>`);
      return `<div class="job">
        <div class="head"><div><span class="title">${esc(j.name)}</span> <span class="pill ${esc(j.status)}">${esc(j.status)}</span></div><div class="row">${btns.join("")}</div></div>
        <div class="sub">${j.files.length} files · ${esc(j.source)} · ${new Date(j.created * 1000).toLocaleString()}</div>
        ${running || j.status === "queued" ? `<div class="bar ${p.total ? "" : "indet"}"><i style="width:${pct}%"></i></div><div class="label">${esc(STEP_LABEL[j.step] || j.step || "Starting")}${p.label ? " · " + esc(p.label) : ""}${p.total ? ` · ${p.current}/${p.total}` : ""}</div>` : ""}
        ${j.error ? `<div class="err">${esc(j.error)}</div>` : ""}
        ${failedResize}${staleFlag}${lostFlag}${noteFlag}
        ${links.length ? `<div class="links">${links.join("")}</div>` : ""}
        <details ${running ? "open" : ""}><summary>Log</summary><pre class="log">${esc((j.log || []).slice(-40).join("\n"))}</pre></details>
      </div>`;
    }).join("");
  }
  // Everyone else's jobs from the last week, newest first. Read-only: the work itself is on their Mac.
  function renderTeam() {
    const mine = (state.cfg || {}).hub_slug, rows = [];
    for (const slug in state.team || {}) {
      if (slug === mine) continue;
      const ed = state.team[slug] || {};
      for (const j of ed.jobs || []) rows.push({ j, who: ed.name || slug, seen: ed.at || 0 });
    }
    rows.sort((a, b) => (b.j.updated || 0) - (a.j.updated || 0));
    $("team-lane").hidden = !rows.length;
    $("team-jobs").innerHTML = rows.slice(0, 40).map(({ j, who, seen }) => {
      const p = j.progress || {}, live = j.status === "running" || j.status === "queued";
      const quiet = live && Date.now() - seen > 5 * 60000;       // a running Mac reports every minute
      const pct = p.total ? Math.round((p.current / p.total) * 100) : 0;
      const bits = [esc(who)];
      if (j.photos) bits.push(j.photos + " photos");
      if (j.client) bits.push(esc(j.client));
      bits.push(new Date((j.finished || j.updated || j.created || 0) * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }));
      const links = [];
      if (j.share_url) links.push(`<a href="${esc(j.share_url)}" target="_blank" rel="noopener">Share link (client) ↗</a>`);
      if (j.shoot_url) links.push(`<a href="${esc(j.shoot_url)}" target="_blank" rel="noopener">Frame.io folder ↗</a>`);
      return `<div class="job">
        <div class="head"><div><span class="title">${esc(j.name || "Shoot")}</span> <span class="pill ${esc(quiet ? "interrupted" : j.status)}">${quiet ? "no signal" : esc(j.status)}</span></div></div>
        <div class="sub">${bits.join(" · ")}</div>
        ${live && !quiet ? `<div class="bar ${p.total ? "" : "indet"}"><i style="width:${pct}%"></i></div><div class="label">${esc(STEP_LABEL[j.step] || j.step || "Starting")}${p.total ? ` · ${p.current}/${p.total}` : ""}</div>` : ""}
        ${j.error ? `<div class="err">${esc(j.error)}</div>` : ""}
        ${links.length ? `<div class="links">${links.join("")}</div>` : ""}
      </div>`;
    }).join("");
  }
  $("jobs").addEventListener("click", async (e) => {
    const a = e.target.closest("[data-act]"); const o = e.target.closest("[data-open]");
    const re = e.target.closest("[data-reedit]");
    if (re) { const job = state.jobs.find((x) => x.id === re.dataset.reedit); if (job) openReedit(job); return; }
    if (o) { e.preventDefault(); api("POST", "/api/open", { path: o.dataset.open }); }
    if (a) { try { await api("POST", `/api/jobs/${a.dataset.id}/${a.dataset.act}`); await loadJobs(); } catch (err) { banner(esc(err.message), "err"); } }
  });

  // -------------------------------------------------------------- settings --
  function openSettings() {
    const c = state.cfg;
    $("s-ah-id").value = c.autohdr_client_id || ""; $("s-ah-secret").value = ""; $("s-ah-secret").placeholder = c.secrets.autohdr_client_secret ? "•••••••• (saved in Keychain)" : "";
    document.querySelector(`input[name=fio-mode][value=${c.frameio_mode || "user"}]`).checked = true;
    $("s-fio-id").value = c.frameio_client_id || ""; $("s-fio-secret").value = ""; $("s-fio-secret").placeholder = c.secrets.frameio_client_secret ? "•••••••• (saved in Keychain)" : "";
    $("s-limit").value = c.mls_limit_kb; $("s-hr-name").value = c.highres_folder_name; $("s-mls-name").value = c.mls_folder_name;
    $("s-slack-notify").checked = c.slack_notify !== false; $("s-studio-result").textContent = "";
    $("s-studio-state").textContent = c.studio_connected
      ? "Connected through the Studio Hub" + (c.studio_email ? " (" + c.studio_email + ")" : "") + ". Uploads go to Frame.io under the studio account and delivery notes go to the studio's Slack channel. There is nothing to set up on this Mac."
      : "Not connected yet. Open MLS Studio inside the Studio Hub (Post, then MLS Studio) while signed in, and this Mac connects itself. Until then Slack notes are skipped and Frame.io uses this Mac's own sign-in below.";
    $("s-fio-own").hidden = !!c.studio_connected;
    $("s-fio-result").textContent = c.secrets.frameio_connected ? "Connected as a Frame.io user." : "";
    $("s-hub-key").value = ""; $("s-hub-key").placeholder = c.secrets.hub_sync_key ? "•••••••• (saved in Keychain)" : "from Daniel";
    $("s-editor-name").value = c.editor_name || ""; $("s-hub-sync").checked = c.hub_sync !== false; $("s-hub-result").textContent = "";
    $("settings-msg").innerHTML = ""; $("s-ah-result").textContent = "";
    $("settings").showModal();
  }
  async function saveSettings(silent) {
    const body = {
      autohdr_client_id: $("s-ah-id").value.trim(), autohdr_client_secret: $("s-ah-secret").value.trim(),
      frameio_mode: document.querySelector("input[name=fio-mode]:checked").value, frameio_client_id: $("s-fio-id").value.trim(), frameio_client_secret: $("s-fio-secret").value.trim(),
      mls_limit_kb: +$("s-limit").value || 3999, highres_folder_name: $("s-hr-name").value.trim() || "High Res", mls_folder_name: $("s-mls-name").value.trim() || "MLS",
      slack_notify: $("s-slack-notify").checked,
      hub_sync_key: $("s-hub-key").value.trim(), editor_name: $("s-editor-name").value.trim(), hub_sync: $("s-hub-sync").checked,
    };
    state.cfg = await api("POST", "/api/config", body);
    $("s-ah-secret").value = ""; $("s-fio-secret").value = ""; $("s-hub-key").value = "";
    if (!silent) { $("settings").close(); await loadConfig(); }
  }
  $("btn-settings").onclick = openSettings;
  $("s-close").onclick = () => $("settings").close();
  $("s-save").onclick = () => saveSettings().catch((e) => ($("settings-msg").innerHTML = `<div class="err">${esc(e.message)}</div>`));
  $("s-ah-test").onclick = async () => { $("s-ah-result").textContent = "Testing…"; try { await saveSettings(true); const me = await api("GET", "/api/autohdr/me"); $("s-ah-result").innerHTML = `<span class="ok">✓ ${esc(me.email)} · ${me.credit_balance} credits · scopes: ${esc((me.scopes || []).join(" "))}</span>`; } catch (e) { $("s-ah-result").innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`; } };
  $("s-fio-test").onclick = async () => { $("s-fio-result").textContent = "Testing…"; try { await saveSettings(true); const d = await api("GET", "/api/frameio/me"); $("s-fio-result").innerHTML = `<span class="ok">✓ ${esc(d.me.name || d.me.email || "signed in")} · ${d.accounts.length} account${d.accounts.length === 1 ? "" : "s"}</span>`; } catch (e) { $("s-fio-result").innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`; } };
  // Adobe's sign-in page refuses to load inside another page's frame, and the Studio Hub shows MLS Studio in one,
  // so Connect opens the sign-in in its own tab and this page watches for the sign-in to finish.
  let fioWatch = null;
  function watchFrameioConnect(mark) {
    clearInterval(fioWatch);
    const until = Date.now() + 10 * 60 * 1000;
    fioWatch = setInterval(async () => {
      let c; try { c = await api("GET", "/api/config"); } catch (e) { return; }
      if (c.secrets.frameio_connected && Number(c.frameio_token_expiry || 0) !== mark) { clearInterval(fioWatch); state.cfg = c; $("s-fio-result").innerHTML = `<span class="ok">✓ Frame.io connected. Press Test to check it.</span>`; }
      else if (Date.now() > until) clearInterval(fioWatch);
    }, 3000);
  }
  $("s-fio-connect").onclick = async () => {
    const framed = window.self !== window.top;
    const tab = window.open("about:blank", "_blank"); // opened on the click itself, so the browser allows it
    try {
      await saveSettings(true);
      if (document.querySelector("input[name=fio-mode]:checked").value !== "user") { if (tab) tab.close(); $("s-fio-result").textContent = "Connect is for the OAuth Web App mode. Server-to-Server needs no sign-in — press Test."; return; }
      const url = location.origin + "/api/frameio/connect", mark = Number(state.cfg.frameio_token_expiry || 0);
      if (tab) { tab.location.href = url; $("s-fio-result").innerHTML = `Finish the Adobe sign-in in the tab that just opened, then come back here. <a href="${url}" target="_blank" rel="noopener">Open it again</a>`; watchFrameioConnect(mark); }
      else if (!framed) window.location.href = url;
      else { $("s-fio-result").innerHTML = `The browser blocked the sign-in tab. <a href="${url}" target="_blank" rel="noopener">Open the Adobe sign-in</a>, finish it there, then come back here.`; watchFrameioConnect(mark); }
    } catch (e) { if (tab) tab.close(); $("s-fio-result").textContent = e.message; }
  };
  $("s-studio-test").onclick = async () => { $("s-studio-result").textContent = "Checking…"; try { const d = await api("POST", "/api/studio/test"); const bad = []; if (!d.slack.ok) bad.push("Slack: " + (d.slack.detail || "not connected")); if (!d.frameio.ok) bad.push("Frame.io: " + (d.frameio.detail || "not connected")); $("s-studio-result").innerHTML = bad.length ? `<span style="color:var(--bad)">${esc(bad.join(" · "))}</span>` : `<span class="ok">✓ Frame.io and Slack are both connected.</span>`; } catch (e) { $("s-studio-result").innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`; } };
  $("s-hub-test").onclick = async () => { $("s-hub-result").textContent = "Reporting…"; try { await saveSettings(true); const d = await api("POST", "/api/hub/test"); $("s-hub-result").innerHTML = `<span class="ok">✓ ${esc(d.message)}</span>`; } catch (e) { $("s-hub-result").innerHTML = `<span class="err">${esc(e.message)}</span>`; } };
  $("s-hub-clear").onclick = async () => { await api("POST", "/api/config", { hub_clear: true }); state.cfg = await api("GET", "/api/config"); openSettings(); $("s-hub-result").textContent = "Removed."; };
  $("s-fio-disconnect").onclick = async () => { await api("POST", "/api/config", { frameio_disconnect: true }); $("s-fio-result").textContent = "Disconnected."; state.cfg = await api("GET", "/api/config"); };

  // ---------------------------------------------------------------- wiring --
  $("btn-pick").onclick = () => pick().catch((e) => banner(esc(e.message), "err"));
  $("btn-scan").onclick = () => scan($("src-manual").value.trim());
  $("src-manual").addEventListener("keydown", (e) => { if (e.key === "Enter") scan($("src-manual").value.trim()); });
  $("btn-run").onclick = run;
  ["fio-shootfolder", "do-frameio", "do-resize"].forEach((id) => $(id).addEventListener("change", renderNaming));
  ["nm-client", "nm-address", "nm-type"].forEach((id) => $(id).addEventListener("input", () => { if (id === "nm-client") $("nm-client").dataset.auto = ""; renderNaming(); estimate(); }));
  ["do-autohdr", "do-resize", "do-frameio", "indoor-model", "outdoor-model", "reedit", "mls-limit", "enh-grass", "enh-declutter", "enh-fireplace", "enh-tv"].forEach((id) => $(id).addEventListener("change", estimate));
  document.querySelectorAll("input[name=kind]").forEach((r) => r.addEventListener("change", estimate));
  $("reedit").addEventListener("input", estimate);
  $("fio-account").onchange = async () => { state.fio.account_id = $("fio-account").value; state.picked = null; $("fio-picked").hidden = true; await loadWorkspaces(); estimate(); };
  $("fio-workspace").onchange = async () => { state.fio.workspace_id = $("fio-workspace").value; state.picked = null; $("fio-picked").hidden = true; await loadProjects(); estimate(); };
  $("fio-projects").onclick = (e) => { const d = e.target.closest("[data-project]"); if (!d) return; const p = state.fio.projects.find((x) => x.id === d.dataset.project); if (p) openProject(p); };
  $("fio-crumbs").onclick = (e) => { const a = e.target.closest("a[data-i]"); if (!a) return; openTrail(state.fio.trail.slice(0, +a.dataset.i + 1), state.fio.project_id); };
  $("fio-body").onclick = (e) => { const d = e.target.closest("[data-id][data-level]"); if (!d) return; const c = state.fio.cache[state.fio.trail[+d.dataset.level].id]; const it = c && c.folders.find((x) => x.id === d.dataset.id); if (it) openFolder(+d.dataset.level, it); };
  $("fio-view").onclick = (e) => { const b = e.target.closest("button[data-view]"); if (!b) return; state.fio.view = b.dataset.view; try { localStorage.setItem("mls.fioView", state.fio.view); } catch (err) {} renderPicker(); };
  $("fio-link-go").onclick = useLink;
  $("fio-link").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); useLink(); } });

  loadConfig().then(() => {
    if (!location.search.includes("frameio=connected")) return;
    history.replaceState({}, "", "/");
    // The sign-in tab that Connect opened lands here: say so and get out of the way of the page it came from.
    if (window.opener) { banner("<b>Frame.io connected.</b> You can close this tab — MLS Studio is waiting in the tab you started from.", "picked"); setTimeout(() => { try { window.close(); } catch (e) {} }, 2500); }
    else banner("Frame.io connected.", "picked");
  });
  loadJobs();
})();
