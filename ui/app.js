"use strict";
// Nachtschicht Montage – Oberfläche. Spricht per /api/... mit dem lokalen Python-Teil.

const token = new URLSearchParams(location.search).get("token") || "";
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const media = (path, params) => path + "?" + new URLSearchParams({ ...params, token });
const fmt = (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
const fmtPrecise = (t) => `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`;
// Restzeit lesbar: "noch ca. 4 Min", "noch < 1 Min", "noch ca. 1 Std 10 Min"
function fmtEta(sec) {
  if (sec == null || !isFinite(sec)) return "Restzeit wird berechnet …";
  if (sec < 60) return "noch < 1 Min";
  const min = Math.round(sec / 60);
  if (min < 60) return `noch ca. ${min} Min`;
  return `noch ca. ${Math.floor(min / 60)} Std ${min % 60} Min`;
}

async function api(name, body = {}) {
  const r = await fetch("/api/" + name, {
    method: "POST",
    headers: { "X-Token": token, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await r.json();
  if (data.error) throw new Error(data.error);
  return data;
}

function toast(msg, bad = false) {
  const el = document.createElement("div");
  el.className = "toast" + (bad ? " bad" : "");
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), bad ? 7000 : 4000);
}

const run = (fn) => async (...args) => {
  try { await fn(...args); } catch (e) { toast(e.message, true); }
};

let S = null;                 // letzter Stand vom Server
let firstLoad = true;
const selected = new Set();   // ausgewählte Kill-IDs
const known = new Set();      // bereits gesehene Kill-IDs (neue werden automatisch ausgewählt)
let libFilter = "all";
let clips = [];
let lastLibHtml = "";
let musicInfo = null;
let lastJobState = "";

// ---------- Einstellungen ----------
async function saveSettings(part) {
  const res = await api("settings", part);
  S.settings = res.settings;
}

function fillSettings(s) {
  $("#name").value = s.name || "";
  $("#watchEnabled").checked = !!s.watch_enabled;
  $("#watchFolder").textContent = s.watch_folder || "Kein Ordner gewählt";
  $("#outDir").textContent = s.out_dir || "";
  $("#useDrop").checked = !!s.use_drop;
  $("#musicStart").value = s.music_start ?? 0;
  $("#gap").value = s.gap;
  $("#gapVal").textContent = `${s.gap} s`;
  $("#gameVolume").value = s.game_volume;
  $("#gameVolumeVal").textContent = `${s.game_volume} %`;
  $("#onlyHs").checked = !!s.only_headshots;
  setSeg("#mode", s.mode);
  setSeg("#beatStep", String(s.beat_step));
  $("#startField").hidden = !!s.use_drop && !!(musicInfo && musicInfo.drop != null);
}

function setSeg(sel, value) {
  document.querySelectorAll(sel + " button").forEach((b) => b.classList.toggle("on", b.dataset.v === value));
}

let nameTimer;
$("#name").addEventListener("input", () => {
  clearTimeout(nameTimer);
  nameTimer = setTimeout(run(async () => {
    const name = $("#name").value.trim();
    if (name.length >= 3 && name !== S.settings.name) {
      await saveSettings({ name });
      toast("Name gespeichert – deine Aufnahmen werden neu durchsucht.");
    }
  }), 900);
});

$("#watchEnabled").addEventListener("change", run(async (e) => {
  if (e.target.checked && !S.settings.watch_folder) {
    e.target.checked = false;
    toast("Bitte zuerst den Aufnahmeordner wählen.", true);
    return;
  }
  await saveSettings({ watch_enabled: e.target.checked });
  toast(e.target.checked ? "Überwachung an: neue Aufnahmen werden automatisch durchsucht." : "Überwachung aus.");
}));

$("#pickWatch").addEventListener("click", run(async () => {
  const { paths } = await api("pick", { kind: "folder" });
  if (paths.length) {
    await saveSettings({ watch_folder: paths[0] });
    fillSettings(S.settings);
  }
}));

$("#pickOut").addEventListener("click", run(async () => {
  const { paths } = await api("pick", { kind: "folder" });
  if (paths.length) {
    await saveSettings({ out_dir: paths[0] });
    fillSettings(S.settings);
  }
}));

$("#addVideos").addEventListener("click", run(async () => {
  const { paths } = await api("pick", { kind: "videos" });
  if (!paths.length) return;
  const { added } = await api("add", { paths });
  toast(added ? `${added} Aufnahme(n) hinzugefügt – Kills werden gesucht.` : "Diese Aufnahmen sind schon in der Bibliothek.");
  poll();
}));

// ---------- Tabs ----------
document.querySelectorAll(".tab").forEach((tab) => tab.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
  $("#tab-library").hidden = tab.dataset.tab !== "library";
  $("#tab-montage").hidden = tab.dataset.tab !== "montage";
  if (tab.dataset.tab === "montage") replan();
}));

// ---------- Bibliothek ----------
document.querySelectorAll("#libFilter button").forEach((b) => b.addEventListener("click", () => {
  libFilter = b.dataset.v;
  setSeg("#libFilter", libFilter);
  renderLibrary(true);
}));
$("#selAll").addEventListener("click", () => { visibleKills().forEach((k) => selected.add(k.id)); renderLibrary(true); scheduleReplan(); });
$("#selNone").addEventListener("click", () => { visibleKills().forEach((k) => selected.delete(k.id)); renderLibrary(true); scheduleReplan(); });

function visibleKills() {
  return (S?.recordings || []).flatMap((r) => r.kills.filter((k) => libFilter === "all" || k.headshot));
}

const STATUS = { fertig: "Fertig", sucht: "Wird durchsucht", wartet: "Wartet", fehler: "Fehler" };

function renderLibrary(force = false) {
  const recs = S.recordings;
  $("#libEmpty").hidden = recs.length > 0;
  const html = recs.map((r) => {
    const kills = r.kills.filter((k) => libFilter === "all" || k.headshot);
    const hs = r.kills.filter((k) => k.headshot).length;
    const date = r.mtime ? new Date(r.mtime * 1000).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" }) : "";
    const meta = [date, r.duration ? fmt(r.duration) + " min" : "", r.status === "fertig" ? `${r.kills.length} Kills · ${hs} Headshots` : ""].filter(Boolean).join(" · ");
    const scanning = r.status === "sucht" && S.scan.current === r.name;
    return `<div class="rec">
      <div class="rec-head">
        <div class="rec-main"><div class="rec-title" title="${esc(r.path)}">${esc(r.name)}</div><div class="rec-meta">${esc(meta)}</div></div>
        <span class="status ${r.status}">${STATUS[r.status] || r.status}${scanning ? ` · ${Math.round(S.scan.progress * 100)} % · ${fmtEta(S.scan.eta)}` : ""}</span>
        <button class="icon-btn" title="Neu durchsuchen" data-rescan="${r.id}">↻</button>
        <button class="icon-btn" title="Aus Bibliothek entfernen" data-remove="${r.id}">✕</button>
      </div>
      ${scanning ? `<div class="bar"><div style="width:${Math.round(S.scan.progress * 100)}%"></div></div>` : ""}
      ${r.error ? `<div class="err">${esc(r.error)}</div>` : ""}
      ${kills.length ? `<div class="kills">${kills.map((k) => `
        <span class="kill ${selected.has(k.id) ? "sel" : ""}" data-kill="${k.id}" title="${esc(k.victim)}">
          <span class="t">${fmtPrecise(k.t)}</span>${k.headshot ? '<span class="hs">HS</span>' : ""}<span>${esc(k.victim.slice(0, 16))}</span>
        </span>`).join("")}</div>` : ""}
    </div>`;
  }).join("");
  if (force || html !== lastLibHtml) {
    $("#recordings").innerHTML = html;
    lastLibHtml = html;
  }
  const all = recs.flatMap((r) => r.kills);
  $("#killBadge").textContent = all.length;
  $("#selCount").textContent = `${all.filter((k) => selected.has(k.id)).length} ausgewählt`;
}

$("#recordings").addEventListener("click", run(async (e) => {
  const kill = e.target.closest("[data-kill]");
  if (kill) {
    const id = kill.dataset.kill;
    selected.has(id) ? selected.delete(id) : selected.add(id);
    renderLibrary(true);
    scheduleReplan();
    return;
  }
  const rescan = e.target.closest("[data-rescan]");
  if (rescan) { await api("rescan", { id: Number(rescan.dataset.rescan) }); toast("Wird neu durchsucht."); poll(); return; }
  const remove = e.target.closest("[data-remove]");
  if (remove && confirm("Diese Aufnahme aus der Bibliothek entfernen? (Die Videodatei bleibt erhalten.)")) {
    await api("remove", { id: Number(remove.dataset.remove) });
    poll();
  }
}));

// ---------- Song ----------
async function loadMusic() {
  const path = S.settings.music;
  if (!path) { musicInfo = null; renderMusic(); return; }
  $("#songName").textContent = path.split(/[\\/]/).pop();
  $("#songMeta").textContent = "Analysiere Beats und Drop …";
  try {
    musicInfo = await api("music", { path });
  } catch (e) {
    musicInfo = null;
    toast(e.message, true);
  }
  renderMusic();
}

function renderMusic() {
  if (!musicInfo) {
    $("#songName").textContent = S?.settings.music ? S.settings.music.split(/[\\/]/).pop() : "Kein Song gewählt";
    $("#songMeta").textContent = "";
    $("#startField").hidden = false;
    return;
  }
  const drop = musicInfo.drop != null ? `Drop bei ${fmt(musicInfo.drop)}` : "kein klarer Drop";
  $("#songName").textContent = musicInfo.name;
  $("#songMeta").textContent = `${musicInfo.tempo} BPM · ${fmt(musicInfo.length)} · ${drop}`;
  $("#startField").hidden = !!S.settings.use_drop && musicInfo.drop != null;
}

$("#pickMusic").addEventListener("click", run(async () => {
  const { paths } = await api("pick", { kind: "music" });
  if (!paths.length) return;
  await saveSettings({ music: paths[0] });
  await loadMusic();
}));
$("#useDrop").addEventListener("change", run(async (e) => { await saveSettings({ use_drop: e.target.checked }); renderMusic(); }));
$("#musicStart").addEventListener("change", run(async (e) => { await saveSettings({ music_start: Math.max(0, Number(e.target.value) || 0) }); }));

// ---------- Schnitt-Optionen ----------
document.querySelectorAll("#mode button").forEach((b) => b.addEventListener("click", run(async () => {
  setSeg("#mode", b.dataset.v); await saveSettings({ mode: b.dataset.v }); replan();
})));
document.querySelectorAll("#beatStep button").forEach((b) => b.addEventListener("click", run(async () => {
  setSeg("#beatStep", b.dataset.v); await saveSettings({ beat_step: Number(b.dataset.v) });
})));
$("#gap").addEventListener("input", (e) => { $("#gapVal").textContent = `${e.target.value} s`; });
$("#gap").addEventListener("change", run(async (e) => { await saveSettings({ gap: Number(e.target.value) }); replan(); }));
$("#gameVolume").addEventListener("input", (e) => { $("#gameVolumeVal").textContent = `${e.target.value} %`; });
$("#gameVolume").addEventListener("change", run(async (e) => { await saveSettings({ game_volume: Number(e.target.value) }); }));
$("#onlyHs").addEventListener("change", run(async (e) => { await saveSettings({ only_headshots: e.target.checked }); replan(); }));

// ---------- Clips ----------
let replanTimer;
function scheduleReplan() { clearTimeout(replanTimer); replanTimer = setTimeout(replan, 500); }
const clipKey = (c) => c.kills.join(",");

async function replan() {
  if (!S) return;
  const ids = S.recordings.flatMap((r) => r.kills.map((k) => k.id)).filter((id) => selected.has(id));
  try {
    const res = await api("plan", { kill_ids: ids });
    // Eigene Reihenfolge so weit wie möglich behalten.
    const order = new Map(clips.map((c, i) => [clipKey(c), i]));
    const kept = res.clips.filter((c) => order.has(clipKey(c))).sort((a, b) => order.get(clipKey(a)) - order.get(clipKey(b)));
    const fresh = res.clips.filter((c) => !order.has(clipKey(c)));
    clips = [...kept, ...fresh];
  } catch (e) {
    toast(e.message, true);
  }
  renderClips();
}

function renderClips() {
  $("#clipBadge").textContent = clips.length;
  $("#clipsEmpty").hidden = clips.length > 0;
  const rec = (id) => S.recordings.find((r) => r.id === id);
  $("#clips").innerHTML = clips.map((c, i) => {
    const r = rec(c.rec);
    const multi = c.kills.length > 1;
    return `<div class="clip" draggable="true" data-i="${i}">
      <div class="thumb" data-preview="${i}">
        <img loading="lazy" src="${media("/media/thumb", { rec: c.rec, t: c.t })}" alt="">
        <div class="play">▶</div>
        <span class="num">${i + 1}</span>
      </div>
      <button class="x" title="Clip entfernen" data-del="${i}">✕</button>
      <div class="clip-body">
        <span class="clip-label ${multi ? "multi" : ""}">${esc(c.label)}</span>
        ${c.headshots ? `<span class="hs">${c.headshots > 1 ? c.headshots + "× " : ""}HS</span>` : ""}
        <span class="clip-sub" title="${esc(r ? r.name : "")}">${fmtPrecise(c.t)} · ${esc(c.victims.join(", "))}</span>
        <span class="arrows"><button data-move="${i}" data-dir="-1" title="Nach vorn">◀</button><button data-move="${i}" data-dir="1" title="Nach hinten">▶</button></span>
      </div>
    </div>`;
  }).join("");
}

let dragFrom = null;
const clipsEl = $("#clips");
clipsEl.addEventListener("dragstart", (e) => {
  const el = e.target.closest(".clip");
  if (!el) return;
  dragFrom = Number(el.dataset.i);
  el.classList.add("dragging");
  e.dataTransfer.effectAllowed = "move";
});
clipsEl.addEventListener("dragend", () => document.querySelectorAll(".clip").forEach((c) => c.classList.remove("dragging", "over")));
clipsEl.addEventListener("dragover", (e) => {
  const el = e.target.closest(".clip");
  if (!el) return;
  e.preventDefault();
  document.querySelectorAll(".clip.over").forEach((c) => c !== el && c.classList.remove("over"));
  el.classList.add("over");
});
clipsEl.addEventListener("drop", (e) => {
  const el = e.target.closest(".clip");
  if (!el || dragFrom === null) return;
  e.preventDefault();
  const to = Number(el.dataset.i);
  const [item] = clips.splice(dragFrom, 1);
  clips.splice(to, 0, item);
  dragFrom = null;
  renderClips();
});
clipsEl.addEventListener("click", (e) => {
  const del = e.target.closest("[data-del]");
  if (del) {
    const [c] = clips.splice(Number(del.dataset.del), 1);
    c.kills.forEach((id) => selected.delete(id));   // auch in der Bibliothek abwählen
    renderClips();
    renderLibrary(true);
    return;
  }
  const mv = e.target.closest("[data-move]");
  if (mv) {
    const i = Number(mv.dataset.move), j = i + Number(mv.dataset.dir);
    if (j < 0 || j >= clips.length) return;
    [clips[i], clips[j]] = [clips[j], clips[i]];
    renderClips();
    return;
  }
  const pv = e.target.closest("[data-preview]");
  if (pv) {
    const c = clips[Number(pv.dataset.preview)];
    openPlayer(`Clip ${Number(pv.dataset.preview) + 1} · ${c.label}`, media("/media/preview", { rec: c.rec, start: c.start, end: c.end }));
  }
});
$("#replan").addEventListener("click", () => { clips = []; replan(); });

// ---------- Player ----------
function openPlayer(title, src) {
  $("#playerTitle").textContent = title;
  const v = $("#playerVideo");
  v.src = src;
  $("#player").showModal();
  v.play().catch(() => {});
}
$("#closePlayer").addEventListener("click", () => $("#player").close());
$("#player").addEventListener("close", () => { const v = $("#playerVideo"); v.pause(); v.removeAttribute("src"); v.load(); });

// ---------- Montage erstellen ----------
$("#buildBtn").addEventListener("click", run(async () => {
  if (!S.settings.music) { toast("Bitte zuerst im Tab „Montage“ einen Song wählen.", true); return; }
  if (!clips.length) await replan();
  if (!clips.length) { toast("Keine Clips – wähle in der Bibliothek Kills aus.", true); return; }
  await api("build", { clips: clips.map((c) => c.kills) });
  poll();
}));
$("#cancelBtn").addEventListener("click", run(async () => { await api("cancel"); }));
$("#playResult").addEventListener("click", () => {
  const p = S.job.result;
  if (p) openPlayer("Deine Montage", media("/media/output", { path: p }));
});
$("#showResult").addEventListener("click", run(async () => { await api("open", { path: S.job.result }); }));

function renderJob() {
  const j = S.job;
  const state = JSON.stringify([j.running, j.result, j.error]);
  $("#buildBtn").disabled = j.running;
  $("#cancelBtn").hidden = !j.running;
  $("#result").hidden = j.running || !j.result;
  $("#jobBar").style.width = `${Math.round((j.running || j.result ? j.progress : 0) * 100)}%`;
  if (j.running) $("#jobText").textContent = (j.message || "Arbeite …") + (j.eta != null ? ` · ${fmtEta(j.eta)}` : "");
  else if (j.error) $("#jobText").textContent = "Fehler: " + j.error;
  else if (j.result) $("#jobText").textContent = "Fertig: " + j.result.split(/[\\/]/).pop();
  if (!firstLoad && state !== lastJobState) {
    if (!j.running && j.result && !j.error) toast("Deine Montage ist fertig! 🎉");
    if (!j.running && j.error) toast(j.error, true);
  }
  lastJobState = state;
}

function renderScan() {
  const sc = S.scan;
  const pill = $("#scanPill");
  let text = "Bereit";
  if (sc.current) text = sc.waiting
      ? `Durchsuche ${sc.waiting + 1} Aufnahmen · alle fertig ${fmtEta(sc.eta_total).replace("noch ", "in ")}`
      : `Durchsuche ${sc.current} · ${Math.round(sc.progress * 100)} % · ${fmtEta(sc.eta)}`;
  else if (sc.waiting) text = `${sc.waiting} Aufnahme(n) warten`;
  else if (S.settings.watch_enabled && S.settings.watch_folder) text = "Überwacht: " + S.settings.watch_folder.split(/[\\/]/).pop();
  if (!S.settings.name) text = "Bitte Ingame-Namen eintragen";
  pill.classList.toggle("busy", !!sc.current || !!S.job.running);
  $("#scanText").textContent = text;
}

// ---------- Abgleich mit dem Server ----------
async function poll() {
  try {
    S = await api("state");
  } catch (e) {
    $("#scanText").textContent = "Keine Verbindung";
    return;
  }
  let newKills = false;
  for (const r of S.recordings) for (const k of r.kills) {
    if (!known.has(k.id)) { known.add(k.id); selected.add(k.id); newKills = true; }
  }
  if (firstLoad) {
    fillSettings(S.settings);
    loadMusic();   // nicht abwarten: die Bibliothek soll sofort erscheinen
  }
  renderLibrary();
  renderScan();
  renderJob();
  if (newKills && !firstLoad) scheduleReplan();
  if (firstLoad) { replan(); firstLoad = false; }
}

poll();
setInterval(poll, 1000);
