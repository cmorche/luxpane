/* Interactive browser emulation of the LuxPane single-pane widget */
(() => {
  "use strict";

  const root = document.getElementById("lg-rgb-demo");
  if (!root) return;

  const SCENES = {
    day:   { power: true,  hue: 195, sat: 0.45, bri: 0.90, fading: false, ambient: false, kbdPower: true,  syncKbd: true,  kbdBri: 0.75, scrLg: 80, scrGb: 75 },
    night: { power: true,  hue: 24,  sat: 0.85, bri: 0.45, fading: false, ambient: false, kbdPower: true,  syncKbd: true,  kbdBri: 0.45, scrLg: 35, scrGb: 30 },
    dark:  { power: false, hue: 24,  sat: 0.90, bri: 0.25, fading: false, ambient: false, kbdPower: false, syncKbd: false, kbdBri: 0.20, scrLg: 15, scrGb: 15 },
    focus: { power: true,  hue: 215, sat: 0.75, bri: 0.65, fading: false, ambient: false, kbdPower: true,  syncKbd: false, kbdHue: 190, kbdBri: 0.60, scrLg: 65, scrGb: 55 },
  };

  const state = {
    power: true,
    hue: 190,
    sat: 0.85,
    bri: 0.78,
    fading: false,
    ambient: false,
    period: 20,
    kbdPower: true,
    syncKbd: true,
    kbdHue: 25,
    kbdBri: 0.65,
    kbdEffect: "solid",
    wledPower: true,
    wledSync: true,
    wledFade: false,
    wledHue: 35,
    wledBri: 0.80,
    scrLg: 52,
    scrGb: 34,
    scrLgOn: true,
    scrGbOn: true,
    rgbOpen: true,
    kbdOpen: true,
    accOpen: true,
    autoOffLock: true,
    locked: false,
    activeScene: "",
  };

  const els = {
    stage: root.querySelector(".rgb-stage"),
    card: root.querySelector(".rgb-widget-card"),
    hexSvg: root.querySelector(".rgb-hex-svg"),
    hexRing: root.querySelector(".rgb-hex-ring"),
    rgbBody: document.getElementById("demo-rgb-body"),
    rgbToggle: document.getElementById("demo-rgb-toggle"),
    kbdToggle: document.getElementById("demo-kbd-toggle"),
    accBody: document.getElementById("demo-acc-body"),
    accToggle: document.getElementById("demo-acc-toggle"),
    accStatusDot: document.getElementById("demo-acc-dot"),
    power: document.getElementById("demo-power"),
    hex: document.getElementById("demo-hex"),
    meta: document.getElementById("demo-meta"),
    hue: document.getElementById("demo-hue"),
    bri: document.getElementById("demo-bri"),
    briVal: document.getElementById("demo-bri-val"),
    sat: document.getElementById("demo-sat"),
    satVal: document.getElementById("demo-sat-val"),
    fade: document.getElementById("demo-fade"),
    ambient: document.getElementById("demo-ambient"),
    periodRow: document.getElementById("demo-period-row"),
    period: document.getElementById("demo-period"),
    periodVal: document.getElementById("demo-period-val"),
    kbdPower: document.getElementById("demo-kbd-power"),
    kbdControls: document.getElementById("demo-kbd-controls"),
    kbdSync: document.getElementById("demo-kbd-sync"),
    kbdHueBox: document.getElementById("demo-kbd-hue-box"),
    kbdHue: document.getElementById("demo-kbd-hue"),
    kbdBri: document.getElementById("demo-kbd-bri"),
    kbdBriVal: document.getElementById("demo-kbd-bri-val"),
    kbdEffRow: document.getElementById("demo-kbd-eff-row"),
    kbdEff: document.getElementById("demo-kbd-eff"),
    wledPower: document.getElementById("demo-wled-power"),
    wledSync: document.getElementById("demo-wled-sync"),
    wledFade: document.getElementById("demo-wled-fade"),
    wledFadeWrap: document.getElementById("demo-wled-fade-wrap"),
    wledHueBox: document.getElementById("demo-wled-hue-box"),
    wledHue: document.getElementById("demo-wled-hue"),
    wledBri: document.getElementById("demo-wled-bri"),
    wledBriVal: document.getElementById("demo-wled-bri-val"),
    scrAll: document.getElementById("demo-scr-all"),
    scrAllVal: document.getElementById("demo-scr-all-val"),
    scrLg: document.getElementById("demo-scr-lg"),
    scrLgVal: document.getElementById("demo-scr-lg-val"),
    scrLgPwr: document.getElementById("demo-scr-lg-pwr"),
    scrGb: document.getElementById("demo-scr-gb"),
    scrGbVal: document.getElementById("demo-scr-gb-val"),
    scrGbPwr: document.getElementById("demo-scr-gb-pwr"),
    scrLgBadge: document.getElementById("demo-tile-lg"),
    scrGbBadge: document.getElementById("demo-tile-gb"),
    keyGrid: document.getElementById("demo-key-grid"),
    lockAuto: document.getElementById("demo-lock-auto"),
    lockBtn: document.getElementById("demo-lock-btn"),
  };

  if (els.keyGrid) {
    for (let i = 0; i < 36; i++) {
      const k = document.createElement("div");
      k.className = "rgb-keycap";
      els.keyGrid.appendChild(k);
    }
  }

  function logSat(s) {
    const c = Math.max(0, Math.min(1, s));
    return Math.log(1 + 20 * c) / Math.log(21);
  }

  function hsvToRgb(hDeg, sSlider, v) {
    const h = ((((hDeg % 360) + 360) % 360) / 60);
    const s = logSat(sSlider);
    const c = v * s;
    const x = c * (1 - Math.abs((h % 2) - 1));
    const m = v - c;
    let r = 0, g = 0, b = 0;
    if (h < 1)      { r = c; g = x; b = 0; }
    else if (h < 2) { r = x; g = c; b = 0; }
    else if (h < 3) { r = 0; g = c; b = x; }
    else if (h < 4) { r = 0; g = x; b = c; }
    else if (h < 5) { r = x; g = 0; b = c; }
    else            { r = c; g = 0; b = x; }
    return [
      Math.round((r + m) * 255),
      Math.round((g + m) * 255),
      Math.round((b + m) * 255),
    ];
  }

  function rgbToHex(rgb) {
    return "#" + rgb.map((n) => Math.max(0, Math.min(255, n)).toString(16).padStart(2, "0")).join("").toUpperCase();
  }

  function syncSceneButtons() {
    root.querySelectorAll(".rgb-scene-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.scene === state.activeScene);
    });
  }

  function syncInputsFromState() {
    if (els.power) els.power.checked = state.power;
    if (els.hue) els.hue.value = String(Math.round(state.hue) % 360);
    if (els.bri) els.bri.value = String(Math.round(state.bri * 100));
    if (els.sat) els.sat.value = String(Math.round(state.sat * 100));
    if (els.fade) els.fade.checked = state.fading;
    if (els.ambient) els.ambient.checked = state.ambient;
    if (els.periodRow) els.periodRow.classList.toggle("rgb-hidden", !state.fading);
    if (els.kbdPower) els.kbdPower.checked = state.kbdPower;
    if (els.kbdSync) els.kbdSync.checked = state.syncKbd;
    if (els.kbdHue) els.kbdHue.value = String(Math.round(state.kbdHue) % 360);
    if (els.kbdBri) els.kbdBri.value = String(Math.round(state.kbdBri * 100));
    if (els.wledPower) els.wledPower.checked = state.wledPower;
    if (els.wledSync) els.wledSync.checked = state.wledSync;
    if (els.wledFade) els.wledFade.checked = state.wledFade;
    if (els.wledHue) els.wledHue.value = String(Math.round(state.wledHue) % 360);
    if (els.wledBri) els.wledBri.value = String(Math.round(state.wledBri * 100));
    if (els.scrLg) els.scrLg.value = String(state.scrLg);
    if (els.scrGb) els.scrGb.value = String(state.scrGb);
    if (els.scrAll) els.scrAll.value = String(Math.round((state.scrLg + state.scrGb) / 2));
    if (els.lockAuto) els.lockAuto.checked = state.autoOffLock;
    syncSceneButtons();
  }

  function render(nowMs) {
    const t = (nowMs || performance.now()) / 1000;
    const blackout = state.locked && state.autoOffLock;

    const lgOn = state.power && !blackout;
    const lgRgb = lgOn ? hsvToRgb(state.hue, state.sat, state.bri) : [48, 52, 64];
    const lgHex = lgOn ? rgbToHex(lgRgb) : (blackout ? "LOCKED (OFF)" : "OFF");
    const lgGlow = lgOn
      ? `rgba(${lgRgb[0]}, ${lgRgb[1]}, ${lgRgb[2]}, ${(0.25 + state.bri * 0.55).toFixed(2)})`
      : "rgba(0, 0, 0, 0)";

    let kbdHue = state.syncKbd ? state.hue : state.kbdHue;
    let kbdBri = state.kbdBri;
    const kbdOn = state.kbdPower && !blackout;
    if (!state.syncKbd && kbdOn) {
      if (state.kbdEffect === "breathing") {
        kbdBri = state.kbdBri * (0.25 + 0.75 * (0.5 + 0.5 * Math.sin(t * 2.4)));
      } else if (state.kbdEffect === "cycle") {
        kbdHue = (t * 45) % 360;
      }
    }
    const kbdRgb = kbdOn ? hsvToRgb(kbdHue, state.syncKbd ? state.sat : 1.0, kbdBri) : [42, 46, 56];
    const kbdGlow = kbdOn
      ? `rgba(${kbdRgb[0]}, ${kbdRgb[1]}, ${kbdRgb[2]}, ${(0.15 + kbdBri * 0.55).toFixed(2)})`
      : "rgba(0, 0, 0, 0)";

    const wledOn = state.wledPower && !blackout && (!state.wledSync || state.power);
    const wledRgb = wledOn
      ? hsvToRgb(state.wledSync ? state.hue : state.wledHue, state.wledSync ? state.sat : 1.0, state.wledBri)
      : [42, 46, 56];
    const wledGlow = wledOn
      ? `rgba(${wledRgb[0]}, ${wledRgb[1]}, ${wledRgb[2]}, ${(0.20 + state.wledBri * 0.55).toFixed(2)})`
      : "rgba(0, 0, 0, 0)";

    const lgColorStr = `rgb(${lgRgb[0]}, ${lgRgb[1]}, ${lgRgb[2]})`;
    const targets = [els.card, els.stage].filter(Boolean);
    for (const el of targets) {
      el.style.setProperty("--lg-color", lgColorStr);
      el.style.setProperty("--lg-glow", lgGlow);
      el.style.setProperty("--kbd-color", `rgb(${kbdRgb[0]}, ${kbdRgb[1]}, ${kbdRgb[2]})`);
      el.style.setProperty("--kbd-glow", kbdGlow);
      el.style.setProperty("--wled-color", `rgb(${wledRgb[0]}, ${wledRgb[1]}, ${wledRgb[2]})`);
      el.style.setProperty("--wled-glow", wledGlow);
      el.style.setProperty("--scr-lg", (0.35 + (state.scrLg / 100) * 0.85).toFixed(2));
      el.style.setProperty("--scr-gb", (0.35 + (state.scrGb / 100) * 0.85).toFixed(2));
    }
    // Direct SVG updates so iOS Safari repaints stroke & drop-shadow reliably every frame
    if (els.hexRing) els.hexRing.setAttribute("stroke", lgColorStr);
    if (els.hexSvg) {
      els.hexSvg.style.filter = lgOn ? `drop-shadow(0 0 12px ${lgColorStr})` : "none";
    }

    if (els.hex) els.hex.textContent = lgHex;
    if (els.meta) {
      const modeTag = state.ambient ? "Ambient" : `Hue ${Math.round(state.hue)} deg`;
      els.meta.textContent = `${modeTag} | ${Math.round(state.bri * 100)}%`;
    }
    if (els.briVal) els.briVal.textContent = `${Math.round(state.bri * 100)}%`;
    if (els.satVal) els.satVal.textContent = `${Math.round(state.sat * 100)}%`;
    if (els.periodVal) els.periodVal.textContent = `${state.period}s`;
    if (els.kbdBriVal) els.kbdBriVal.textContent = `${Math.round(state.kbdBri * 100)}%`;
    if (els.wledBriVal) els.wledBriVal.textContent = `${Math.round(state.wledBri * 100)}%`;
    if (els.scrLgVal) els.scrLgVal.textContent = state.scrLgOn ? `${state.scrLg}%` : "Standby";
    if (els.scrGbVal) els.scrGbVal.textContent = state.scrGbOn ? `${state.scrGb}%` : "Standby";
    if (els.scrAllVal) els.scrAllVal.textContent = `${Math.round((state.scrLg + state.scrGb) / 2)}%`;
    if (els.scrLgPwr) els.scrLgPwr.classList.toggle("off", !state.scrLgOn);
    if (els.scrGbPwr) els.scrGbPwr.classList.toggle("off", !state.scrGbOn);
    if (els.scrLgBadge) {
      els.scrLgBadge.textContent = state.scrLgOn ? `LG 27GS95QE-B (${state.scrLg}%)` : "LG 27GS95QE-B (Standby)";
      els.scrLgBadge.classList.toggle("standby", !state.scrLgOn);
    }
    if (els.scrGbBadge) {
      els.scrGbBadge.textContent = state.scrGbOn ? `Gigabyte M27QA (${state.scrGb}%)` : "Gigabyte M27QA (Standby)";
      els.scrGbBadge.classList.toggle("standby", !state.scrGbOn);
    }

    if (els.rgbBody) els.rgbBody.classList.toggle("rgb-hidden", !state.rgbOpen);
    if (els.rgbToggle) els.rgbToggle.classList.toggle("collapsed", !state.rgbOpen);
    if (els.kbdControls) els.kbdControls.classList.toggle("rgb-hidden", !state.kbdPower || !state.kbdOpen);
    if (els.kbdToggle) els.kbdToggle.classList.toggle("collapsed", !state.kbdOpen);
    if (els.accBody) els.accBody.classList.toggle("rgb-hidden", !state.accOpen);
    if (els.accToggle) els.accToggle.classList.toggle("collapsed", !state.accOpen);
    if (els.accStatusDot) els.accStatusDot.classList.toggle("off", !state.wledPower);
    if (els.kbdHueBox) els.kbdHueBox.classList.toggle("rgb-hidden", !state.kbdPower || state.syncKbd || state.kbdEffect !== "solid");
    if (els.kbdEffRow) els.kbdEffRow.classList.toggle("rgb-hidden", !state.kbdPower || state.syncKbd);
    if (els.wledFadeWrap) els.wledFadeWrap.classList.toggle("rgb-hidden", !state.wledPower || state.wledSync);
    if (els.wledHueBox) els.wledHueBox.classList.toggle("rgb-hidden", !state.wledPower || state.wledSync || state.wledFade);
    if (els.lockBtn) {
      els.lockBtn.classList.toggle("locked", state.locked);
      els.lockBtn.textContent = state.locked ? "Unlock Screen" : "Simulate Lock";
    }
  }

  let lastFrame = performance.now();
  function tick(now) {
    const dt = (now - lastFrame) / 1000;
    lastFrame = now;
    if (state.fading && (state.power || (state.kbdPower && state.syncKbd)) && !(state.locked && state.autoOffLock)) {
      state.hue = (state.hue + (360 / state.period) * dt) % 360;
      if (els.hue) els.hue.value = String(Math.round(state.hue));
    } else if (state.ambient && (state.power || (state.kbdPower && state.syncKbd)) && !(state.locked && state.autoOffLock)) {
      // Simulate smooth cinema/game screen color tracking
      const t = now / 1000;
      state.hue = (195 + Math.sin(t * 0.45) * 95 + Math.cos(t * 0.21) * 65 + 360) % 360;
      state.sat = 0.65 + 0.25 * Math.sin(t * 0.33);
      if (els.hue) els.hue.value = String(Math.round(state.hue));
      if (els.sat) els.sat.value = String(Math.round(state.sat * 100));
    }
    if (state.wledPower && !state.wledSync && state.wledFade && !(state.locked && state.autoOffLock)) {
      state.wledHue = (state.wledHue + (360 / 16) * dt) % 360;
      if (els.wledHue) els.wledHue.value = String(Math.round(state.wledHue));
    }
    render(now);
    requestAnimationFrame(tick);
  }

  root.querySelectorAll(".rgb-scene-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sc = SCENES[btn.dataset.scene];
      if (!sc) return;
      Object.assign(state, sc);
      state.activeScene = btn.dataset.scene;
      syncInputsFromState();
      render();
    });
  });

  function onRange(el, fn) {
    if (!el) return;
    el.addEventListener("input", fn);
    el.addEventListener("change", fn);
  }

  if (els.power) els.power.addEventListener("change", () => { state.power = els.power.checked; state.activeScene = ""; syncSceneButtons(); render(); });
  onRange(els.hue, () => { state.hue = Number(els.hue.value); state.fading = false; state.ambient = false; state.power = true; state.activeScene = ""; syncInputsFromState(); render(); });
  onRange(els.bri, () => { state.bri = Number(els.bri.value) / 100; state.activeScene = ""; syncSceneButtons(); render(); });
  onRange(els.sat, () => { state.sat = Number(els.sat.value) / 100; state.activeScene = ""; syncSceneButtons(); render(); });
  if (els.fade) els.fade.addEventListener("change", () => {
    state.fading = els.fade.checked;
    if (state.fading) state.ambient = false;
    state.activeScene = "";
    syncInputsFromState();
    render();
  });
  if (els.ambient) els.ambient.addEventListener("change", () => {
    state.ambient = els.ambient.checked;
    if (state.ambient) { state.fading = false; state.power = true; }
    state.activeScene = "";
    syncInputsFromState();
    render();
  });
  onRange(els.period, () => { state.period = Number(els.period.value); render(); });

  root.querySelectorAll(".rgb-swatch").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.hue = Number(btn.dataset.h);
      state.sat = Number(btn.dataset.s);
      state.fading = false;
      state.ambient = false;
      state.power = true;
      state.activeScene = "";
      syncInputsFromState();
      render();
    });
  });

  if (els.kbdPower) els.kbdPower.addEventListener("change", () => { state.kbdPower = els.kbdPower.checked; render(); });
  if (els.kbdSync) els.kbdSync.addEventListener("change", () => { state.syncKbd = els.kbdSync.checked; render(); });
  onRange(els.kbdHue, () => { state.kbdHue = Number(els.kbdHue.value); state.syncKbd = false; if (els.kbdSync) els.kbdSync.checked = false; render(); });
  onRange(els.kbdBri, () => { state.kbdBri = Number(els.kbdBri.value) / 100; render(); });
  if (els.kbdEff) els.kbdEff.addEventListener("change", () => { state.kbdEffect = els.kbdEff.value; render(); });

  if (els.wledPower) els.wledPower.addEventListener("change", () => { state.wledPower = els.wledPower.checked; render(); });
  if (els.wledSync) els.wledSync.addEventListener("change", () => { state.wledSync = els.wledSync.checked; render(); });
  if (els.wledFade) els.wledFade.addEventListener("change", () => { state.wledFade = els.wledFade.checked; render(); });
  onRange(els.wledHue, () => { state.wledHue = Number(els.wledHue.value); state.wledSync = false; state.wledFade = false; syncInputsFromState(); render(); });
  onRange(els.wledBri, () => { state.wledBri = Number(els.wledBri.value) / 100; render(); });

  onRange(els.scrAll, () => {
    const v = Number(els.scrAll.value);
    state.scrLg = v;
    state.scrGb = v;
    if (els.scrLg) els.scrLg.value = String(v);
    if (els.scrGb) els.scrGb.value = String(v);
    render();
  });
  onRange(els.scrLg, () => {
    state.scrLg = Number(els.scrLg.value);
    if (els.scrAll) els.scrAll.value = String(Math.round((state.scrLg + state.scrGb) / 2));
    render();
  });
  onRange(els.scrGb, () => {
    state.scrGb = Number(els.scrGb.value);
    if (els.scrAll) els.scrAll.value = String(Math.round((state.scrLg + state.scrGb) / 2));
    render();
  });
  if (els.scrLgPwr) els.scrLgPwr.addEventListener("click", () => { state.scrLgOn = !state.scrLgOn; render(); });
  if (els.scrGbPwr) els.scrGbPwr.addEventListener("click", () => { state.scrGbOn = !state.scrGbOn; render(); });
  root.querySelectorAll("[data-collapse]").forEach((el) => {
    el.addEventListener("click", () => {
      const k = el.dataset.collapse;
      if (k === "rgb") state.rgbOpen = !state.rgbOpen;
      else if (k === "kbd") state.kbdOpen = !state.kbdOpen;
      else if (k === "acc") state.accOpen = !state.accOpen;
      render();
    });
  });
  if (els.lockAuto) els.lockAuto.addEventListener("change", () => { state.autoOffLock = els.lockAuto.checked; render(); });
  if (els.lockBtn) els.lockBtn.addEventListener("click", () => { state.locked = !state.locked; render(); });

  syncInputsFromState();
  render();
  requestAnimationFrame(tick);
})();
