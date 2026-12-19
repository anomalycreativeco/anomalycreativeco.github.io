// Anomaly Sound Search. Waits for the Content Grabber worker on this Mac (127.0.0.1:8770) to hand over one sound to
// look up, opens that sound's page in a background tab, reads the reel list (scan.js), reports back and closes the tab.
const HOST = "http://127.0.0.1:8770";
let key = null, looping = false;
const waiting = new Map();          // job id -> { tabId, resolve, timer }

async function getKey() {
  if (!key) key = (await (await fetch(chrome.runtime.getURL("key.json"))).json()).key;
  return key;
}
async function tell(path, body) {
  try {
    await fetch(HOST + path, { method: "POST", headers: { "Content-Type": "application/json", "X-Sound-Key": await getKey() }, body: JSON.stringify(body) });
  } catch (e) { /* the worker is not running; it will ask again */ }
}
function finish(id, message) {
  const w = waiting.get(id);
  if (!w) return;
  waiting.delete(id);
  clearTimeout(w.timer);
  if (w.tabId != null) chrome.tabs.remove(w.tabId).catch(() => {});
  tell("/found", message).then(w.resolve);
}
chrome.runtime.onMessage.addListener(msg => {
  if (!msg || !msg.job || !waiting.has(msg.job)) return;
  if (msg.done) finish(msg.job, msg);
  else tell("/progress", msg);
});
chrome.tabs.onRemoved.addListener(tabId => {
  for (const [id, w] of waiting) if (w.tabId === tabId) { w.tabId = null; finish(id, { job: id, done: true, error: "closed" }); }
});

function loaded(tabId) {
  return new Promise(resolve => {
    const t = setTimeout(() => { chrome.tabs.onUpdated.removeListener(on); resolve(); }, 25000);
    function on(id, info) { if (id === tabId && info.status === "complete") { clearTimeout(t); chrome.tabs.onUpdated.removeListener(on); resolve(); } }
    chrome.tabs.onUpdated.addListener(on);
  });
}
async function run(job) {
  if (!/^https:\/\/www\.instagram\.com\/(reels\/audio\/\d+|reel\/[A-Za-z0-9_-]+)\/$/.test(job.url)) return tell("/found", { job: job.id, done: true, error: "page" });
  await new Promise(async resolve => {
    const w = { tabId: null, resolve: resolve, timer: setTimeout(() => finish(job.id, { job: job.id, done: true, error: "timeout" }), 170000) };
    waiting.set(job.id, w);
    try {
      const tab = await chrome.tabs.create({ url: job.url, active: false });
      w.tabId = tab.id;
      await loaded(tab.id);
      await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["scan.js"] });
      await chrome.scripting.executeScript({ target: { tabId: tab.id }, args: [job],
        func: j => { soundScan(j, m => chrome.runtime.sendMessage(m)); } });
    } catch (e) {
      finish(job.id, { job: job.id, done: true, error: "page", detail: String(e).slice(0, 160) });
    }
  });
}
async function loop() {
  if (looping) return;
  looping = true;
  try {
    for (;;) {
      let r;
      try { r = await fetch(HOST + "/work?wait=22", { headers: { "X-Sound-Key": await getKey() }, cache: "no-store" }); }
      catch (e) { break; }                       // worker not running: the alarm tries again in half a minute
      if (r.status === 204) continue;
      if (!r.ok) break;
      await run(await r.json());
    }
  } finally { looping = false; }
}
chrome.alarms.create("wake", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(loop);
chrome.runtime.onStartup.addListener(loop);
chrome.runtime.onInstalled.addListener(loop);
loop();
