(() => {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const state = { photo: null, loc: null, place: null, perm: "idle", result: null, talk: null, user: null };
  const LANGS = {
    en: ["English", "en-IN", "Hello! I'm {n}. How are you today?"],
    kn: ["ಕನ್ನಡ", "kn-IN", "ನಮಸ್ಕಾರ! ನಾನು {n}. ನೀವು ಹೇಗಿದ್ದೀರಿ?"],
    hi: ["हिन्दी", "hi-IN", "नमस्ते! मैं {n} हूँ। आप कैसे हैं?"],
    ta: ["தமிழ்", "ta-IN", "வணக்கம்! நான் {n}. நீங்கள் எப்படி இருக்கிறீர்கள்?"],
    te: ["తెలుగు", "te-IN", "నమస్కారం! నేను {n}. మీరు ఎలా ఉన్నారు?"],
    ml: ["മലയാളം", "ml-IN", "നമസ്കാരം! ഞാൻ {n}. സുഖമാണോ?"],
    mr: ["मराठी", "mr-IN", "नमस्कार! मी {n}. तुम्ही कसे आहात?"],
    bn: ["বাংলা", "bn-IN", "নমস্কার! আমি {n}। আপনি কেমন আছেন?"]
  };
  const DUR = { 0: "1 minute", 1: "1 month", 3: "3 months", 6: "6 months", 12: "1 year" };

  /* ---------- helpers ---------- */
  let tt;
  function toast(msg) {
    const t = $("#toast"); t.textContent = msg; t.classList.add("show");
    clearTimeout(tt); tt = setTimeout(() => t.classList.remove("show"), 3400);
  }
  const busy = (on, text) => { $("#busy").hidden = !on; if (text) $("#busyText").textContent = text; };
  async function api(url, opts) {
    let r;
    try { r = await fetch(url, opts); } catch { throw new Error("Can't reach the server. Is it running?"); }
    let d = null; try { d = await r.json(); } catch { }
    if (!r.ok) {
      const det = d && d.detail;
      throw new Error(typeof det === "string" ? det : Array.isArray(det) ? "Please check the details you entered." : `Request failed (${r.status})`);
    }
    return d;
  }
  const store = {
    get(k, def) { try { return JSON.parse(localStorage.getItem(k)) ?? def; } catch { return def; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { } }
  };
  const tokens = {
    get: id => (store.get("tt_tokens", {}))[id] || null,
    set(id, tok) { const m = store.get("tt_tokens", {}); m[id] = tok; store.set("tt_tokens", m); },
    del(id) { const m = store.get("tt_tokens", {}); delete m[id]; store.set("tt_tokens", m); },
    // Backward-compatible alias for callers using tokens.delete().
    delete(id) { this.del(id); }
  };
  const remember = id => { const l = store.get("tt_my_trees", []); if (!l.includes(id)) store.set("tt_my_trees", [id, ...l]); };
  const ROLE = { main: "Main guardian", co: "Co-guardian" };
  const roleBadge = r => r ? `<span class="role-badge ${r === "main" ? "main" : "co"}">${ROLE[r] || ""}</span>` : "";
  const fmtDate = iso => new Date(iso + "Z").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  function cleanCompletionText(value, guardianName = "Tree Guardian") {
    return String(value || "")
      .replace(/\r\n?/g, "\n")
      .replace(/^\s*#{1,6}\s*/gm, "")
      .replace(/^\s*---+\s*$/gm, "")
      .replace(/Dear\s+\[Recipient(?:'|’)s Name\],?/gi, `Dear ${guardianName},`)
      .replace(/\[Recipient(?:'|’)s Name\]/gi, guardianName)
      .replace(/\[Your Name\]/gi, guardianName)
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  }
  const fmtDist = m => m < 1000 ? Number(m).toFixed(1) + " m" : (m / 1000).toFixed(2) + " km";
  // Calculate each tree's distance from the current GPS fix independently.
  // This avoids accidentally reusing a shared/stale distance value between cards.
  function distanceFromUser(lat, lng, treeLat, treeLng) {
    const values = [lat, lng, treeLat, treeLng].map(Number);
    if (!values.every(Number.isFinite) || Math.abs(values[0]) > 90 || Math.abs(values[2]) > 90 || Math.abs(values[1]) > 180 || Math.abs(values[3]) > 180) return null;
    const rad = v => v * Math.PI / 180;
    const dLat = rad(values[2] - values[0]), dLng = rad(values[3] - values[1]);
    const a = Math.sin(dLat / 2) ** 2 + Math.cos(rad(values[0])) * Math.cos(rad(values[2])) * Math.sin(dLng / 2) ** 2;
    return 6371000 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  }
  const num = (v, d = 5) => Number(v).toFixed(d);

  /* ---------- router ---------- */
  const views = ["home", "capture", "result", "tree", "talk", "adopt", "dashboard", "nearby", "mytrees", "help"];
  const navMap = { result: "capture", tree: "mytrees", talk: "mytrees", adopt: "mytrees", dashboard: "mytrees" };
  function route() {
    const [n0, arg] = location.hash.slice(1).split("/");
    const name = views.includes(n0) ? n0 : "home";
    views.forEach(v => $("#view-" + v).hidden = v !== name);
    $$("[data-nav]").forEach(a => a.classList.toggle("active", a.dataset.nav === (navMap[name] || name)));
    if (name !== "talk" && "speechSynthesis" in window) speechSynthesis.cancel();
    window.scrollTo({ top: 0 });
    const run = { result: showResult, tree: () => loadTree(arg), talk: () => openTalk(arg), adopt: () => openAdopt(arg), dashboard: () => loadDashboard(arg), nearby: loadNearby, mytrees: loadMyTrees, help: openHelp }[name];
    if (run) run().catch(e => toast(e.message));
  }
  window.addEventListener("hashchange", route);

  /* ---------- 2. photo capture ---------- */
  function setPhoto(file) {
    if (!file) return;
    if (!file.type.startsWith("image/")) return toast("Please choose an image file.");
    if (file.size > 15 * 1024 * 1024) return toast("Image is too large (max 15 MB).");
    if (state.photo) URL.revokeObjectURL(state.photo.url);
    state.photo = { file, url: URL.createObjectURL(file) };
    $("#preview").src = state.photo.url; $("#preview").hidden = false; $("#dzEmpty").hidden = true;
    $("#dropzone").classList.add("has"); $("#btnRemove").hidden = false;
    refresh();
    if (state.perm === "idle") openModal();
  }
  function clearPhoto() {
    if (state.photo) URL.revokeObjectURL(state.photo.url);
    state.photo = null; $("#preview").hidden = true; $("#dzEmpty").hidden = false;
    $("#dropzone").classList.remove("has"); $("#btnRemove").hidden = true;
    $("#inputCamera").value = $("#inputGallery").value = "";
    refresh();
  }
  $("#btnCamera").onclick = () => $("#inputCamera").click();
  $("#btnGallery").onclick = () => $("#inputGallery").click();
  $("#inputCamera").onchange = e => setPhoto(e.target.files[0]);
  $("#inputGallery").onchange = e => setPhoto(e.target.files[0]);
  $("#btnRemove").onclick = clearPhoto;
  const dz = $("#dropzone");
  ["dragenter", "dragover"].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.add("drag"); }));
  ["dragleave", "drop"].forEach(ev => dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.remove("drag"); }));
  dz.addEventListener("drop", e => setPhoto(e.dataTransfer.files[0]));
  $$("[data-action]").forEach(a => a.addEventListener("click", () => {
    const w = a.dataset.action;
    setTimeout(() => $(w === "camera" ? "#inputCamera" : "#inputGallery").click(), 60);
  }));

  /* ---------- 3. location ---------- */
  function openModal() { $("#locModal").hidden = false; $("#mYes").focus(); }
  function closeModal() { $("#locModal").hidden = true; }
  $("#mNo").onclick = closeModal;
  $("#mYes").onclick = () => { closeModal(); requestLocation(); };
  $("#locModal").addEventListener("click", e => { if (e.target.id === "locModal") closeModal(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape") closeModal(); });

  function requestLocation() {
    if (!("geolocation" in navigator)) { state.perm = "unsupported"; refresh(); return toast("Geolocation is not supported on this device."); }
    state.perm = "loading"; refresh();
    navigator.geolocation.getCurrentPosition(
      p => {
        state.loc = { lat: p.coords.latitude, lng: p.coords.longitude, acc: p.coords.accuracy };
        state.perm = "ok"; refresh(); toast("Location captured ✓"); lookupPlace();
        if (location.hash === "#nearby") loadNearby().catch(e => toast(e.message));
      },
      err => { state.perm = err.code === 1 ? "denied" : "idle"; refresh(); toast(err.code === 1 ? "Location permission was denied." : "Couldn't get your location. Try again."); },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 30000 }
    );
  }
  ["#btnLocate", "#btnNearLocate", "#locChip"].forEach(s => $(s).addEventListener("click", () => {
    if (state.perm === "ok") return requestLocation();
    if (state.perm === "denied") return toast("Enable location for this site in your browser settings, then try again.");
    openModal();
  }));

  const placeText = p => p ? [p.area, p.city].filter(Boolean).join(", ") : "";
  async function lookupPlace() {
    const { lat, lng } = state.loc; state.place = null; refresh();
    try { state.place = await api(`/api/geocode?lat=${lat}&lng=${lng}`); } catch { }
    if (!placeText(state.place)) {   // fallback: free client-side service, no key needed
      try {
        const r = await fetch(`https://api.bigdatacloud.net/data/reverse-geocode-client?latitude=${lat}&longitude=${lng}&localityLanguage=en`);
        const j = await r.json();
        state.place = { area: j.locality && j.locality !== j.city ? j.locality : null, city: j.city || j.principalSubdivision || null, state: j.principalSubdivision, country: j.countryName };
      } catch { }
    }
    refresh();
  }

  const copy = {
    idle: ["Location not shared", "Allow GPS access to register this tree and check whether it was already uploaded.", "Allow Location Access"],
    loading: ["Finding your position…", "Please confirm the browser permission prompt.", "Locating…"],
    ok: ["Location captured", "Latitude and longitude will be saved with this tree.", "Update Location"],
    denied: ["Permission denied", "Location is blocked. Enable it in your browser's site settings to continue.", "Try Again"],
    unsupported: ["Not supported", "This device or browser cannot provide GPS location.", "Unavailable"]
  };
  function refresh() {
    const [t, d, b] = copy[state.perm];
    $("#locCard").dataset.state = state.perm;
    $("#locTitle").textContent = t; $("#locDesc").textContent = d; $("#btnLocate span").textContent = b;
    $("#btnLocate").disabled = state.perm === "loading" || state.perm === "unsupported";
    $("#coords").hidden = state.perm !== "ok";
    if (state.loc) {
      $("#latVal").textContent = num(state.loc.lat) + "°"; $("#lngVal").textContent = num(state.loc.lng) + "°";
      $("#accVal").textContent = "±" + Math.round(state.loc.acc) + " m";
    }
    const pl = $("#placeLine"), pt = placeText(state.place);
    pl.hidden = state.perm !== "ok";
    if (state.perm === "ok") pl.innerHTML = pt ? `📍 ${esc(pt)}<small>${esc([state.place.state, state.place.country].filter(Boolean).join(", "))}</small>` : "Finding area and city…";
    const chip = $("#locChip");
    chip.className = "loc-chip" + (state.perm === "ok" ? " on" : state.perm === "denied" ? " denied" : "");
    $("#locChipText").textContent = { ok: (state.place && state.place.city) || "Location on", denied: "Blocked", loading: "Locating…" }[state.perm] || "Location off";
    $("#dotPhoto").classList.toggle("ok", !!state.photo);
    $("#dotLoc").classList.toggle("ok", state.perm === "ok");
    $("#btnIdentify").disabled = !(state.photo && state.perm === "ok");
  }

  /* ---------- 4. identification ---------- */
  async function runIdentify(file, extras, answers, busyText) {
    const fd = new FormData();
    fd.append("photo", file); fd.append("latitude", state.loc.lat); fd.append("longitude", state.loc.lng);
    extras.forEach(x => fd.append("extra_photos", x.file));
    fd.append("extra_labels", JSON.stringify(extras.map(x => x.label)));
    fd.append("answers", JSON.stringify(answers));
    busy(true, busyText);
    try { return await api("/api/trees/identify", { method: "POST", body: fd }); }
    finally { busy(false); }
  }
  $("#btnIdentify").onclick = async () => {
    try {
      const d = await runIdentify(state.photo.file, [], {}, "Identifying your tree…");
      resetRegPicker();
      state.result = { ...d, file: state.photo.file, url: state.photo.url, loc: { ...state.loc }, place: d.place && placeText(d.place) ? d.place : state.place, extras: [], answers: {} };
      location.hash = "result";
    } catch (e) { toast(e.message); }
  };

  function heroHtml(o) {
    const h = o.height != null ? `≈ ${o.height} m` : "Not available";
    const a = o.age != null ? `≈ ${o.age} years` : "Need a few details";
    const an = o.age != null ? o.ageNote : "Answer the questions below and I will estimate it.";
    return `<div class="th-photo">${o.photo ? `<img src="${esc(o.photo)}" alt="${esc(o.name)}">` : ""}</div>
      <div class="th-info">
        <span class="chip">${esc(o.code)}</span>
        <h2>${esc(o.name)}</h2><p class="sci">${esc(o.sci)}</p>
        <dl class="stats">
          <div class="stat"><dt>Confidence</dt><dd>${Math.round(o.conf)}%</dd><div class="bar"><i style="width:${Math.min(100, o.conf)}%"></i></div></div>
          <div class="stat"><dt>Est. height</dt><dd>${h}</dd></div>
          <div class="stat"><dt>Approx. age</dt><dd>${a}</dd><small>${esc(an)}</small></div>
          <div class="stat"><dt>Location</dt><dd style="font-size:.95rem">${o.place ? esc(o.place) : "–"}</dd><small>${num(o.lat)}°, ${num(o.lng)}°</small></div>
        </dl>
        ${o.notes ? `<p class="note">${esc(o.notes)}</p>` : ""}
      </div>`;
  }

  // Guardian info for an already-registered tree. The server sends first names only
  // (or "Anonymous guardian") and never messages, so nothing private is shown here.
  function guardianLine(d) {
    const g = d.guardian;
    if (!g || !g.has_guardian) {
      return `<div class="dup-guard"><span><strong>No guardian yet.</strong> This tree is waiting for someone to care for it.</span>
        <a class="btn btn-heart btn-sm" href="#adopt/${d.id}"><svg><use href="#i-heart"/></svg>Adopt this tree</a></div>`;
    }
    const names = g.guardians.map(x => `${esc(x.name)}${roleBadge(x.role)} (until ${fmtDate(x.until)})`).join(", ");
    const more = g.guardian_count > g.guardians.length ? ` +${g.guardian_count - g.guardians.length} more` : "";
    return `<div class="dup-guard"><span><strong>Guardian${g.guardian_count === 1 ? "" : "s"}:</strong> ${names}${more}</span></div>`;
  }

  async function showResult() {
    const r = state.result;
    if (!r) { location.hash = "capture"; return; }
    const i = r.identification;
    $("#resHero").innerHTML = heroHtml({
      photo: r.url, code: r.tree_code, name: i.common_name, sci: i.scientific_name, conf: i.confidence,
      height: i.estimated_height_m, age: i.approx_age_years, ageNote: i.age_basis, lat: r.loc.lat, lng: r.loc.lng, notes: i.notes, place: placeText(r.place)
    });
    renderFollowUp();
    ensureRegPicker();
    const box = $("#dupBox"), likely = r.duplicates.some(d => d.match === "likely");
    if (!r.duplicates.length) {
      box.className = "dup ok";
      box.innerHTML = `<h3>✓ No similar tree found nearby</h3><p>Checked GPS location, species and image similarity. This looks like a new tree.</p>`;
    } else {
      box.className = "dup " + (likely ? "warn" : "maybe");
      box.innerHTML = `<h3>${likely ? "This tree may already be registered" : "A similar tree is registered close by"}</h3>
        <p>Based on GPS distance, species and image similarity. If it's the same tree, open it instead of registering again.</p>
        <div class="dup-list">${r.duplicates.map(d => `<div class="dup-card"><a class="dup-item" href="#tree/${d.id}">
          ${d.photo_url ? `<img src="${esc(d.photo_url)}" alt="">` : "<img alt=''>"}
          <div><strong>${esc(d.common_name)}</strong><small>${esc(d.tree_code)} · ${fmtDist(d.distance_m)} away</small></div>
          <span class="badge ${d.match}">${d.match === "likely" ? "Likely same" : "Possible"}</span></a>
          ${guardianLine(d)}</div>`).join("")}</div>`;
    }
    $("#btnRegister span").textContent = likely ? "Register as a new tree anyway" : "Register this tree";
  }

  /* A set of labelled photo slots. Returns { files, complete(), reset() }. */
  function photoPicker(root, slots) {
    const files = {};
    root.innerHTML = `<div class="slot-grid">${slots.map(sl => `<div class="slot" data-slot="${sl.key}">
      <b>${esc(sl.label)} <span class="req" title="Required">*</span></b><small>${esc(sl.hint)}</small>
      <img alt="" hidden><button class="btn btn-ghost-dark btn-sm" type="button" data-pick="${sl.key}">Take / upload photo</button>
      <input type="file" accept="image/*" hidden data-file="${sl.key}"></div>`).join("")}</div>`;
    $$("[data-pick]", root).forEach(b => b.onclick = () => $(`[data-file="${b.dataset.pick}"]`, root).click());
    $$("[data-file]", root).forEach(inp => inp.onchange = () => {
      const f = inp.files[0]; if (!f) return;
      if (!f.type.startsWith("image/") || f.size > 15 * 1024 * 1024) { inp.value = ""; return toast("Please choose an image under 15 MB."); }
      const box = $(`[data-slot="${inp.dataset.file}"]`, root), img = $("img", box);
      if (img.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
      files[inp.dataset.file] = f; img.src = URL.createObjectURL(f); img.hidden = false; box.classList.add("filled");
      $("[data-pick]", box).textContent = "Change photo";
    });
    return {
      files,
      complete: () => slots.every(sl => files[sl.key]),
      missing: () => slots.filter(sl => !files[sl.key]).map(sl => sl.label),
      reset() { Object.keys(files).forEach(k => delete files[k]); root.innerHTML = ""; }
    };
  }
  const REG_SLOTS = [
    { key: "side", label: "Side view of the tree", hint: "Stand to one side so the trunk and branches show in profile." },
    { key: "sur1", label: "Surroundings: photo 1", hint: "The area around the tree: buildings, road, fence or other landmarks." },
    { key: "sur2", label: "Surroundings: photo 2", hint: "The same area from another direction." },
    { key: "full", label: "Full tree photo", hint: "The whole tree from the ground to the top of the crown." }
  ];
  let regPicker = null;
  function ensureRegPicker() {
    const box = $("#regPhotosBox");
    if (regPicker) return;
    box.innerHTML = `<h3>📸 Reference photos for this tree</h3>
      <p class="why">These are stored with the tree. If it is ever cut down, fresh photos from the same spot are compared with them to confirm it. All 4 are required.</p><div id="regSlots"></div>`;
    regPicker = photoPicker($("#regSlots"), REG_SLOTS);
  }
  function resetRegPicker() { if (regPicker) regPicker.reset(); regPicker = null; $("#regPhotosBox").innerHTML = ""; }

  /* AI asks for what it needs: more photos and details, any number of rounds */
  function renderFollowUp() {
    const r = state.result, box = $("#followBox"), fu = r.identification.follow_up;
    if (!fu) { box.hidden = true; box.innerHTML = ""; return; }
    r.pending = {};   // id -> {file,label}
    const photos = fu.photos.map(p => `<div class="fu-item"><span>📷 ${esc(p.label)}</span>
      <div class="fu-pick"><button class="btn btn-ghost-dark btn-sm" type="button" data-pick="${esc(p.id)}">Take / upload photo</button>
      <span class="got" data-got="${esc(p.id)}"></span></div>
      <input type="file" accept="image/*" hidden data-file="${esc(p.id)}" data-label="${esc(p.label)}"></div>`).join("");
    const qs = fu.questions.map(q => `<label class="fu-item"><span>${esc(q.question)}</span>
      <input type="${q.unit ? "number" : "text"}" ${q.unit ? 'min="0" step="any" inputmode="decimal"' : ""} data-q="${esc(q.id)}" data-qtext="${esc(q.question)}" placeholder="${q.unit ? "in " + esc(q.unit) : "Your answer (or leave blank if unknown)"}" value="${esc(r.answers[q.id] || "")}"></label>`).join("");
    box.hidden = false;
    box.innerHTML = `<h3>🌿 Help me be more accurate</h3>
      <p class="why">${esc(fu.reason || "A little more information will improve the result.")} You can skip anything you don't have, and repeat this as often as you like.</p>
      ${photos}${qs}
      <button class="btn btn-primary full" id="btnReanalyse" type="button"><svg><use href="#i-sparkle"/></svg>Re-analyse with this</button>`;
    $$("[data-pick]", box).forEach(b => b.onclick = () => $(`[data-file="${b.dataset.pick}"]`, box).click());
    $$("[data-file]", box).forEach(inp => inp.onchange = () => {
      const f = inp.files[0]; if (!f) return;
      if (!f.type.startsWith("image/") || f.size > 15 * 1024 * 1024) { inp.value = ""; return toast("Please choose an image under 15 MB."); }
      r.pending[inp.dataset.file] = { file: f, label: inp.dataset.label };
      $(`[data-got="${inp.dataset.file}"]`, box).textContent = "✓ " + f.name.slice(0, 24);
    });
    $("#btnReanalyse").onclick = async () => {
      const added = Object.values(r.pending);
      $$("[data-q]", box).forEach(i => { if (i.value.trim()) r.answers[i.dataset.qtext] = i.value.trim() + (i.type === "number" ? " cm" : ""); });
      if (!added.length && !Object.keys(r.answers).length) return toast("Add a photo or answer at least one question.");
      r.extras = [...r.extras, ...added].slice(-6);
      try {
        const d = await runIdentify(r.file, r.extras, r.answers, "Looking again with your new details…");
        state.result = { ...r, ...d, place: r.place, pending: {} };
        await showResult(); window.scrollTo({ top: 0, behavior: "smooth" });
      } catch (e) { toast(e.message); }
    };
  }

  $("#btnRegister").onclick = async () => {
    const r = state.result; if (!r) return;
    ensureRegPicker();
    if (!regPicker.complete()) return toast("Please add the 4 reference photos: " + regPicker.missing().join(", ") + ".");
    const i = r.identification, fd = new FormData();
    fd.append("side_photo", regPicker.files.side); fd.append("full_photo", regPicker.files.full);
    fd.append("surrounding_photos", regPicker.files.sur1); fd.append("surrounding_photos", regPicker.files.sur2);
    fd.append("photo", r.file); fd.append("latitude", r.loc.lat); fd.append("longitude", r.loc.lng);
    fd.append("tree_code", r.tree_code); fd.append("common_name", i.common_name);
    fd.append("scientific_name", i.scientific_name); fd.append("confidence", i.confidence);
    if (i.estimated_height_m != null) fd.append("height_m", i.estimated_height_m);
    if (i.approx_age_years != null) { fd.append("age_years", i.approx_age_years); fd.append("age_basis", i.age_basis || ""); }
    if (r.place && r.place.area) fd.append("area", r.place.area);
    if (r.place && r.place.city) fd.append("city", r.place.city);
    busy(true, "Registering your tree…");
    try {
      const t = await api("/api/trees", { method: "POST", body: fd });
      remember(t.id); state.result = null; resetRegPicker(); clearPhoto();
      toast("Tree registered 🌳"); location.hash = "tree/" + t.id;
    } catch (e) { toast(e.message); } finally { busy(false); }
  };

  /* ---------- Help: report a cut tree ---------- */
  const HELP_SLOTS = [
    { key: "cut", label: "Cut tree / stump", hint: "Close-up of the cut tree or what is left of it." },
    { key: "sur1", label: "Surroundings: photo 1", hint: "The area around where the tree stood." },
    { key: "sur2", label: "Surroundings: photo 2", hint: "The same area from another direction." },
    { key: "full", label: "Full photo of the cut tree", hint: "The whole cut tree / site in one frame." }
  ];
  let helpPicker = null;
  function currentPosition() {
    if (state.loc) return Promise.resolve({ lat: state.loc.lat, lng: state.loc.lng });
    return new Promise((res, rej) => {
      if (!navigator.geolocation) return rej(new Error("Location is needed to confirm you are at the tree. Please turn it on."));
      navigator.geolocation.getCurrentPosition(p => res({ lat: p.coords.latitude, lng: p.coords.longitude }),
        () => rej(new Error("Location is needed to confirm you are at the tree. Please allow location access.")), { enableHighAccuracy: true, timeout: 15000 });
    });
  }
  async function openHelp() {
    const box = $("#helpBox");
    if (!state.user) {
      box.innerHTML = `<p>Please log in to report a cut tree.</p><button class="btn btn-primary" id="helpLogin" type="button">Log in</button>`;
      $("#helpLogin").onclick = () => openAuth("login");
      return;
    }
    if (helpPicker) helpPicker.reset();
    box.innerHTML = `<h3>1. Which tree?</h3>
      <div class="tree-pick" id="helpTrees"><p class="g-empty">Looking for registered trees near you…</p></div>
      <label class="field"><span>Or enter the tree code</span><input class="help-code" id="helpCode" maxlength="20" placeholder="TT-XXXXXXXX" autocomplete="off"></label>
      <h3 style="margin-top:18px">2. Upload photos taken at the tree</h3>
      <p class="g-empty">Take them where the tree stood, showing the same surroundings as when it was registered. Photos must be new, not copies of the registration photos.</p>
      <div id="helpSlots"></div>
      <div class="submit-bar" style="box-shadow:none;border:0;padding:16px 0 0"><span></span>
        <button class="btn btn-primary btn-lg" id="helpSubmit" type="button">Submit report</button></div>
      <div id="helpResult" aria-live="polite"></div>`;
    helpPicker = photoPicker($("#helpSlots"), HELP_SLOTS);
    const codeInput = $("#helpCode");
    $("#helpSubmit").onclick = submitCutReport;
    try {
      const pos = state.loc ? { lat: state.loc.lat, lng: state.loc.lng } : null;
      const list = pos ? await api(`/api/trees/nearby?lat=${pos.lat}&lng=${pos.lng}&radius_m=500`) : [];
      const el = $("#helpTrees");
      el.innerHTML = list.length ? list.slice(0, 8).map(t => `<button type="button" data-code="${esc(t.tree_code)}">
        ${t.photo_url ? `<img src="${esc(t.photo_url)}" alt="">` : ""}<span><b>${esc(t.common_name)}</b><br><small>${esc(t.tree_code)} · ${fmtDist(t.distance_m)} away</small></span></button>`).join("")
        : `<p class="g-empty">${pos ? "No registered trees within 500 m of you." : "Turn on location to see trees near you."} You can enter the tree code instead.</p>`;
      $$("[data-code]", el).forEach(b => b.onclick = () => { codeInput.value = b.dataset.code; $$("[data-code]", el).forEach(x => x.classList.toggle("on", x === b)); });
    } catch (e) { $("#helpTrees").innerHTML = `<p class="g-empty">Could not load nearby trees. Enter the tree code instead.</p>`; }
  }
  async function submitCutReport() {
    const code = ($("#helpCode").value || "").trim().toUpperCase();
    if (!/^TT-[A-Z0-9]{8}$/.test(code)) return toast("Choose a tree from the list or enter its code (like TT-1A2B3C4D).");
    if (!helpPicker.complete()) return toast("Please add all 4 photos: " + helpPicker.missing().join(", ") + ".");
    let pos;
    try { pos = await currentPosition(); } catch (e) { return toast(e.message); }
    const f = helpPicker.files, fd = new FormData();
    fd.append("tree_code", code); fd.append("latitude", pos.lat); fd.append("longitude", pos.lng);
    fd.append("cut_photo", f.cut); fd.append("full_photo", f.full);
    fd.append("surrounding_photos", f.sur1); fd.append("surrounding_photos", f.sur2);
    busy(true, "Comparing your photos with the registration photos…");
    const out = $("#helpResult");
    try {
      const r = await api("/api/tree-cut-reports", { method: "POST", body: fd });
      out.innerHTML = `<div class="help-result ${r.verified ? "ok" : "bad"}"><b>${r.verified ? "✓ Report verified" : "Could not verify this report"}</b>
        <p>${esc(r.message)}</p><ul>${r.results.map(x => `<li>${x.matched ? "✓" : "✗"} ${esc(x.label)}${x.reused ? " (same picture as a registration photo)" : ""}</li>`).join("")}</ul></div>`;
      if (r.verified) { helpPicker.reset(); $("#helpSubmit").disabled = true; }
      out.scrollIntoView({ behavior: "smooth", block: "center" });
    } catch (e) { toast(e.message); out.innerHTML = `<div class="help-result bad"><p>${esc(e.message)}</p></div>`; }
    finally { busy(false); }
  }
  $("#btnHelp").onclick = () => { location.hash = "help"; };

  /* ---------- registered tree page ---------- */
  function guardiansHtml(list) {
    if (!list || !list.length) return `<p class="g-empty">No guardians yet. Adopt this tree and you will become its main guardian.</p>`;
    return list.map(g => `<div class="g-item"><span class="g-av">${esc(g.guardian_name.charAt(0).toUpperCase())}</span>
      <div><strong>${esc(g.guardian_name)}</strong>${roleBadge(g.active ? g.role : null)} <small>· ${(g.duration_minutes ? "1 minute" : DUR[g.duration_months])} · ${g.active ? "until " + fmtDate(g.end_date) : "ended " + fmtDate(g.end_date)} · ${g.active ? "Active" : "Completed"}</small>
      ${g.message ? `<q>${esc(g.message)}</q>` : ""}</div></div>`).join("");
  }
  function historyHtml(list) {
    if (!list || !list.length) return `<p class="g-empty">No care has been recorded yet.</p>`;
    return `<div class="task-list">${list.map(h => `<div class="task is-done">
      <span class="task-ico" aria-hidden="true">${TASK_ICON[h.kind] || "🌳"}</span>
      <div class="task-body"><h4>${esc(h.title)}</h4><small>${h.kind === "water" ? "Watered" : "Completed"} ${fmtDate(h.taken_at || h.completed_at)} · by ${esc(h.guardian_name)}${verifyBadge(h.verify_status)}</small></div>
      ${h.photo_url ? `<a href="${esc(h.photo_url)}" target="_blank" rel="noopener"><img class="proof-thumb" src="${esc(h.photo_url)}" alt="Proof photo"></a>` : ""}</div>`).join("")}</div>`;
  }
  function guardianManagementHtml(t) {
    const all = (t.guardians || []).slice();
    const active = all.filter(g => g.active).sort((a,b) => new Date(a.start_date) - new Date(b.start_date));
    const completed = all.filter(g => !g.active).sort((a,b) => new Date(b.end_date) - new Date(a.end_date));
    const slots = Array.from({length:3}, (_,i) => active[i]
      ? `<li><strong>Guardian ${i+1}:</strong> ${esc(active[i].guardian_name)}</li>`
      : `<li><strong>Guardian ${i+1}:</strong> Available</li>`).join("");
    // Use the live schedule (built from who currently owns each watering task) so an accepted
    // swap shows up here too. Guardian.watering_day is only the day given at adoption.
    const live = Array.isArray(t.watering_schedule) ? t.watering_schedule : null;
    const schedule = (live ? live.map(w => ({ day: w.day, name: w.guardian_name })) : active.map((g,i) => ({
      day: g.watering_day || ["Monday","Wednesday","Friday"][i], name: g.guardian_name }))
    ).map(w => `<div class="task"><span class="task-ico">💧</span><div class="task-body"><h4>${esc(w.day)}: ${esc(w.name)}</h4><small>Water the tree</small></div></div>`).join("");
    const historyCards = completed.length ? `<h3 class="section-title">Previous guardians</h3>${guardiansHtml(completed)}` : "";
    return `<section class="guardian-management panel">
      <h2 class="section-title">${esc(t.common_name)} – ${esc(t.tree_code)}</h2>
      <p><span class="avail-badge">${active.length < 3 ? "Available for adoption" : "All guardian slots filled"}</span></p>
      <div class="slot-count">${active.length} / 3</div>
      <p class="g-empty">Co-guardian slots filled</p>
      <div class="slot-bars" role="img" aria-label="${active.length} of 3 guardian slots filled">${[0,1,2].map(i=>`<span class="${i<active.length?"filled":""}"></span>`).join("")}</div>
      <ul class="guardian-slot-list">${slots}</ul>
      <h2 class="section-title">Watering schedule (every 3rd day, in turns)</h2>
      <p class="g-empty">The tree is watered every 3rd day, and its guardians take turns in order. Check soil moisture first; skip watering if the soil is already moist or it has rained.</p>
      ${schedule ? `<div class="task-list">${schedule}</div>` : `<p class="g-empty">No active guardians are assigned to the weekly schedule.</p>`}
      ${historyCards}
    </section>`;
  }

  const treeHero = t => heroHtml({
    photo: t.photo_url, code: t.tree_code, name: t.common_name, sci: t.scientific_name, conf: t.confidence,
    height: t.height_m, age: t.age_years, ageNote: t.age_basis, lat: t.latitude, lng: t.longitude,
    place: [t.area, t.city].filter(Boolean).join(", ")
  });

  async function loadTree(id) {
    await syncToken(id);
    const t = await api("/api/trees/" + encodeURIComponent(id));
    $("#treeBox").innerHTML = `<div class="tree-hero panel">${treeHero(t)}</div>
      <div class="action-bar">
        <a class="btn btn-primary btn-lg" href="#talk/${t.id}"><svg><use href="#i-chat"/></svg>Talk to this tree</a>
        ${t.adoption_status === "removed" ? "" : `<a class="btn btn-heart btn-lg" href="#adopt/${t.id}"><svg><use href="#i-heart"/></svg>${t.adoption_status === "available" ? "Adopt this tree" : "Join as co-guardian"}</a>`}
        ${tokens.get(t.id) ? `<a class="btn btn-ghost-dark btn-lg" href="#dashboard/${t.id}"><svg><use href="#i-check"/></svg>Care dashboard</a>` : ""}
      </div>
      ${t.adoption_status === "available" ? `<p class="g-empty"><span class="avail-badge">Available for adoption</span> This tree has no guardian yet.</p>` : ""}
      ${t.adoption_status === "removed" ? `<p class="concern">This tree was reported cut on ${fmtDate(t.cut_reported_at)}. Its adoptions have been completed and it can no longer be adopted.</p>` : ""}
      ${guardianManagementHtml(t)}
      <h2 class="section-title">Care history</h2>${historyHtml(t.history)}
      <h2 class="section-title">Tree health monitoring</h2>
      <p class="g-empty">Upload a tree photo for a private, temporary health observation. The result is shown only during this visit and is not saved; upload a new photo next time. This is not a professional diagnosis.</p>
      ${tokens.get(t.id) ? `<div class="panel health-upload"><label class="field"><span>Upload a recent tree photograph</span><input id="healthPhoto" type="file" accept="image/*"></label><button class="btn btn-primary" id="healthAnalyse" type="button">Analyse tree health</button><p id="healthStatus" class="g-empty" aria-live="polite"></p></div>` : `<p class="g-empty">Adopt this tree to upload health-monitoring photos as its guardian.</p>`}
      <div id="healthHistory">${healthHtml(t.health_observations || [])}</div>`;
    const healthBtn = $("#healthAnalyse");
    if (healthBtn) healthBtn.onclick = async () => {
      const file = $("#healthPhoto").files[0];
      if (!file) return toast("Choose a tree photograph first.");
      if (!file.type.startsWith("image/") || file.size > 15 * 1024 * 1024) return toast("Choose an image under 15 MB.");
      const fd = new FormData(); fd.append("photo", file);
      healthBtn.disabled = true; $("#healthStatus").textContent = "Analysing visible features…";
      try {
        const result = await api(`/api/trees/${t.id}/health-check`, { method: "POST", headers: { "X-Guardian-Token": tokens.get(t.id) }, body: fd });
        result.photo_url = URL.createObjectURL(file);
        $("#healthHistory").innerHTML = healthHtml([result]);
        $("#healthPhoto").value = "";
        $("#healthStatus").textContent = "This private result will disappear when you leave or reload this page.";
        toast("Tree health observation completed. It is visible only in this visit.");
      } catch (e) { $("#healthStatus").textContent = e.message; }
      finally { if (healthBtn.isConnected) healthBtn.disabled = false; }
    };
  }
  function healthHtml(list) {
    if (!list.length) return `<p class="g-empty">No health observations yet. Upload the first recent photograph.</p>`;
    return list.map(h => `<article class="panel health-card"><div class="mini"><img class="proof-thumb" src="${esc(h.photo_url)}" alt="Tree health photo"><div><strong>${esc(new Date(h.observed_at).toLocaleString())}</strong><small>AI confidence: ${esc(h.confidence || "uncertain")}</small></div></div><p>${esc(h.summary)}</p>${h.visible_signs?.length ? `<strong>Visible signs</strong><ul>${h.visible_signs.map(x => `<li>${esc(x.sign)} (${esc(x.severity)})</li>`).join("")}</ul>` : ""}${h.care_suggestions?.length ? `<strong>Care suggestions</strong><ul>${h.care_suggestions.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}<small>AI photo observation only; not a disease diagnosis.</small></article>`).join("");
  }

  /* ---------- 5. Tree Talks ---------- */
  const sel = $("#talkLang");
  sel.innerHTML = Object.entries(LANGS).map(([k, v]) => `<option value="${k}">${v[0]}</option>`).join("");
  sel.value = store.get("tt_lang", "en");
  let voiceOn = store.get("tt_voice", true);
  const syncVoiceBtn = () => { $("#talkVoice").setAttribute("aria-pressed", voiceOn); $("#talkVoice").title = voiceOn ? "Voice output on" : "Voice output off"; };
  syncVoiceBtn();
  $("#talkVoice").onclick = () => { voiceOn = !voiceOn; store.set("tt_voice", voiceOn); syncVoiceBtn(); if (!voiceOn && "speechSynthesis" in window) speechSynthesis.cancel(); };

  const warned = {};
  function speak(text, lang) {
    if (!("speechSynthesis" in window)) return toast("Voice output isn't supported in this browser.");
    const bcp = LANGS[lang][1], voices = speechSynthesis.getVoices();
    const v = voices.find(x => x.lang.replace("_", "-").toLowerCase() === bcp.toLowerCase()) || voices.find(x => x.lang.toLowerCase().startsWith(lang));
    if (!v) { if (!warned[lang]) { warned[lang] = 1; toast(`No ${LANGS[lang][0]} voice is installed on this device.`); } return; }
    const u = new SpeechSynthesisUtterance(text); u.voice = v; u.lang = v.lang; u.rate = 0.95; u.pitch = 1.05;
    speechSynthesis.cancel(); speechSynthesis.speak(u);
  }
  if ("speechSynthesis" in window) speechSynthesis.onvoiceschanged = () => { };

  function addMsg(role, text, speakIt) {
    const m = document.createElement("div"); m.className = "msg " + role;
    m.append(document.createTextNode(text));
    if (role === "tree") {
      const b = document.createElement("button"); b.className = "play"; b.type = "button"; b.title = "Listen";
      b.innerHTML = '<svg><use href="#i-speaker"/></svg>'; b.onclick = () => speak(text, sel.value); m.append(b);
      if (speakIt && voiceOn) speak(text, sel.value);
    }
    $("#chatLog").append(m); $("#chatLog").scrollTop = 1e6; return m;
  }

  async function openTalk(id) {
    const t = await api("/api/trees/" + encodeURIComponent(id));
    $("#talkName").textContent = t.common_name; $("#talkSci").textContent = t.scientific_name;
    $("#talkBack").href = "#tree/" + t.id;
    const prompts = {
      en: ["Tell me your benefits", "How can I care for you?", "Which birds visit you?"],
      kn: ["ನಿನ್ನ ಪ್ರಯೋಜನಗಳ ಬಗ್ಗೆ ಹೇಳು", "ನಿನ್ನನ್ನು ಹೇಗೆ ಆರೈಕೆ ಮಾಡಲಿ?", "ಯಾವ ಪಕ್ಷಿಗಳು ನಿನ್ನ ಬಳಿ ಬರುತ್ತವೆ?"],
      hi: ["अपने लाभ बताओ", "मैं आपकी देखभाल कैसे करूँ?", "आपके पास कौन से पक्षी आते हैं?"],
      ta: ["உன் நன்மைகளைச் சொல்", "உன்னை எப்படி பராமரிப்பது?", "உன்னிடம் எந்த பறவைகள் வருகின்றன?"],
      te: ["నీ ప్రయోజనాలు చెప్పు", "నిన్ను ఎలా సంరక్షించాలి?", "నీ దగ్గరకు ఏ పక్షులు వస్తాయి?"],
      ml: ["നിന്റെ ഗുണങ്ങൾ പറയൂ", "നിന്നെ എങ്ങനെ പരിപാലിക്കാം?", "നിന്നരികിൽ ഏത് പക്ഷികളാണ് വരുന്നത്?"],
      mr: ["तुझे फायदे सांग", "तुझी काळजी कशी घ्यावी?", "तुझ्याकडे कोणते पक्षी येतात?"],
      bn: ["তোমার উপকারিতা বলো", "তোমার যত্ন কীভাবে নেব?", "তোমার কাছে কোন পাখি আসে?"]
    };
    $("#chatChips").innerHTML = (prompts[sel.value] || prompts.en).map(q => `<button type="button">${q}</button>`).join("");
    $$("#chatChips button").forEach(b => b.onclick = () => send(b.textContent));
    if (!state.talk || state.talk.id !== t.id) {
      state.talk = { id: t.id, name: t.common_name, history: [] };
      $("#chatLog").innerHTML = ""; $("#talkDemo").hidden = true;
      addMsg("tree", LANGS[sel.value][2].replace("{n}", t.common_name), false);
    }
    $("#chatText").disabled = false; $("#chatSend").disabled = false;
  }
  sel.onchange = () => {
    store.set("tt_lang", sel.value);
    if (state.talk) {
      addMsg("tree", LANGS[sel.value][2].replace("{n}", state.talk.name), true);
      const prompts = {
        en:["Tell me your benefits","How can I care for you?","Which birds visit you?"],
        kn:["ನಿನ್ನ ಪ್ರಯೋಜನಗಳ ಬಗ್ಗೆ ಹೇಳು","ನಿನ್ನನ್ನು ಹೇಗೆ ಆರೈಕೆ ಮಾಡಲಿ?","ಯಾವ ಪಕ್ಷಿಗಳು ನಿನ್ನ ಬಳಿ ಬರುತ್ತವೆ?"],
        hi:["अपने लाभ बताओ","मैं आपकी देखभाल कैसे करूँ?","आपके पास कौन से पक्षी आते हैं?"],
        ta:["உன் நன்மைகளைச் சொல்","உன்னை எப்படி பராமரிப்பது?","உன்னிடம் எந்த பறவைகள் வருகின்றன?"],
        te:["నీ ప్రయోజనాలు చెప్పు","నిన్ను ఎలా సంరక్షించాలి?","నీ దగ్గరకు ఏ పక్షులు వస్తాయి?"],
        ml:["നിന്റെ ഗുണങ്ങൾ പറയൂ","നിന്നെ എങ്ങനെ പരിപാലിക്കാം?","നിന്നരികിൽ ഏത് പക്ഷികളാണ് വരുന്നത്?"],
        mr:["तुझे फायदे सांग","तुझी काळजी कशी घ्यावी?","तुझ्याकडे कोणते पक्षी येतात?"],
        bn:["তোমার উপকারিতা বলো","তোমার যত্ন কীভাবে নেব?","তোমার কাছে কোন পাখি আসে?"]
      };
      $("#chatChips").innerHTML=(prompts[sel.value]||prompts.en).map(q=>`<button type="button">${q}</button>`).join("");
      $$("#chatChips button").forEach(b=>b.onclick=()=>send(b.textContent));
    }
  };

  let sending = false;
  async function send(text) {
    text = (text || "").trim();
    if (!text || sending || !state.talk) return;
    sending = true; $("#chatSend").disabled = true; $("#chatText").value = ""; addMsg("user", text);
    const wait = document.createElement("div"); wait.className = "msg tree"; wait.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>';
    $("#chatLog").append(wait); $("#chatLog").scrollTop = 1e6;
    try {
      const d = await api(`/api/trees/${state.talk.id}/talk`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, language: sel.value, history: state.talk.history.slice(-10) })
      });
      state.talk.history.push({ role: "user", content: text }, { role: "assistant", content: d.reply });
      $("#talkDemo").hidden = !d.demo; wait.remove(); addMsg("tree", d.reply, true);
    } catch (e) { wait.remove(); addMsg("tree", "I couldn't connect to my conversation service just now. Please check the AI setup and try again.", false); toast(e.message); } finally { sending = false; $("#chatSend").disabled = false; }
  }
  $("#chatSend").onclick = () => send($("#chatText").value);
  $("#chatText").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); send($("#chatText").value); } });
  // Browser speech recognition: dictation follows the currently selected language.
  const micButton = $("#chatMic");
  if (micButton) {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) { micButton.disabled = true; micButton.title = "Voice input is not supported in this browser"; }
    else {
      const recognition = new SpeechRecognition();
      recognition.interimResults = true; recognition.continuous = false;
      micButton.onclick = () => {
        try { recognition.lang = LANGS[sel.value][1]; recognition.start(); micButton.classList.add("recording"); micButton.textContent = "Listening…"; }
        catch { toast("Microphone is already listening. Please wait."); }
      };
      recognition.onresult = ev => {
        const words = Array.from(ev.results).map(x => x[0].transcript).join("");
        $("#chatText").value = words;
      };
      recognition.onerror = ev => toast(ev.error === "not-allowed" ? "Please allow microphone access in your browser." : "Voice input could not start. Try again.");
      recognition.onend = () => { micButton.classList.remove("recording"); micButton.textContent = "🎙 Speak"; };
    }
  }

  /* ---------- 6. adoption ---------- */
  let adoptTree = null;
  async function openAdopt(id) {
    const t = await api("/api/trees/" + encodeURIComponent(id)); adoptTree = t;
    const first = t.adoption_status === "available";
    $("#adoptTitle").textContent = first ? "Adopt this tree" : "Join as a co-guardian";
    $("#adoptIntro").textContent = first
      ? "Nobody is guarding this tree yet. If you adopt it, you become its main guardian, and others can later join you as co-guardians."
      : `${t.main_guardian || "A guardian"} is the main guardian of this tree. You can join as a co-guardian and help look after it.`;
    $("#btnAdoptText").textContent = first ? "Become the Main Guardian" : "Join as Co-guardian";
    $("#adoptSummary").innerHTML = `${t.photo_url ? `<img src="${esc(t.photo_url)}" alt="">` : ""}<div><strong>${esc(t.common_name)}</strong><em>${esc(t.scientific_name)}</em><small>${esc(t.tree_code)} · ${t.guardian_count} active guardian${t.guardian_count === 1 ? "" : "s"}</small></div>`;
    $("#adoptForm").hidden = false; $("#adoptDone").hidden = true;
    $("#adName").value = (state.user && state.user.name) || store.get("tt_name", ""); $("#adMsg").value = ""; $("#adShow").checked = true; $("#adCount").textContent = "0 / 500";
    $("#guardianList").innerHTML = guardiansHtml(t.guardians);
  }
  $("#adMsg").oninput = e => $("#adCount").textContent = e.target.value.length + " / 500";
  $("#btnAdopt").onclick = async () => {
    const name = $("#adName").value.trim();
    if (!name) { $("#adName").focus(); return toast("Please enter your name."); }
    const selectedDuration = $('input[name="dur"]:checked').value;
    const isMinuteTest = selectedDuration === "minute";
    const months = isMinuteTest ? 0 : Number(selectedDuration);
    busy(true, "Registering your guardianship…");
    try {
      const d = await api(`/api/trees/${adoptTree.id}/adopt`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ guardian_name: name, ...(isMinuteTest ? { duration_minutes: 1 } : { duration_months: months }), message: $("#adMsg").value.trim() || null, show_name: $("#adShow").checked })
      });
      store.set("tt_name", name); remember(adoptTree.id); tokens.set(adoptTree.id, d.owner_token);
      $("#adoptForm").hidden = true;
      const done = $("#adoptDone"); done.hidden = false;
      done.innerHTML = `<span class="dz-ico" style="margin:0 auto;background:#fff"><svg><use href="#i-heart"/></svg></span>
        <h3>Thank you, ${esc(name)}!</h3>
        <p>You are now ${d.role === "main" ? "the <b>main guardian</b>" : "a <b>co-guardian</b>"} of ${esc(adoptTree.common_name)} for ${isMinuteTest ? "1 minute (testing)" : DUR[months]}, until ${fmtDate(d.guardian.end_date)}.</p>
        <div class="action-bar"><a class="btn btn-primary" href="#dashboard/${adoptTree.id}">Open care dashboard</a><a class="btn btn-ghost-dark" href="#talk/${adoptTree.id}">Say hello to your tree</a><a class="btn btn-ghost-dark" href="#tree/${adoptTree.id}">View tree</a></div>`;
      $("#guardianList").innerHTML = guardiansHtml(d.tree.guardians);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) { toast(e.message); } finally { busy(false); }
  };

  /* ---------- 8. tree dashboard (guardian tasks) ---------- */
  function verifyBadge(st) {
    return st === "verified" ? ' · <span class="flag" style="background:#e6f4ea;color:#1e6b34">✓ Verified same tree</span>'
      : st === "needs_review" ? ' · <span class="flag">Not fully verified</span>' : "";
  }
  const TASK_ICON = { water: "💧", photo: "📷", branches: "🌿", disease: "🔍" };
  let dash = null;
  let swapSig = null, swapPollBusy = false;
  let swapFlash = null; // answer message kept on screen after accepting / declining a swap
  const fmtDue = iso => { const d = Math.ceil((new Date(iso + "Z") - Date.now()) / 864e5); return d <= 0 ? "Due now" : d === 1 ? "Due tomorrow" : `Due in ${d} days (${fmtDate(iso)})`; };

  function taskHtml(k, kind) {
    const unableBadge = k.unable_to_complete_at ? `<span class="flag" style="background:#fff3cd;color:#765600">Unable to Complete Today</span>` : "";
    const btn = kind === "due" || kind === "up" ? `<div class="task-actions">${kind === "due" ? `<button class="btn btn-primary btn-sm" data-done="${k.id}" type="button">Complete</button>` : ""}${!k.unable_to_complete_at ? `<button class="btn btn-ghost-dark btn-sm" data-unable-today="${k.id}" type="button">I can't complete today</button>` : ""}<button class="btn btn-ghost-dark btn-sm" data-open-swap="${k.id}" type="button">Swap Request</button></div>` : "";
    const meta = kind === "done"
      ? `${k.kind === "water" ? "Watered" : "Done"} ${fmtDate(k.taken_at || k.completed_at)}${verifyBadge(k.verify_status)}${k.photo_url ? ` · <a href="${esc(k.photo_url)}" target="_blank" rel="noopener">View proof</a>` : ""}${k.flagged ? '<span class="flag">Concern noted</span>' : ""}${k.note ? ` · “${esc(k.note)}”` : ""}`
      : kind === "up" ? `Next: ${fmtDue(k.due_date)}` : "";
    return `<div class="task ${kind === "done" ? "is-done" : kind === "up" ? "is-up" : ""}">
      <span class="task-ico" aria-hidden="true">${kind === "done" ? "✓" : TASK_ICON[k.kind] || "🌳"}</span>
      ${kind === "done" && k.photo_url ? `<a href="${esc(k.photo_url)}" target="_blank" rel="noopener"><img class="proof-thumb" src="${esc(k.photo_url)}" alt="Proof photo"></a>` : ""}
      <div class="task-body"><h4>${esc(k.title)}</h4>${kind === "done" ? "" : `<p>${esc(k.description)}</p>`}${unableBadge ? `<p>${unableBadge}</p>` : ""}${meta ? `<small>${meta}</small>` : ""}</div>${btn}</div>`;
  }

  // The browser keeps one saved token per tree, shared by every account used in it.
  // When signed in, always use the signed-in account's own guardianship for that tree.
  async function syncToken(id) {
    if (!state.user) return;
    try { const r = await api(`/api/trees/${encodeURIComponent(id)}/my-guardian-token`); if (r && r.owner_token) tokens.set(id, r.owner_token); }
    catch (e) { tokens.del(id); /* never reuse a previous account's guardian token */ }
  }

  async function loadDashboard(id) {
    const box = $("#dashBox"); dash = null;
    await syncToken(id);
    const tok = tokens.get(id);
    if (!tok) { box.innerHTML = `<div class="panel empty"><h3>This dashboard is private</h3><p>Open it on the device where you adopted this tree.</p><a class="btn btn-primary" href="#tree/${esc(id)}">View tree</a></div>`; return; }
    let d;
    try { d = await api(`/api/trees/${encodeURIComponent(id)}/dashboard`, { headers: { "X-Guardian-Token": tok } }); }
    catch (e) {
      box.innerHTML = `<div class="panel empty"><h3>Can't open the dashboard</h3><p>${esc(e.message)}</p><a class="btn btn-primary" href="#tree/${esc(id)}">View tree</a></div>`;
      return;
    }
    dash = d; swapSig = null;
    let incomingSwaps = [], sentSwaps = [];
    try { incomingSwaps = await api(`/api/trees/${encodeURIComponent(id)}/task-swap-requests/inbox`, { headers: { "X-Guardian-Token": tok } }); } catch (e) { console.warn("Could not load swap inbox for this guardian", e); }
    try { sentSwaps = await api(`/api/trees/${encodeURIComponent(id)}/task-swap-requests/sent`, { headers: { "X-Guardian-Token": tok } }); } catch (e) { console.warn("Could not load sent swap requests", e); }
    d.sent_swaps = sentSwaps;
    let swapNotices = [];
    try { swapNotices = await api(`/api/trees/${encodeURIComponent(id)}/task-swap-requests/notices`, { headers: { "X-Guardian-Token": tok } }); } catch (e) { console.warn("Could not load swap answers", e); }
    const flashHtml = swapFlash ? `<section class="panel swap-notice ${swapFlash.status === "accepted" ? "accepted" : "rejected"}" role="status"><p>${swapFlash.status === "accepted" ? "✓ " : ""}${esc(swapFlash.message)}</p><button class="btn btn-ghost-dark btn-sm" data-flash-dismiss type="button">OK</button></section>` : "";
    swapFlash = null;
    const noticesHtml = swapNotices.map(n => `<section class="panel swap-notice ${n.status}" role="status">
        <p>${n.status === "accepted" ? "✓ " : "✗ "}${esc(n.message)}</p>
        ${n.status === "rejected" && n.task_still_yours ? `<div class="swap-suggest"><b>Suggested nearby adopters${n.location ? ` in ${esc(n.location)}` : ""}</b>
          ${(n.same_tree_suggestions || []).length ? `<b>Other guardians of this tree</b><ul>${n.same_tree_suggestions.map(p => `<li>${esc(p.name)} · ${esc(p.role || "Guardian")}</li>`).join("")}</ul>` : ""}
          ${(n.nearby_suggestions || []).length ? `<b>Nearby guardians of other trees</b><ul>${n.nearby_suggestions.map(p => `<li>${esc(p.name)} · ${esc(p.location || "Nearby")} · ${esc(p.tree_name || "another tree")}</li>`).join("")}</ul>` : `<p class="g-empty">No nearby public-profile adopters were found yet.</p>`}
          <button class="btn btn-primary btn-sm" data-open-swap="${n.task_id}" data-focus="nearby" type="button">Choose a nearby adopter</button></div>` : ""}
        <button class="btn btn-ghost-dark btn-sm" data-notice-dismiss="${n.id}" type="button">Dismiss</button></section>`).join("");
    let sentHelpRequests = [];
    try { sentHelpRequests = await api("/api/task-help-requests/sent"); } catch (e) { console.warn("Could not load sent help requests", e); }
    const helpSentHtml = sentHelpRequests.filter(r => Number(r.tree_id) === Number(id)).length
      ? `<section class="panel"><h3>Your nearby care-help requests</h3>${sentHelpRequests.filter(r => Number(r.tree_id) === Number(id)).slice(0,8).map(r => `<div class="task"><p>${esc(r.task_title)} → ${esc(r.recipient_name)} · <b>${esc(r.status)}</b></p>${r.status === "pending" ? `<button class="btn btn-ghost-dark btn-sm" data-help-cancel="${r.id}" type="button">Cancel request</button>` : ""}</div>`).join("")}</section>` : "";
    const swapInboxHtml = incomingSwaps.length ? `<section class="panel" id="swapInbox"><h3>Incoming task swap requests</h3>${incomingSwaps.map(r => `<article class="task swap-request-card"><div class="task-body"><h4>${esc(r.requester?.name || r.requester_name)} wants to exchange tasks</h4><div class="swap-detail-grid"><section><b>Requesting guardian</b><p>${esc(r.requester?.name || r.requester_name)} · ${esc(r.requester?.role || "Guardian")}</p><small>Guardian since: ${r.requester?.start_date ? fmtDate(r.requester.start_date) : "Not available"}</small></section><section><b>Your guardian profile</b><p>${esc(r.recipient?.name || "You")} · ${esc(r.recipient?.role || ROLE[d.guardian.role] || "Guardian")}</p><small>Guardian since: ${r.recipient?.start_date ? fmtDate(r.recipient.start_date) : "Not available"}</small></section></div><div class="swap-detail-grid"><section><b>Tree details</b>${r.tree?.photo_url ? `<img class="swap-tree-photo" src="${esc(r.tree.photo_url)}" alt="${esc(r.tree.name)}">` : ""}<p>${esc(r.tree?.name || r.tree_name || "Tree")} · ${esc(r.tree?.species || "Species unavailable")}</p><small>${esc(r.tree?.code || r.tree_code || "")} · ${esc(r.tree?.location || "Location unavailable")}</small></section><section><b>Tasks to exchange</b><p><strong>Offered:</strong> ${esc(r.offered_task)}<br>${esc(r.offered_description || "No extra instructions")}</p><small>Due: ${r.offered_due ? fmtDate(r.offered_due) : "Not specified"}</small><p><strong>Your task:</strong> ${esc(r.your_task)}<br>${esc(r.your_description || "No extra instructions")}</p><small>Due: ${r.your_due ? fmtDate(r.your_due) : "Not specified"}</small></section></div><p class="g-empty">Accepting exchanges these two pending tasks. Rejecting leaves both assignments unchanged.</p></div><div class="task-actions"><button class="btn btn-primary btn-sm" data-swap-accept="${r.id}" data-tree-id="${r.tree_id}" type="button">Accept</button><button class="btn btn-ghost-dark btn-sm" data-swap-reject="${r.id}" data-tree-id="${r.tree_id}" type="button">Reject</button></div></article>`).join("")}</section>` : "";
    const t = d.tree, flagged = d.recent.some(k => k.flagged);
    box.innerHTML = `<div class="panel dash-head">${t.photo_url ? `<img src="${esc(t.photo_url)}" alt="">` : ""}
        <div><strong>${esc(t.common_name)}</strong><em>${esc(t.scientific_name)}</em><small>${esc(t.tree_code)} · ${esc(ROLE[d.guardian.role] || "Guardian")} until ${fmtDate(d.guardian.end_date)}</small></div></div>
      ${d.guardian.adoption_status !== "completed" ? `
      <p class="plan-note">${esc(d.plan_label)}</p>
      ${flashHtml}${noticesHtml}
      ${swapInboxHtml}
      ${(d.tree_unable_today || []).length ? `<section class="panel"><h3>Unable to Complete Today</h3>${d.tree_unable_today.map(k => `<div class="task"><span class="task-ico">⚠️</span><div class="task-body"><h4>${esc(k.title)}</h4><p>${esc(k.guardian_name)} cannot complete this task today.</p><small>Due: ${fmtDate(k.due_date)} · Reported: ${fmtDate(k.unable_to_complete_at)}</small></div></div>`).join("")}</section>` : ""}
      ${sentSwaps.length ? `<section class="panel"><h3>Your swap requests</h3>${sentSwaps.slice(0,8).map(r => `<div class="task"><p>${esc(r.task_title)} → ${esc(r.target_name)} · <b>${esc(r.status)}</b></p>${r.status === "pending" ? `<button class="btn btn-ghost-dark btn-sm" data-swap-cancel="${r.id}" type="button">Cancel request</button>` : ""}</div>`).join("")}</section>` : ""}
      ${helpSentHtml}\n      <section class="guardian-rewards" aria-label="Guardian rewards">
        <div class="reward-summary">
          <div><small>Verified care points</small><strong>${d.points}</strong></div>
          <div><small>Guardian level</small><strong>Level ${d.level}</strong></div>
          <div><small>Verified tasks</small><strong>${d.verified_count}</strong></div>
        </div>
        <div class="level-progress"><div><span>Progress to Level ${d.level + 1}</span><b>${d.level_progress}/50 points</b></div><div class="level-track"><i style="width:${Math.max(0,Math.min(100,d.level_progress*2))}%"></i></div><small>${d.points_to_next_level} more points to the next level</small></div>
        <h3>Achievement badges</h3>
        <div class="badge-grid">${d.badges.map(b => `<div class="guardian-badge ${b.earned ? "earned" : "locked"}"><span>${b.icon}</span><div><b>${esc(b.name)}</b><small>${esc(b.description)}</small><em>${b.earned ? "Earned" : "Not yet earned"}</em></div></div>`).join("")}</div>
      </section>
      ${d.inactivity ? `<p class="concern inactivity-warning">⚠️ <b>Inactivity warning:</b> you have ${d.inactivity.overdue_count} task${d.inactivity.overdue_count === 1 ? "" : "s"} overdue by more than a week. Complete ${d.inactivity.overdue_count === 1 ? "it" : "them"} by ${fmtDate(d.inactivity.release_at)} or your guardianship of this tree will be released so another adopter can take over.</p>` : ""}
      ${d.guardian.adoption_status === "released" ? `<p class="concern inactivity-warning">This guardianship was released because care tasks stayed overdue. The tree is open for other adopters. Your completed tasks and points are kept.</p>` : ""}
      ${flagged ? `<p class="concern">You recently noted a concern. This app can't diagnose trees. For a worrying sign, ask a local arborist or your forest or horticulture department.</p>` : ""}
      ${d.guardian.adoption_status !== "completed" ? `
      <h2 class="section-title">To do${d.due.length ? ` (${d.due.length})` : ""}</h2>
      <div class="task-list">${d.due.length ? d.due.map(k => taskHtml(k, "due")).join("") : `<p class="g-empty">All caught up. Nothing is due right now.</p>`}</div>
      ${d.upcoming.length ? `<h2 class="section-title">Coming up</h2><div class="task-list">${d.upcoming.map(k => taskHtml(k, "up")).join("")}</div>` : ""}
      <h2 class="section-title">Watering schedule (every 3rd day, in turns)</h2>
      <div class="panel"><p class="g-empty">Your next watering turn: <b>${esc((d.watering_schedule || []).find(w => Number(w.guardian_id) === Number(d.guardian.id))?.day || "Not assigned")}</b></p>${(d.watering_schedule || []).map(w => {
        const mine = Number(w.guardian_id) === Number(d.guardian.id);
        const waterTask = [...d.due, ...d.upcoming].find(k => k.kind === "water");
        const controls = mine && waterTask
          ? `<div class="task-actions"><button class="btn btn-ghost-dark btn-sm" data-open-swap="${waterTask.id}" type="button">Choose Guardian to Swap</button></div>` : "";
        return `<div class="task"><span class="task-ico">💧</span><div class="task-body"><h4>${esc(w.day)}: ${esc(w.guardian_name)}</h4><small>Water the tree</small></div>${controls}</div>`;
      }).join("")}</div>
      ${d.recent.length ? `<h2 class="section-title">Recently completed</h2><div class="task-list">${d.recent.map(k => taskHtml(k, "done")).join("")}</div>` : ""}
      ` : ""}

      <h2 class="section-title">Contribution history</h2>
      <div class="contribution-list">${d.contribution_history.length ? d.contribution_history.map(c => `<div class="contribution-row"><div><b>${esc(c.title)}</b><small>${fmtDate(c.completed_at)} · ${c.verify_status === "verified" ? "Verified" : "Needs review"}</small></div><strong class="${c.points ? "points-earned" : "points-pending"}">${c.points ? `+${c.points} points` : "0 points"}</strong></div>`).join("") : `<p class="g-empty">Your verified care contributions will appear here.</p>`}</div>
      <p class="g-empty reward-rule">Points are awarded only after a care task's photo proof is verified. Tasks needing review do not earn points until verified.</p>

      ` : ""}
      ${d.guardian.adoption_status === "completed" ? `<section class="completion-panel"><div class="completion-heading"><span class="completion-check" aria-hidden="true">✓</span><div><h3>Adoption successfully completed</h3><p>Your tree guardianship ended on ${fmtDate(d.guardian.end_date)}${d.tree.cut_reported_at ? ", when this tree was reported cut" : ""}. Thank you for supporting a greener future.</p></div></div><div class="completion-actions"><button class="btn btn-ghost-dark" id="btnThankYou" type="button">Thank-You Letter</button><button class="btn btn-ghost-dark" id="btnCertificate" type="button">Download Certificate</button><button class="btn btn-ghost-dark" id="btnTreeHistory" type="button">AI Tree History</button></div><div id="completionDocs" aria-live="polite"></div><div class="completion-video"><div class="video-section-heading"><span class="video-icon" aria-hidden="true">▶</span><div><h4>Tree Thank-You Video</h4><p>Create a short personalised video message from your adopted tree.</p></div></div><div class="video-options"><label for="treeVideoPersonality">Voice &amp; personality<select id="treeVideoPersonality"><option value="friendly">Friendly</option><option value="cheerful">Cheerful</option><option value="wise">Wise</option><option value="playful">Playful</option></select><small>Choose the tone of your tree’s message.</small></label><label for="treeVideoLanguage">Narration language<select id="treeVideoLanguage"><option value="en">English</option><option value="kn">Kannada</option><option value="hi">Hindi</option><option value="ta">Tamil</option><option value="te">Telugu</option><option value="ml">Malayalam</option><option value="mr">मराठी</option><option value="bn">বাংলা</option></select><small>Select the language for the spoken message.</small></label></div><button class="btn btn-primary video-generate-btn" id="btnTreeVideo" type="button"><span aria-hidden="true">✦</span> Generate thank-you video</button><p class="video-footnote">Video creation may take a few minutes. Keep this page open while it is processing.</p><div id="treeVideoResult" aria-live="polite"></div></div></section>` : ""}
      <div class="action-bar"><a class="btn btn-primary" href="#talk/${t.id}">Talk to this tree</a><a class="btn btn-ghost-dark" href="#tree/${t.id}">View tree page</a></div>
      <div class="guardian-choice-overlay" id="guardianChoiceOverlay" hidden>
        <section class="guardian-choice-modal" role="dialog" aria-modal="true" aria-labelledby="guardianChoiceTitle">
          <button class="guardian-choice-close" type="button" data-close-guardian-choices aria-label="Close">×</button>
          <h2 id="guardianChoiceTitle">Choose a guardian</h2>
          <p>Choose another active guardian to exchange this pending task. The exchange happens only after they accept.</p>
          <div id="guardianChoiceContent"><p>Loading…</p></div>
        </section>
      </div>`;
  }


  // Keep an open dashboard in step with the other guardian's answer: when a swap request arrives,
  // is accepted/declined, or the watering schedule changes, reload without needing a manual refresh.
  async function pollSwapState() {
    const box = $("#view-dashboard");
    if (swapPollBusy || !dash || !box || box.hidden || document.hidden) return;
    const overlay = $("#guardianChoiceOverlay");
    if (overlay && !overlay.hidden) return; // never redraw under an open chooser
    swapPollBusy = true;
    try {
      const tok = tokens.get(dash.tree.id); if (!tok) return;
      const h = { headers: { "X-Guardian-Token": tok } }, base = `/api/trees/${dash.tree.id}`;
      const [d, inbox, notes] = await Promise.all([api(`${base}/dashboard`, h), api(`${base}/task-swap-requests/inbox`, h), api(`${base}/task-swap-requests/notices`, h)]);
      const sig = JSON.stringify([d.watering_schedule.map(w => [w.guardian_id, w.day, w.task_id]),
        [...d.due, ...d.upcoming].map(k => [k.id, k.kind]), inbox.map(r => r.id), notes.map(n => n.id)]);
      if (swapSig !== null && sig !== swapSig) { swapSig = sig; await loadDashboard(dash.tree.id); }
      else swapSig = sig;
    } catch (e) { /* offline or signed out: try again next tick */ }
    finally { swapPollBusy = false; }
  }
  setInterval(pollSwapState, 12000);

  document.addEventListener("click", async e => {
    if (!dash || !["btnThankYou", "btnTreeHistory", "btnCertificate"].includes(e.target.id)) return;
    if (e.target.id === "btnCertificate") {
      const guardianName = esc(dash.guardian.guardian_name || "Tree Guardian");
      const treeName = esc(dash.tree.common_name || "Adopted Tree");
      const startDate = esc(fmtDate(dash.guardian.start_date));
      const endDate = esc(fmtDate(dash.guardian.end_date));
      const printWindow = window.open("", "_blank");
      if (!printWindow) { toast("Allow pop-ups for TreeTalk AI, then try again."); return; }
      printWindow.document.open();
      printWindow.document.write(`<!doctype html><html lang="en"><head><meta charset="utf-8"><title>TreeTalk AI Certificate</title>
<style>
@page{size:A4 landscape;margin:0}*{box-sizing:border-box}body{margin:0;padding:10mm;background:#fffbea;color:#155b36;font-family:Georgia,serif}
.cert{position:relative;width:277mm;height:190mm;margin:auto;overflow:hidden;border:5px solid #55a66a;background:#fffbea;padding:18mm 20mm}
.cert:before{content:"";position:absolute;left:0;top:0;bottom:0;width:5mm;background:#55a66a}
.leaves{position:absolute;right:-8mm;top:-8mm;width:95mm;height:205mm}.content{position:relative;z-index:1;width:72%}
h1{font-size:42pt;letter-spacing:3px;line-height:1;margin:0;color:#07552d}.sub{font:14pt Arial;letter-spacing:4px;margin-top:4mm}
.present{font:bold 12pt Arial;letter-spacing:3px;margin-top:18mm}.name{font:italic 34pt "Brush Script MT","Segoe Script",cursive;margin:4mm 0;color:#0b6037;overflow-wrap:anywhere}
.rule{border-top:1px solid #286b42;margin:4mm 0}.copy{font:12pt/1.6 Arial;letter-spacing:1.4px;color:#354c3b}
.meta{font:bold 12pt Arial;letter-spacing:1px;margin-top:8mm}.dates{font:13pt Arial;font-weight:bold;margin-top:3mm}
.foot{position:absolute;bottom:10mm;left:20mm;font:10pt Arial;letter-spacing:2px;color:#39734c}
@media print{body{padding:0}.cert{margin:0}}
</style></head><body><main class="cert">
<svg class="leaves" viewBox="0 0 400 850" aria-hidden="true">
<path d="M260 0C190 120 210 230 350 310C380 180 360 80 260 0Z" fill="#9acb59"/><path d="M250 35C275 125 310 210 350 310" stroke="#fffbea" stroke-width="8" fill="none"/>
<path d="M205 220C70 300 80 420 270 470C300 365 275 285 205 220Z" fill="#a8d36a"/><path d="M190 245C215 320 240 390 270 470" stroke="#fffbea" stroke-width="8" fill="none"/>
<path d="M300 430C120 450 35 570 180 690C285 625 330 535 300 430Z" fill="#8ec65b"/><path d="M285 455C250 540 220 620 180 690" stroke="#fffbea" stroke-width="8" fill="none"/>
<path d="M150 660C40 700 30 790 145 850L350 850C325 750 255 680 150 660Z" fill="#a8d36a"/>
</svg><section class="content"><h1>CERTIFICATE</h1><div class="sub">OF ENVIRONMENTAL EXCELLENCE</div>
<div class="present">PROUDLY PRESENTED TO</div><div class="name">${guardianName}</div><div class="rule"></div>
<div class="copy">In recognition of your dedication and valuable contribution to environmental conservation through the adoption and care of a tree.</div>
<div class="meta">TREE ADOPTED · ${treeName}</div><div class="meta">ADOPTION PERIOD</div><div class="dates">${startDate} – ${endDate}</div></section>
<div class="foot">TREETALK AI · GROWING GREENER COMMUNITIES</div></main>
<script>window.addEventListener('load',()=>setTimeout(()=>{window.focus();window.print()},300));<\/script></body></html>`);
      printWindow.document.close();
      return;
    }
    const target = $("#completionDocs");
    target.innerHTML = "<p>Loading your completion document…</p>";
    try {
      const result = await api(`/api/trees/${dash.tree.id}/completion`, {headers:{"X-Guardian-Token": tokens.get(dash.tree.id)}});
      const isLetter = e.target.id === "btnThankYou";
      const heading = isLetter ? "Thank-You Letter" : "AI Tree History";
      let content = isLetter ? result.thank_you_letter : result.ai_tree_history;
      if (isLetter && content) {
        const actualName = dash.guardian.guardian_name || "Tree Guardian";
        content = cleanCompletionText(content, actualName);
      }
      if (!content) {
        target.innerHTML = `<div class="panel"><h4>${heading}</h4><p class="g-empty">Document status: ${esc(result.completion_ai_status)}. The system retries automatically about once per minute. Please check again shortly.</p></div>`;
      } else {
        if (isLetter) content = cleanCompletionText(content, dash.guardian.guardian_name || "Tree Guardian");
        const safeContent = esc(content).split(/\n\s*\n/).map(part => `<p>${part.replace(/\n/g,"<br>")}</p>`).join("");
        if (isLetter) {
          const guardianName = esc(dash.guardian.guardian_name || "Tree Guardian");
          const treeName = esc(dash.tree.common_name || "Adopted Tree");
          const startDate = fmtDate(dash.guardian.start_date);
          const endDate = fmtDate(dash.guardian.end_date);
          target.innerHTML = `<article class="completion-letter" id="printableThankYouLetter"><header class="letter-top"><div class="letter-mark" aria-hidden="true">🌳</div><div class="letter-brand">TreeTalk AI · Tree Adoption</div><h2>A Heartfelt Thank You</h2><div class="letter-subtitle">A special message from your adopted tree</div></header><section class="letter-meta"><div><small>Guardian</small><strong>${guardianName}</strong></div><div><small>Tree</small><strong>${treeName}</strong></div><div><small>Adoption journey</small><strong>${startDate} – ${endDate}</strong></div></section><div class="letter-body">${safeContent}</div><div class="letter-seal">🌱<br>GROW<br>WITH CARE</div></article><div class="letter-actions"><button class="btn btn-primary" type="button" id="printThankYouLetter">Print / Save as PDF</button><button class="btn btn-ghost-dark" type="button" data-download-completion="letter">Download Letter (.txt)</button></div>`;
          target.querySelector("#printThankYouLetter").addEventListener("click", () => window.print());
        } else {
          target.innerHTML = `<div class="panel"><h4>${heading}</h4><div class="history-document">${safeContent}</div><button class="btn btn-ghost-dark btn-sm" type="button" data-download-completion="history">Download Tree History</button></div>`;
        }
        const downloadButton = target.querySelector("[data-download-completion]");
        downloadButton.addEventListener("click", () => {
          const blob = new Blob([content], {type:"text/plain;charset=utf-8"});
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = `${isLetter ? "TreeTalk_Thank_You_Letter" : "TreeTalk_AI_Tree_History"}_${dash.tree.id}.txt`;
          document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
        });
      }
    } catch(err) { target.innerHTML = `<p class="g-empty">${esc(err.message)}</p>`; }
  });

  document.addEventListener("click", async e => {
    if (e.target.id !== "btnTreeVideo" || !dash) return;
    const resultBox = $("#treeVideoResult");
    const button = e.target; button.disabled = true; button.textContent = "Creating your tree video…";
    resultBox.innerHTML = `<div class="video-wait" role="status" aria-live="polite"><div class="video-wait-orbit">🌳<span>✦</span></div><h4 id="videoWaitTitle">Your tree is preparing a message…</h4><p id="videoWaitCopy">Gathering its story, guardian memories and nature benefits.</p><div class="video-wait-track"><i></i></div><small>This can take a few minutes. Keep this page open.</small></div>`;
    const stages = [
      ["Gathering tree memories…","Finding the tree profile photo and verified care records."],
      ["Writing the tree's introduction…","Preparing its benefits, guardians and adoption story."],
      ["Creating the voice…","Speaking in your selected language."],
      ["Finishing your video…","Matching the visuals to the narration."]
    ];
    let stage = 0;
    const stageTimer = setInterval(() => {
      stage = Math.min(stage + 1, stages.length - 1);
      const title = $("#videoWaitTitle"), copy = $("#videoWaitCopy");
      if (title) title.textContent = stages[stage][0];
      if (copy) copy.textContent = stages[stage][1];
    }, 9000);
    try {
      const result = await api(`/api/trees/${dash.tree.id}/thank-you-video`, {
        method:"POST", headers:{"Content-Type":"application/json", "X-Guardian-Token":tokens.get(dash.tree.id)},
        body:JSON.stringify({language:$("#treeVideoLanguage").value, personality:$("#treeVideoPersonality").value})
      });
      resultBox.innerHTML = `<p>${esc(result.message)}</p><video controls playsinline style="width:100%;max-width:560px;border-radius:14px" src="${esc(result.video_url)}"></video><p><a class="btn btn-primary" href="${esc(result.download_url)}" download>Download MP4</a></p>`;
    } catch(err) { resultBox.innerHTML = `<p class="concern">${esc(err.message)}</p><button class="btn btn-ghost-dark" type="button" id="btnTreeVideoRetry">Retry video generation</button>`; }
    finally { clearInterval(stageTimer); button.disabled = false; button.innerHTML = '<span aria-hidden="true">✦</span> Generate thank-you video'; }
  });
  document.addEventListener("click", e => { if (e.target.id === "btnTreeVideoRetry") $("#btnTreeVideo")?.click(); });

  function showAchievement(taskTitle, kind) {
    const points = { water: 10, photo: 5, branches: 15, disease: 10 }[kind] ?? 5;   // same values as the server
    $("#achievementTask").textContent = taskTitle || "Your care task";
    $("#achievementPoints").textContent = `+${points} points earned`;
    $("#achievementTitle").textContent = "You made a difference!";
    $("#achievementMessage").textContent = "Your verified care helps this tree grow stronger. Keep nurturing nature!";
    $("#achievementMedal").textContent = kind === "water" ? "💧" : "🌿";
    $("#achievementOverlay").hidden = false;
    document.body.style.overflow = "hidden";
  }
  function closeAchievement() { $("#achievementOverlay").hidden = true; document.body.style.overflow = ""; }
  $("#achievementClose").onclick = closeAchievement;
  $("#achievementContinue").onclick = closeAchievement;
  $("#achievementOverlay").addEventListener("click", e => { if (e.target.id === "achievementOverlay") closeAchievement(); });

  let activeTask = null;
  $("#dashBox").addEventListener("click", async e => {
    if (e.target.closest("[data-flash-dismiss]")) { e.target.closest(".swap-notice").remove(); return; }
    const dismissNotice = e.target.closest("[data-notice-dismiss]");
    if (dismissNotice && dash) {
      dismissNotice.disabled = true;
      try {
        await api(`/api/trees/${dash.tree.id}/task-swap-requests/${Number(dismissNotice.dataset.noticeDismiss)}/notice/dismiss`, {
          method: "POST", headers: { "X-Guardian-Token": tokens.get(dash.tree.id) } });
        dismissNotice.closest(".swap-notice").remove();
      } catch (err) { toast(err.message); dismissNotice.disabled = false; }
      return;
    }
    const cancelSwap = e.target.closest("[data-swap-cancel]");
    if (cancelSwap && dash) {
      cancelSwap.disabled = true;
      try {
        const result = await api(`/api/trees/${dash.tree.id}/task-swap-requests/${Number(cancelSwap.dataset.swapCancel)}/cancel`, {
          method: "POST", headers: { "X-Guardian-Token": tokens.get(dash.tree.id) }
        });
        toast(result.message); await loadDashboard(dash.tree.id);
      } catch (err) { toast(err.message); cancelSwap.disabled = false; }
      return;
    }
    const cancelHelp = e.target.closest("[data-help-cancel]");
    if (cancelHelp) {
      cancelHelp.disabled = true;
      try {
        const result = await api(`/api/task-help-requests/${Number(cancelHelp.dataset.helpCancel)}/cancel`, { method: "POST" });
        toast(result.message); if (dash) await loadDashboard(dash.tree.id);
      } catch (err) { toast(err.message); cancelHelp.disabled = false; }
      return;
    }
    const responseButton = e.target.closest("[data-swap-accept], [data-swap-reject]");
    if (responseButton) {
      const requestId = Number(responseButton.dataset.swapAccept || responseButton.dataset.swapReject);
      const accept = responseButton.hasAttribute("data-swap-accept");
      responseButton.disabled = true;
      try {
        const responseTreeId = Number(responseButton.dataset.treeId || (dash && dash.tree.id));
        if (!responseTreeId || !tokens.get(responseTreeId)) throw new Error("Open this tree's guardian dashboard to respond.");
        const result = await api(`/api/trees/${responseTreeId}/task-swap-requests/${requestId}/respond`, {
          method: "POST", headers: { "Content-Type": "application/json", "X-Guardian-Token": tokens.get(responseTreeId) },
          body: JSON.stringify({ accept })
        });
        toast(result.message);
        swapFlash = { status: result.status, message: result.message };
        if (dash) await loadDashboard(dash.tree.id);
      } catch (err) { toast(err.message); responseButton.disabled = false; }
      return;
    }
    const unableButton = e.target.closest("[data-unable-today]");
    if (unableButton && dash) {
      unableButton.disabled = true;
      try {
        const result = await api(`/api/trees/${dash.tree.id}/tasks/${Number(unableButton.dataset.unableToday)}/unable-to-complete-today`, {
          method: "POST", headers: { "X-Guardian-Token": tokens.get(dash.tree.id) }
        });
        toast(result.message || "Marked Unable to Complete Today.");
        await loadDashboard(dash.tree.id);
      } catch (err) { toast(err.message); unableButton.disabled = false; }
      return;
    }
    const openSwap = e.target.closest("[data-open-swap]");
    if (openSwap && dash) {
      const taskId = Number(openSwap.dataset.openSwap);
      const focusNearby = openSwap.dataset.focus === "nearby";
      const overlay = $("#guardianChoiceOverlay");
      if (!overlay) return toast("Guardian selection panel is unavailable. Refresh the page.");
      overlay.hidden = false;
      const content = $("#guardianChoiceContent");
      content.innerHTML = `<p>Loading guardian profiles and nearby tree guardians…</p>`;
      try {
        const choices = await api(`/api/trees/${dash.tree.id}/task-helpers?task_id=${taskId}`, {
          headers: { "X-Guardian-Token": tokens.get(dash.tree.id) }
        });
        const card = (p, type) => `<article class="guardian-choice-card">
          <div class="guardian-choice-top">${p.profile_photo ? `<img src="${esc(p.profile_photo)}" alt="${esc(p.name)} profile">` : `<span class="g-av">${esc((p.name || "?").slice(0,1).toUpperCase())}</span>`}
            <div><h4>${esc(p.name)}</h4><small>${esc(p.role || "Tree guardian")} · ${esc(p.location || "Location not shared")}</small>
            <p><b>${esc(p.tree_name || "Tree guardian")}</b>${p.tree_code ? ` · ${esc(p.tree_code)}` : ""}</p>
            ${type === "swap" ? `<small>${p.watering_day ? `Waters on ${esc(p.watering_day)} · ` : ""}${p.guardian_until ? `Guardian until ${fmtDate(p.guardian_until)}` : ""}</small>${p.their_task ? `<p><small>Task you would receive: <b>${esc(p.their_task)}${p.their_task_day ? ` (${esc(p.their_task_day)})` : ""}</b>${choices.offered_task_day ? ` · you give up <b>${esc(choices.offered_task_day)}</b>` : ""}</small></p>` : ""}${p.swap_state === "rejected" ? `<p><span class="flag">Declined your request</span></p>` : ""}` : ""}</div></div>
          ${p.bio ? `<p>${esc(p.bio)}</p>` : ""}
          <div class="guardian-profile-details">${p.education ? `<span><b>Education:</b> ${esc(p.education)}</span>` : ""}${p.occupation ? `<span><b>Occupation:</b> ${esc(p.occupation)}</span>` : ""}${p.skills ? `<span><b>Skills:</b> ${esc(p.skills)}</span>` : ""}${p.interests ? `<span><b>Interests:</b> ${esc(p.interests)}</span>` : ""}</div>
          ${type === "swap" ? (p.swap_state === "pending"
            ? `<button class="btn btn-ghost-dark btn-sm" disabled>Request pending…</button>`
            : `<button class="btn btn-primary btn-sm" data-swap-target="${p.guardian_id}" ${p.has_pending_task ? "" : "disabled"}>${p.has_pending_task ? (p.swap_state === "rejected" ? "Ask again" : "Send swap request") : "No pending task to exchange"}</button>`) :
          `<button class="btn btn-primary btn-sm" data-help-target="${p.user_id}">Request nearby care help</button>`}
        </article>`;
        // Defensive client-side self-filter. The API also excludes duplicate
        // guardian rows linked to the current account.
        const same = (choices.same_tree_guardians || []).filter(p =>
          Number(p.guardian_id) !== Number(choices.current_guardian_id) &&
          (!choices.current_user_id || Number(p.user_id) !== Number(choices.current_user_id)));
        const nearby = (choices.nearby_guardians || []).filter(p =>
          !choices.current_user_id || Number(p.user_id) !== Number(choices.current_user_id));
        const sameHtml = `<h3>Other guardians of this tree</h3>
          ${same.length ? `<div class="guardian-choice-grid">${same.map(p => card(p,"swap")).join("")}</div>` : `<p class="g-empty">There are no other registered guardians for this tree.</p>`}`;
        const nearbyHtml = `<h3>Nearby guardians of other trees</h3>
          <p class="g-empty">${esc(choices.nearby_message || "Request temporary care help from a nearby guardian of another tree.")}</p>
          ${nearby.length ? `<div class="guardian-choice-grid">${nearby.map(p => card(p,"help")).join("")}</div>` : `<p class="g-empty">No nearby guardians of other trees were found${choices.location ? ` in ${esc(choices.location)}` : ""}.</p>`}`;
        content.innerHTML = (focusNearby || choices.any_rejected) ? nearbyHtml + sameHtml : sameHtml + nearbyHtml;
        overlay.dataset.taskId = String(taskId);
      } catch (err) { content.innerHTML = `<p>${esc(err.message)}</p>`; }
      return;
    }
    const closeSwap = e.target.closest("[data-close-guardian-choices]");
    if (closeSwap) { $("#guardianChoiceOverlay").hidden = true; return; }
    const swapTarget = e.target.closest("[data-swap-target]");
    if (swapTarget && dash) {
      const targetGuardianId = Number(swapTarget.dataset.swapTarget);
      const taskId = Number($("#guardianChoiceOverlay").dataset.taskId);
      swapTarget.disabled = true;
      try {
        const result = await api(`/api/trees/${dash.tree.id}/tasks/${taskId}/swap`, {
          method: "POST", headers: { "Content-Type": "application/json", "X-Guardian-Token": tokens.get(dash.tree.id) },
          body: JSON.stringify({ target_guardian_id: targetGuardianId })
        });
        toast(result.message || "Swap request sent. Waiting for the other guardian to accept.");
        $("#guardianChoiceOverlay").hidden = true;
        await loadDashboard(dash.tree.id);
      } catch (err) { toast(err.message); swapTarget.disabled = false; }
      return;
    }
    const helpTarget = e.target.closest("[data-help-target]");
    if (helpTarget && dash) {
      const recipientUserId = Number(helpTarget.dataset.helpTarget);
      const taskId = Number($("#guardianChoiceOverlay").dataset.taskId);
      helpTarget.disabled = true;
      try {
        const result = await api(`/api/trees/${dash.tree.id}/task-help-requests`, {
          method: "POST", headers: { "Content-Type": "application/json", "X-Guardian-Token": tokens.get(dash.tree.id) },
          body: JSON.stringify({ task_id: taskId, recipient_user_id: recipientUserId })
        });
        toast(result.message || "Nearby help request sent. The task stays with you until accepted.");
        $("#guardianChoiceOverlay").hidden = true;
        await loadDashboard(dash.tree.id);
      } catch (err) { toast(err.message); helpTarget.disabled = false; }
      return;
    }
    const b = e.target.closest("[data-done]"); if (!b || !dash) return;
    const k = dash.due.find(x => x.id === +b.dataset.done); if (!k) return;
    activeTask = k;
    $("#tmTitle").textContent = k.title; $("#tmDesc").textContent = k.description;
    $("#tmPhoto").value = ""; $("#tmPreview").hidden = true;
    $("#tmNote").value = ""; $("#tmFlag").checked = false;
    $("#taskModal").hidden = false;
  });
  /* Task completion modal handlers follow. */
  $("#tmPhoto").addEventListener("change", () => {
    const f = $("#tmPhoto").files[0], pv = $("#tmPreview");
    if (pv.src.startsWith("blob:")) URL.revokeObjectURL(pv.src);
    if (f) { pv.src = URL.createObjectURL(f); pv.hidden = false; } else pv.hidden = true;
  });
  const closeTask = () => { $("#taskModal").hidden = true; activeTask = null; };
  $("#tmCancel").onclick = closeTask;
  $("#taskModal").addEventListener("click", e => { if (e.target.id === "taskModal") closeTask(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape") closeTask(); });
  $("#taskForm").addEventListener("submit", async e => {
    e.preventDefault(); if (!activeTask || !dash) return;
    const fd = new FormData(), file = $("#tmPhoto").files[0], treeId = dash.tree.id;
    if (!file) return toast("Please attach a photograph as proof.");
    if (file.size > 15 * 1024 * 1024) return toast("Image is too large (max 15 MB).");
    fd.append("photo", file);
    fd.append("note", $("#tmNote").value.trim()); fd.append("flagged", $("#tmFlag").checked);
    // Signals the server uses to check WHEN and WHERE the photo was taken.
    fd.append("tz_offset_min", String(new Date().getTimezoneOffset()));
    if (file.lastModified) fd.append("file_last_modified", String(file.lastModified));
    busy(true, "Checking your photo…");
    const pos = await new Promise(res => {
      if (!("geolocation" in navigator)) return res(null);
      navigator.geolocation.getCurrentPosition(p => res(p.coords), () => res(null), { enableHighAccuracy: true, timeout: 6000, maximumAge: 60000 });
    });
    if (pos) { fd.append("client_lat", String(pos.latitude)); fd.append("client_lng", String(pos.longitude)); fd.append("client_acc", String(pos.accuracy)); }
    try {
      const completed = await api(`/api/trees/${treeId}/tasks/${activeTask.id}/complete`, { method: "POST", body: fd, headers: { "X-Guardian-Token": tokens.get(treeId) } });
      const taskTitle = activeTask.title;
      closeTask();
      await loadDashboard(treeId);
      if (completed?.task?.verify_status === "verified") {
        showAchievement(taskTitle, completed.task.kind);
      } else {
        toast("Proof submitted successfully. Your points and badge will appear after verification.");
      }
    } catch (err) { toast(err.message); } finally { busy(false); }
  });

  /* ---------- nearby + my trees ---------- */
  const card = t => {
    const count = Number(t.guardian_count || 0);
    const guardianText = count === 0 ? "No guardian yet · First adoption" : `${count} active guardian${count === 1 ? "" : "s"} · ${3-count} spot${3-count === 1 ? "" : "s"} open`;
    return `<a class="tree-card" href="#tree/${t.id}">
      ${t.photo_url ? `<img src="${esc(t.photo_url)}" alt="${esc(t.common_name)}">` : `<span class="tree-card-placeholder" aria-hidden="true"><svg><use href="#i-tree"/></svg></span>`}
      <div class="tree-card-info"><strong>${esc(t.common_name)}</strong><em>${esc(t.scientific_name)}</em>
        <small>${esc(t.tree_code)} · ${guardianText}</small>
        <span class="tree-card-status">${count === 0 ? "Available for adoption" : "Open for co-guardians"}</span>${t.slot_reopened ? `<span class="tree-card-status" style="background:#fff3cd;color:#765600">Needs a new guardian</span>` : ""}
      </div>
      ${t.distance_m != null ? `<div class="tree-distance"><strong>${esc(fmtDist(t.distance_m))}</strong></div>` : ""}
    </a>`;
  };

  let nearFilter = "all";
  function setFilter(f) {
    nearFilter = f;
    $("#fltAll").classList.toggle("active", f === "all"); $("#fltAll").setAttribute("aria-selected", f === "all");
    $("#fltAvail").classList.toggle("active", f === "avail"); $("#fltAvail").setAttribute("aria-selected", f === "avail");
    loadNearby().catch(e => toast(e.message));
  }
  $("#fltAll").onclick = () => setFilter("all");
  $("#fltAvail").onclick = () => setFilter("avail");

  async function loadNearby() {
    const empty = $("#nearEmpty"), list = $("#nearList");
    if (state.perm !== "ok") { empty.hidden = false; list.innerHTML = ""; $("#btnNearLocate").hidden = false; $("#nearTitle").textContent = "Share your location to see nearby trees"; $("#nearDesc").textContent = "We use your GPS position to find trees registered around you."; return; }
    const avail = nearFilter === "avail";
    const trees = await api(avail
      ? `/api/trees/available?lat=${state.loc.lat}&lng=${state.loc.lng}&radius_m=10000`
      : `/api/trees/nearby?lat=${state.loc.lat}&lng=${state.loc.lng}&radius_m=3000`);
    // Recompute from this user's latest GPS position and each tree's own stored
    // coordinates. Equal results are possible only when coordinates are equal.
    trees.forEach(tree => {
      const calculated = distanceFromUser(state.loc.lat, state.loc.lng, tree.latitude, tree.longitude);
      if (calculated !== null) tree.distance_m = calculated;
      else delete tree.distance_m;
    });
    // Available list: no guardians first, then one, then two; within each
    // guardian-count group, show the nearest tree first.
    if (avail) trees.sort((a, b) => Number(a.guardian_count || 0) - Number(b.guardian_count || 0) || Number(a.distance_m ?? Infinity) - Number(b.distance_m ?? Infinity) || Number(a.id) - Number(b.id));
    $("#btnNearLocate").hidden = true;
    empty.hidden = trees.length > 0;
    $("#nearTitle").textContent = avail ? "No trees with an open guardian spot nearby" : "No registered trees nearby yet";
    $("#nearDesc").textContent = avail ? "All trees within 10 km already have three active guardians. Try again later or explore all nearby trees." : "Nothing within 3 km. Be the first to register one!";
    list.innerHTML = trees.map(card).join("");
  }
  let myTreeCategory = "registered";
  const myTreeCategories = {
    registered: {url:"/api/trees/mine/registered", title:"No trees registered yet", desc:"Trees you register while logged in will appear here."},
    completed: {url:"/api/trees/mine/completed", title:"No completed adoptions yet", desc:"Trees whose adoption period has ended will appear here."},
    current: {url:"/api/trees/mine/current", title:"No current adoptions", desc:"Trees for which you are currently a guardian will appear here."}
  };
  async function loadMyTrees(category = myTreeCategory) {
    myTreeCategory = category;
    document.querySelectorAll("[data-my-category]").forEach(button => {
      const active = button.dataset.myCategory === category;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
    });
    if (!state.user) {
      $("#myEmpty").hidden = false; $("#myList").innerHTML = "";
      $("#myEmptyTitle").textContent = "Please log in to view your trees";
      $("#myEmptyDesc").textContent = "Your registered trees and adoption journeys are linked to your account.";
      return;
    }
    const config = myTreeCategories[category] || myTreeCategories.registered;
    $("#myList").innerHTML = `<p class="g-empty">Loading…</p>`;
    try {
      const trees = await api(config.url);
      $("#myEmpty").hidden = trees.length > 0;
      $("#myEmptyTitle").textContent = config.title;
      $("#myEmptyDesc").textContent = config.desc;
      $("#myList").innerHTML = trees.map(card).join("");
    } catch (error) { $("#myList").innerHTML = `<p class="g-empty">${esc(error.message)}</p>`; }
  }
  document.querySelectorAll("[data-my-category]").forEach(button => {
    button.addEventListener("click", () => loadMyTrees(button.dataset.myCategory));
  });

  if (navigator.permissions) navigator.permissions.query({ name: "geolocation" }).then(p => {
    if (p.state === "granted") requestLocation();
    else if (p.state === "denied") { state.perm = "denied"; refresh(); }
  }).catch(() => { });


  /* ---------- accounts: sign up / log in / log out ---------- */
  let authMode = "login";
  function renderAuth() {
    const u = state.user;
    document.body.classList.toggle("auth-required", !u);
    $("#authOut").hidden = !!u; $("#authIn").hidden = !u;
    const avatar = $("#navProfilePhoto"), fallback = $("#navProfileFallback");
    if (u?.profile_photo) {
      avatar.onerror = () => {
        avatar.onerror = null; avatar.removeAttribute("src"); avatar.hidden = true; avatar.style.display = "none"; fallback.hidden = false; fallback.style.display = "block";
      };
      avatar.src = u.profile_photo;
      avatar.hidden = false;
      avatar.style.display = "block";
      fallback.hidden = true;
      fallback.style.display = "none";
    } else {
      avatar.onerror = null;
      avatar.removeAttribute("src");
      avatar.hidden = true;
      avatar.style.display = "none";
      fallback.hidden = false;
      fallback.style.display = "block";
    }
    $("#welcomeText").innerHTML = u
      ? `Welcome back, <b>${esc(u.name.split(" ")[0])}</b> 🌳`
      : `New here? <b>Create a free account</b> to keep your trees and guardianships with you.`;
    $("#welcomeBtns").hidden = !!u;
  }
  function setAuthMode(mode) {
    authMode = mode;
    const su = mode === "signup";
    $("#tabLogin").classList.toggle("active", !su); $("#tabLogin").setAttribute("aria-selected", String(!su));
    $("#tabSignup").classList.toggle("active", su); $("#tabSignup").setAttribute("aria-selected", String(su));
    $("#fldName").hidden = !su; $("#pwHint").hidden = !su;
    $("#auPass").autocomplete = su ? "new-password" : "current-password";
    $("#authTitle").textContent = su ? "Create your account" : "Welcome back";
    $("#authSub").textContent = su ? "Join TreeTalk AI to identify, talk to and adopt trees." : "Log in to your TreeTalk AI account.";
    $("#authSubmit").innerHTML = su ? 'Create account <span aria-hidden="true">→</span>' : 'Log in <span aria-hidden="true">→</span>';
    $("#authSwitchCopy").innerHTML = su
      ? 'Already have an account? <button type="button" id="authSwitchLogin">Log in</button>'
      : 'New to TreeTalk AI? <button type="button" id="authSwitchSignup">Create an account</button>';
    $("#authSwitchSignup")?.addEventListener("click", () => setAuthMode("signup"));
    $("#authSwitchLogin")?.addEventListener("click", () => setAuthMode("login"));
    $("#authErr").hidden = true;
  }
  function openAuth(mode) {
    setAuthMode(mode);
    $("#authForm").reset(); $("#authErr").hidden = true;
    $("#authModal").hidden = false;
    setTimeout(() => $(mode === "signup" ? "#auName" : "#auEmail").focus(), 50);
  }
  const closeAuth = () => { $("#authModal").hidden = true; };
  $("#btnLogin").onclick = $("#heroLogin").onclick = () => openAuth("login");
  $("#btnSignup").onclick = $("#heroSignup").onclick = () => openAuth("signup");
  $("#tabLogin").onclick = () => setAuthMode("login");
  $("#tabSignup").onclick = () => setAuthMode("signup");
  $("#authSwitchSignup").onclick = () => setAuthMode("signup");
  $("#authClose").onclick = closeAuth;
  $("#authModal").addEventListener("click", e => { if (e.target.id === "authModal") closeAuth(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape") closeAuth(); });

  $("#forgotPassword").onclick = async () => {
    const email = $("#auEmail").value.trim(), err = $("#authErr");
    err.hidden = true;
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
      err.textContent = "Enter your account email first."; err.hidden = false; return;
    }
    try {
      const resetStart = await api("/api/auth/forgot-password", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email }) });
      if (resetStart.demo_code) {
        alert(`${resetStart.message}\n\nDemo reset code: ${resetStart.demo_code}`);
      } else {
        toast(resetStart.message || "Check your email for the reset code.");
      }
      const code = prompt(resetStart.demo_code
        ? "Enter the 6-digit demo reset code shown below:"
        : "Enter the 6-digit reset code sent to your registered email:", resetStart.demo_code || "");
      if (!code) return;
      const newPassword = prompt("Enter your new password (at least 8 characters):");
      if (!newPassword || newPassword.length < 8) { toast("Password must be at least 8 characters."); return; }
      await api("/api/auth/reset-password", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, code: code.trim(), new_password: newPassword }) });
      toast("Password updated. Please log in with your new password.");
      $("#auPass").value = "";
    } catch (ex) { err.textContent = ex.message; err.hidden = false; }
  };

  $("#authForm").addEventListener("submit", async e => {
    e.preventDefault();
    const err = $("#authErr"), btn = $("#authSubmit");
    const name = $("#auName").value.trim(), email = $("#auEmail").value.trim(), password = $("#auPass").value;
    const fail = m => { err.textContent = m; err.hidden = false; };
    err.hidden = true;
    if (authMode === "signup" && !name) return fail("Please enter your name.");
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return fail("Please enter a valid email address.");
    if (authMode === "signup" && password.length < 8) return fail("Password must be at least 8 characters.");
    if (!password) return fail("Please enter your password.");
    btn.disabled = true;
    try {
      const d = await api(authMode === "signup" ? "/api/auth/signup" : "/api/auth/login", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(authMode === "signup" ? { name, email, password } : { email, password })
      });
      state.user = d.user; renderAuth(); closeAuth(); if (location.hash === "#help") openHelp().catch(() => {});
      loadMyTrees().catch(() => {});
      toast(authMode === "signup" ? `Welcome to TreeTalk AI, ${d.user.name.split(" ")[0]}!` : `Welcome back, ${d.user.name.split(" ")[0]}!`);
    } catch (ex) { fail(ex.message); }
    finally { btn.disabled = false; }
  });


  // Optional profile editor. Registration stays short; profile fields can be completed later.
  function fillProfileForm(u) {
    const f = $("#profileForm");
    $("#profileName").value = u?.display_name || u?.name || "";
    $("#profileAge").value = u?.age ?? "";
    $("#profileEmail").value = u?.email || "";
    f.elements.bio.value = u?.bio || "";
    f.elements.location.value = u?.location || "";
    f.elements.occupation.value = u?.occupation || "";
    f.elements.profile_public.checked = u?.profile_public !== false;
    $("#profilePublicUrl").value = (u?.profile_public !== false && u?.id) ? `${location.origin}/profile/${u.id}` : "";
    $("#profilePreview").hidden = !u?.profile_photo;
    if (u?.profile_photo) $("#profilePreview").src = u.profile_photo;
    $("#profilePhoto").value = "";
    $("#profilePasswordDisplay").type = "password";
    $("#profilePasswordNote").hidden = true;
    $("#profilePasswordEye").textContent = "◉";
    $("#profileErr").hidden = true;
  }
  $("#profilePasswordEye").addEventListener("click", () => {
    const note = $("#profilePasswordNote");
    note.hidden = !note.hidden;
    $("#profilePasswordEye").setAttribute("aria-label", note.hidden ? "Explain password protection" : "Hide password explanation");
    $("#profilePasswordEye").textContent = note.hidden ? "◉" : "◎";
  });
  document.querySelectorAll("[data-toggle-password]").forEach(button => {
    button.addEventListener("click", () => {
      const input = document.getElementById(button.dataset.togglePassword);
      const reveal = input.type === "password";
      input.type = reveal ? "text" : "password";
      button.setAttribute("aria-label", reveal ? "Hide password" : "Show password");
      button.textContent = reveal ? "◎" : "◉";
    });
  });
  function activateProfileTab(name) {
    document.querySelectorAll("[data-profile-tab]").forEach(tab => {
      const active = tab.dataset.profileTab === name;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".profile-tab-panel").forEach(panel => {
      panel.hidden = panel.id !== `profileTab${name[0].toUpperCase()}${name.slice(1)}`;
    });
    if (name === "requests") loadTaskHelpInbox();
    if (name === "memories") loadAdoptionMemories();
  }
  document.querySelectorAll("[data-profile-tab]").forEach(tab => {
    tab.addEventListener("click", () => activateProfileTab(tab.dataset.profileTab));
  });
  $("#btnProfile").onclick = () => {
    fillProfileForm(state.user);
    activateProfileTab("details");
    $("#profileModal").hidden = false;
  };
  $("#profileClose").onclick = () => { $("#profileModal").hidden = true; };
  let adoptionMemoryRows = [];
  let adoptionMemoryFilter = "active";
  function renderAdoptionMemories() {
    const box = $("#adoptionMemories");
    const rows = adoptionMemoryRows.filter(m => {
      const done = /complete|ended|expired/i.test(String(m.status || ""));
      return adoptionMemoryFilter === "completed" ? done : !done;
    });
    document.querySelectorAll("[data-memory-filter]").forEach(tab => {
      const active = tab.dataset.memoryFilter === adoptionMemoryFilter;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    if (!rows.length) {
      box.innerHTML = `<p class="memory-empty">${adoptionMemoryFilter === "active" ? "No active adoptions right now." : "No completed adoptions yet."}</p>`;
      return;
    }
    box.innerHTML = rows.map(m => {
      const guardianName = state.user?.name || "Tree Guardian";
      const isCompleted = /complete|ended|expired/i.test(String(m.status || ""));
      const memoryClass = isCompleted ? "adoption-memory-card adoption-memory-completed" : "adoption-memory-card adoption-memory-active";
      const letter = cleanCompletionText(m.thank_you_letter, guardianName);
      const letterHtml = esc(letter).split(/\\n\\s*\\n/).map(part => `<p>${part.replace(/\\n/g,"<br>")}</p>`).join("");
      return `<article class="panel ${memoryClass}">
        <div class="memory-status-label">${isCompleted ? "✓ Adoption completed" : "● Active adoption"}</div>
        <h4>${esc(m.tree_name)} · ${esc(m.tree_code)}</h4>
        <small>${esc(fmtDate(m.start_date))} – ${esc(fmtDate(m.end_date))} · ${esc(m.status)}</small>
        ${letter ? `<details class="memory-letter"><summary>View thank-you letter</summary><article class="completion-letter memory-letter-paper"><header class="letter-top"><div class="letter-mark" aria-hidden="true">🌳</div><div class="letter-brand">TreeTalk AI · Tree Adoption</div><h2>A Heartfelt Thank You</h2><div class="letter-subtitle">A special message from your adopted tree</div></header><div class="letter-body">${letterHtml}</div><div class="letter-seal">🌱<br>GROW<br>WITH CARE</div></article></details>` : `<p>Thank-you letter: ${esc(m.completion_ai_status)}</p>`}
        ${m.video_url ? `<p><a href="${esc(m.video_url)}" target="_blank" rel="noopener">Watch / download thank-you video</a></p>` : `<p>Thank-you video has not been generated yet.</p>`}
      </article>`;
    }).join("");
  }
  async function loadAdoptionMemories() {
    const box = $("#adoptionMemories");
    box.innerHTML = "<p>Loading your saved adoption memories…</p>";
    try {
      const data = await api("/api/auth/my-adoption-memories");
      adoptionMemoryRows = [...data.memories].sort((a, b) => {
        const doneA = /complete|ended|expired/i.test(String(a.status || ""));
        const doneB = /complete|ended|expired/i.test(String(b.status || ""));
        return Number(doneA) - Number(doneB);
      });
      renderAdoptionMemories();
    } catch (e) { box.innerHTML = `<p>${esc(e.message)}</p>`; }
  }
  document.querySelectorAll("[data-memory-filter]").forEach(tab => {
    tab.addEventListener("click", () => { adoptionMemoryFilter = tab.dataset.memoryFilter; renderAdoptionMemories(); });
  });
  $("#loadAdoptionMemories").onclick = loadAdoptionMemories;
  async function loadTaskHelpInbox() {
    const box = $("#taskHelpInbox"); box.innerHTML = "<p>Checking requests…</p>";
    try {
      const rows = await api("/api/task-help-requests/inbox");
      if (!rows.length) { box.innerHTML = "<p>No pending nearby care requests.</p>"; return; }
      box.innerHTML = rows.map(r => `<article class="task task-help-request">
        <div class="task-body"><h4>${esc(r.tree_name)} · ${esc(r.tree_code)}</h4>
          ${r.tree_photo_url ? `<img src="${esc(r.tree_photo_url)}" alt="${esc(r.tree_name)}" style="width:110px;height:90px;object-fit:cover;border-radius:10px">` : ""}
          <p><b>Task:</b> ${esc(r.task_title)}</p><p><b>Instructions:</b> ${esc(r.task_description || "Follow the tree guardian's care instructions.")}</p>
          <p><b>Requested by:</b> ${esc(r.requester_name)} · ${esc(r.location || "Location not recorded")}</p>
          ${r.due_date ? `<p><b>Due:</b> ${esc(new Date(r.due_date).toLocaleString())}</p>` : ""}
          ${Number.isFinite(Number(r.latitude)) && Number.isFinite(Number(r.longitude)) ? `<p><a href="https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(r.latitude + "," + r.longitude)}" target="_blank" rel="noopener">View tree location on map</a></p>` : ""}
          <p class="g-empty">Accepting adds this one temporary care task to your helper dashboard. It does not transfer tree ownership or change your own tree tasks.</p>
        </div><div class="task-actions"><button class="btn btn-primary btn-sm" data-help-accept="${r.id}" type="button">Accept</button><button class="btn btn-ghost-dark btn-sm" data-help-reject="${r.id}" type="button">Reject</button></div></article>`).join("");
    } catch (e) { box.innerHTML = `<p>${esc(e.message)}</p>`; }
  }
  $("#loadTaskHelpInbox").onclick = loadTaskHelpInbox;
  $("#taskHelpInbox").addEventListener("click", async e => {
    const b = e.target.closest("[data-help-accept], [data-help-reject]"); if (!b) return;
    const requestId = Number(b.dataset.helpAccept || b.dataset.helpReject), accept = b.hasAttribute("data-help-accept"); b.disabled = true;
    try { const result = await api(`/api/task-help-requests/${requestId}/respond`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ accept }) }); if (accept && result.owner_token && result.tree_id) { tokens.set(result.tree_id, result.owner_token); remember(result.tree_id); } toast(result.message); await loadTaskHelpInbox(); }
    catch (err) { toast(err.message); b.disabled = false; }
  });
  $("#profileModal").addEventListener("click", e => { if (e.target.id === "profileModal") $("#profileModal").hidden = true; });
  $("#shareProfile").onclick = async () => {
    if (!state.user?.profile_public) return toast("Make your profile public first to share it.");
    const url = `${location.origin}/profile/${state.user.id}`;
    try { await navigator.clipboard.writeText(url); toast("Public profile link copied."); }
    catch { toast(url); }
  };
  $("#profilePhoto").onchange = e => {
    const file = e.target.files[0];
    if (!file) return;
    if (!["image/jpeg","image/png","image/webp"].includes(file.type) || file.size > 5*1024*1024) {
      e.target.value = ""; return toast("Choose a JPG, PNG or WEBP image up to 5 MB.");
    }
    $("#profilePreview").src = URL.createObjectURL(file);
    $("#profilePreview").hidden = false;
  };
  $("#profileForm").addEventListener("submit", async e => {
    e.preventDefault();
    const form = e.currentTarget, err = $("#profileErr"), btn = $("#profileSave");
    const fd = new FormData(form);
    if (!String(fd.get("age") || "").trim()) fd.delete("age");
    fd.set("profile_public", form.elements.profile_public.checked ? "true" : "false");
    const photo = $("#profilePhoto").files[0];
    if (photo) fd.set("photo", photo);
    btn.disabled = true; err.hidden = true;
    try {
      const d = await api("/api/auth/profile", {method:"PUT", body:fd});
      state.user = d.user;
      $("#profilePublicUrl").value = d.user?.profile_public ? `${location.origin}/profile/${d.user.id}` : "";
      renderAuth(); $("#profileModal").hidden = true;
      toast("Your profile has been saved.");
    } catch(ex) { err.textContent = ex.message; err.hidden = false; }
    finally { btn.disabled = false; }
  });

  $("#btnLogout").onclick = async () => {
    // Revoke the signed-in session before returning to the public landing page.
    try { await api("/api/auth/logout", { method: "POST" }); }
    catch (e) { toast(`Logout could not be confirmed: ${e.message}`); return; }

    // Guardian tokens and remembered tree IDs belong to the previous browser user.
    // Clear them so the next account never inherits the previous account's dashboard.
    ["tt_tokens", "tt_my_trees", "tt_name"].forEach(key => localStorage.removeItem(key));
    state.user = null;
    dash = null;

    // Return to the app's index/landing page (not the last dashboard or login modal).
    // A fresh page load also clears any account-specific dashboard content in memory.
    window.location.replace(location.pathname + location.search);
  };
  api("/api/auth/me").then(d => { state.user = d.user; renderAuth(); }).catch(() => { state.user = null; renderAuth(); });

  // Always start from the public landing page when the application URL is opened.
  // A previous dashboard hash must not reopen another user's last screen.
  if (location.hash) history.replaceState(null, "", location.pathname + location.search);
  refresh(); route();
})();
