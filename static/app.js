(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const state = {
    ws: null,
    wsConnected: false,
    reconnectTimer: null,
    reconnectDelay: 800,
    activePanel: "panel-media",
    metricsTimer: null,
    liveTimer: null,
    liveActive: false,
    framePending: false,
    lastFrameBlob: null,
    lastFrameUrl: "",
    screenRightClick: false,
    dragLocked: false,
    sensitivity: 1.8,
    currentPath: "",
    parentPath: "",
    roots: [],
    volTimer: null,
    toastTimer: null,
  };

  function showToast(msg, ms = 2200) {
    const el = $("toast");
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { el.hidden = true; }, ms);
  }

  function formatBytes(bytes) {
    if (!bytes) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let i = 0;
    let v = bytes;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return `${v >= 10 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
  }

  function formatRate(kbps) {
    if (kbps >= 1024) return `${(kbps / 1024).toFixed(2)} MB/s`;
    return `${kbps.toFixed(1)} KB/s`;
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      credentials: "same-origin",
      ...opts,
      headers: {
        ...(opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}),
        ...(opts.headers || {}),
      },
    });
    if (res.status === 401 && url !== "/api/login") {
      showLogin();
      throw new Error("请先登录");
    }
    const ct = res.headers.get("content-type") || "";
    if (!res.ok) {
      let detail = `请求失败 (${res.status})`;
      if (ct.includes("application/json")) {
        const j = await res.json().catch(() => ({}));
        if (j.detail) detail = j.detail;
      }
      throw new Error(detail);
    }
    if (ct.includes("application/json")) return res.json();
    return res;
  }

  if (!("closedBy" in HTMLDialogElement.prototype)) {
    const isOutside = (e, dialog) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    document.querySelectorAll('dialog[closedby="any"]').forEach((dialog) => {
      let downOut = false;
      dialog.addEventListener("pointerdown", (e) => { downOut = isOutside(e, dialog); });
      dialog.addEventListener("pointerup", (e) => { if (downOut && isOutside(e, dialog)) dialog.close(); });
    });
  }

  // Inline two-tap red confirmation for close, Alt+F4, power, process kill, and logout actions
  let armedConfirm = null;

  function clearArmedConfirm() {
    if (!armedConfirm) return;
    const { btn, timer, origNodes, origAriaLabel } = armedConfirm;
    clearTimeout(timer);
    btn.classList.remove("arm-confirm");
    btn.replaceChildren(...origNodes);
    if (origAriaLabel === null) btn.removeAttribute("aria-label");
    else btn.setAttribute("aria-label", origAriaLabel);
    armedConfirm = null;
  }

  function handleTwoTapConfirm(btn, confirmLabel, onConfirmed) {
    if (armedConfirm && armedConfirm.btn === btn) {
      if (Date.now() - armedConfirm.armedAt < 180) return;
      clearArmedConfirm();
      onConfirmed();
      return;
    }
    clearArmedConfirm();
    const origNodes = Array.from(btn.childNodes);
    const origAriaLabel = btn.getAttribute("aria-label");
    btn.classList.add("arm-confirm");
    btn.textContent = confirmLabel;
    btn.setAttribute("aria-label", `${confirmLabel}，再次点击执行`);
    const timer = setTimeout(() => {
      if (armedConfirm && armedConfirm.btn === btn) clearArmedConfirm();
    }, 3500);
    armedConfirm = { btn, timer, origNodes, origAriaLabel, armedAt: Date.now() };
  }

  const tokenDialog = $("token-dialog");

  async function loadSessions() {
    const list = $("session-list");
    list.textContent = "正在读取登录设备…";
    try {
      const { devices } = await api("/api/sessions");
      if (!tokenDialog.open) return;
      list.replaceChildren();
      for (const device of devices) {
        const row = document.createElement("div");
        row.className = "session-row";
        const label = document.createElement("div");
        label.textContent = device.device + (device.current ? " · 当前设备" : "");
        const time = document.createElement("small");
        time.textContent = new Date(device.issued * 1000).toLocaleString() + " 登录";
        label.append(time);
        row.append(label);
        if (!device.current) {
          const button = document.createElement("button");
          button.className = "btn small danger-outline";
          button.type = "button";
          button.textContent = "撤销";
          button.addEventListener("click", () => {
            handleTwoTapConfirm(button, "确认撤销", async () => {
              try {
                await api("/api/sessions/" + device.id + "/revoke", { method: "POST" });
                await loadSessions();
              } catch (err) {
                list.textContent = "撤销未确认，请重新打开设备列表。";
              }
            });
          });
          row.append(button);
        }
        list.append(row);
      }
    } catch (err) {
      list.textContent = err.message;
    }
  }

  tokenDialog.addEventListener("close", async () => {
    const val = tokenDialog.returnValue;
    tokenDialog.returnValue = "";
    const tok = $("token-dialog-input").value.trim();
    $("token-dialog-input").value = "";
    if (val !== "apply" || !tok) return;
    try {
      const r = await api("/api/login", { method: "POST", body: JSON.stringify({ token: tok }) });
      showToast("密钥验证通过，已重新连接");
      showApp(r.hostname);
    } catch (err) {
      showToast(err.message);
    }
  });

  const mkdirDialog = $("mkdir-dialog");
  mkdirDialog.addEventListener("close", async () => {
    const val = mkdirDialog.returnValue;
    mkdirDialog.returnValue = "";
    if (val !== "create") return;
    const name = $("mkdir-input").value.trim();
    $("mkdir-input").value = "";
    if (!name || !state.currentPath) return;
    try {
      await api("/api/files/mkdir", {
        method: "POST",
        body: JSON.stringify({ parent: state.currentPath, name }),
      });
      showToast("文件夹已创建");
      loadFiles(state.currentPath);
    } catch (err) {
      showToast(err.message);
    }
  });

  let sessionGeneration = 0;
  function showLogin() {
    sessionGeneration++;
    clearArmedConfirm();
    if (tokenDialog.open) tokenDialog.close();
    if (mkdirDialog.open) mkdirDialog.close();
    $("session-list").replaceChildren();
    stopLive();
    if (state.lastFrameUrl) URL.revokeObjectURL(state.lastFrameUrl);
    state.lastFrameBlob = null;
    state.lastFrameUrl = "";
    state.wsConnected = false;
    state.framePending = false;
    $("screen-img").removeAttribute("src");
    $("screen-img").hidden = true;
    $("screen-placeholder").hidden = false;
    $("screen-copy-btn").disabled = true;
    $("screen-download-btn").removeAttribute("href");
    $("screen-download-btn").classList.add("disabled-link");
    stopMetricsLoop();
    if (state.ws) { try { state.ws.close(); } catch {} state.ws = null; }
    clearTimeout(state.reconnectTimer);
    $("app-view").hidden = true;
    $("login-view").hidden = false;
  }

  function showApp(hostname) {
    sessionGeneration++;
    if (state.ws) { state.ws.close(); state.ws = null; }
    $("login-error").textContent = "";
    $("login-view").hidden = true;
    $("app-view").hidden = false;
    if (hostname) $("host-label").textContent = hostname;
    connectWS();
    loadInitialStatus();
    if (state.activePanel === "panel-system") startMetricsLoop();
  }

  function setConnStatus(status) {
    const dot = $("conn-dot");
    dot.classList.remove("online", "offline", "connecting");
    dot.classList.add(status);
    const label = status === "online" ? "已连接" : status === "connecting" ? "连接中" : "已断开";
    $("conn-text").textContent = `局域网 · ${label}`;
  }

  function connectWS() {
    if ($("app-view").hidden) return;
    clearTimeout(state.reconnectTimer);
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) return;
    setConnStatus("connecting");
    const ws = new WebSocket("wss://" + location.host + "/ws");
    state.ws = ws;

    ws.onopen = () => {
      if (state.ws !== ws) return;
      state.wsConnected = true;
      state.reconnectDelay = 800;
      setConnStatus("online");
      if (state.liveActive) requestFrameLive();
    };
    ws.onmessage = (ev) => {
      if (state.ws !== ws) return;
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "frame" && msg.data) {
          state.framePending = false;
          const bytes = Uint8Array.from(atob(msg.data), (c) => c.charCodeAt(0));
          const blob = new Blob([bytes], { type: "image/jpeg" });
          updateScreenFrame(blob);
        } else if (msg.type === "metrics" && msg.data) {
          renderMetrics(msg.data);
        } else if (msg.type === "audio" && msg.data) {
          renderMasterAudio(msg.data);
        }
      } catch {}
    };
    ws.onclose = async (ev) => {
      if (state.ws !== ws) return;
      state.wsConnected = false;
      state.framePending = false;
      let invalid = ev.code === 1008;
      if (!invalid) {
        try {
          const session = await api("/api/session", { signal: AbortSignal.timeout(3000) });
          invalid = !session.authenticated;
        } catch { /* Offline. Keep the normal reconnect path. */ }
      }
      if (state.ws !== ws) return;
      if (invalid) {
        showLogin();
        return;
      }
      setConnStatus("offline");
      if (!$("app-view").hidden) {
        state.reconnectTimer = setTimeout(connectWS, state.reconnectDelay);
        state.reconnectDelay = Math.min(8000, Math.round(state.reconnectDelay * 1.5));
      }
    };
    ws.onerror = () => { if (state.ws === ws) setConnStatus("offline"); };
  }

  function wsSend(payload) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }

  async function sendKey(key, count = 1) {
    if (!wsSend({ type: "key", key, count })) {
      try {
        await api("/api/action", { method: "POST", body: JSON.stringify({ type: "key", key, count }) });
      } catch (err) {
        showToast(err.message);
      }
    }
  }

  async function sendHotkey(keys) {
    if (!wsSend({ type: "hotkey", keys })) {
      try {
        await api("/api/action", { method: "POST", body: JSON.stringify({ type: "hotkey", keys }) });
      } catch (err) {
        showToast(err.message);
      }
    }
  }

  async function loadInitialStatus() {
    try {
      const data = await api("/api/status");
      if (data.metrics) renderMetrics(data.metrics);
      if (data.audio) renderAudio(data.audio);
      if (data.quick_apps) renderQuickApps(data.quick_apps);
      if (data.monitors) renderMonitors(data.monitors);
    } catch {}
  }

  function renderMasterAudio(audio) {
    $("master-vol-val").textContent = audio.muted ? `静音 (${audio.volume})` : `${audio.volume}`;
    $("master-vol-slider").value = audio.volume;
    $("master-mute-btn").setAttribute("aria-pressed", String(Boolean(audio.muted)));
    $("master-mute-btn").textContent = audio.muted ? "已静音" : "静音";
  }

  function renderAudio(audio) {
    renderMasterAudio(audio);
    const list = $("app-audio-list");
    list.replaceChildren();
    const apps = audio.apps || [];
    if (!apps.length) {
      const p = document.createElement("p");
      p.className = "muted small-text";
      p.textContent = "暂无正在发声的程序";
      list.appendChild(p);
      return;
    }
    for (const app of apps) {
      const row = document.createElement("div");
      row.className = "app-vol-item";

      const head = document.createElement("div");
      head.className = "app-vol-head";
      const label = document.createElement("span");
      label.textContent = `${app.name} (${app.pid})`;
      const badge = document.createElement("span");
      badge.className = "mono-badge";
      badge.textContent = app.muted ? "静音" : `${app.volume}`;
      head.append(label, badge);

      const ctrl = document.createElement("div");
      ctrl.className = "vol-row";
      const muteBtn = document.createElement("button");
      muteBtn.type = "button";
      muteBtn.className = "btn secondary small";
      muteBtn.setAttribute("aria-pressed", String(Boolean(app.muted)));
      muteBtn.textContent = app.muted ? "恢复" : "静音";
      const slider = document.createElement("input");
      slider.type = "range";
      slider.min = "0";
      slider.max = "100";
      slider.value = String(app.volume);
      slider.setAttribute("aria-label", `${app.name} 音量`);

      let appTimer = null;
      slider.addEventListener("input", () => {
        const v = Number(slider.value);
        badge.textContent = `${v}`;
        clearTimeout(appTimer);
        appTimer = setTimeout(() => {
          api(`/api/audio/app/${app.pid}`, { method: "POST", body: JSON.stringify({ level: v }) }).catch(() => {});
        }, 60);
      });
      muteBtn.addEventListener("click", async () => {
        const nextMute = muteBtn.getAttribute("aria-pressed") !== "true";
        try {
          await api(`/api/audio/app/${app.pid}`, { method: "POST", body: JSON.stringify({ muted: nextMute }) });
          muteBtn.setAttribute("aria-pressed", String(nextMute));
          muteBtn.textContent = nextMute ? "恢复" : "静音";
          badge.textContent = nextMute ? "静音" : `${slider.value}`;
        } catch (err) {
          showToast(err.message);
        }
      });

      ctrl.append(muteBtn, slider);
      row.append(head, ctrl);
      list.appendChild(row);
    }
  }

  async function refreshAudio() {
    try {
      const audio = await api("/api/audio");
      renderAudio(audio);
    } catch (err) {
      showToast(err.message);
    }
  }

  const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
  function activateTab(tab) {
    clearArmedConfirm();
    const targetId = tab.dataset.panel;
    state.activePanel = targetId;
    for (const t of tabs) {
      const selected = t === tab;
      t.setAttribute("aria-selected", String(selected));
      const panel = $(t.dataset.panel);
      if (selected) {
        panel.hidden = false;
        panel.setAttribute("tabindex", "0");
      } else {
        panel.hidden = "until-found";
        panel.removeAttribute("tabindex");
      }
    }
    if (targetId !== "panel-screen") stopLive();
    if (targetId === "panel-system") {
      startMetricsLoop();
      loadProcesses();
    } else {
      stopMetricsLoop();
    }
    if (targetId === "panel-media") refreshAudio();
    if (targetId === "panel-files" && !state.roots.length) loadRoots();
  }

  tabs.forEach((tab) => {
    tab.addEventListener("click", () => activateTab(tab));
    const panel = $(tab.dataset.panel);
    panel.addEventListener("beforematch", () => activateTab(tab));
  });

  // Trackpad: native touch-rate direct send over LAN with sub-pixel remainder + precision acceleration
  const pad = $("trackpad");
  let touchState = null;
  let pendingDx = 0;
  let pendingDy = 0;
  let pendingScrollY = 0;
  let fracX = 0;
  let fracY = 0;
  let rafId = null;

  function applyTouchAccel(rawDx, rawDy) {
    const speed = Math.hypot(rawDx, rawDy);
    const gain = state.sensitivity * (speed < 3 ? 0.75 : speed < 12 ? 1.0 : Math.min(1.85, 1.0 + (speed - 12) * 0.03));
    return [rawDx * gain, rawDy * gain];
  }

  function flushPointerQueue(force = false) {
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    if (!force && state.ws && state.ws.bufferedAmount > 4096) {
      rafId = requestAnimationFrame(() => flushPointerQueue(false));
      return;
    }
    if (pendingDx !== 0 || pendingDy !== 0) {
      fracX += pendingDx;
      fracY += pendingDy;
      pendingDx = 0;
      pendingDy = 0;
      const ix = Math.trunc(fracX);
      const iy = Math.trunc(fracY);
      if (ix !== 0 || iy !== 0) {
        fracX -= ix;
        fracY -= iy;
        wsSend({ type: "move", dx: ix, dy: iy });
      }
    }
    if (pendingScrollY !== 0) {
      const sy = Math.round(pendingScrollY);
      pendingScrollY = 0;
      if (sy !== 0) wsSend({ type: "scroll", dy: sy });
    }
  }

  function queueMove(rawDx, rawDy) {
    const [dx, dy] = applyTouchAccel(rawDx, rawDy);
    pendingDx += dx;
    pendingDy += dy;
    if (state.ws && state.ws.readyState === WebSocket.OPEN && state.ws.bufferedAmount < 1024) {
      flushPointerQueue(true);
      return;
    }
    if (rafId === null) {
      rafId = requestAnimationFrame(() => flushPointerQueue(false));
    }
  }

  function queueScroll(dy) {
    pendingScrollY += dy;
    if (rafId === null) {
      rafId = requestAnimationFrame(() => flushPointerQueue(false));
    }
  }

  pad.addEventListener("touchstart", (e) => {
    e.preventDefault();
    pad.classList.add("active");
    fracX = 0;
    fracY = 0;
    const ts = e.touches;
    if (ts.length === 1) {
      touchState = {
        mode: "one",
        startX: ts[0].clientX,
        startY: ts[0].clientY,
        lastX: ts[0].clientX,
        lastY: ts[0].clientY,
        moved: 0,
        startTime: Date.now(),
      };
    } else if (ts.length >= 2) {
      touchState = {
        mode: "two",
        lastX: (ts[0].clientX + ts[1].clientX) / 2,
        lastY: (ts[0].clientY + ts[1].clientY) / 2,
        moved: 0,
        startTime: Date.now(),
      };
    }
  }, { passive: false });

  pad.addEventListener("touchmove", (e) => {
    e.preventDefault();
    if (!touchState) return;
    const ts = e.touches;
    if (touchState.mode === "one" && ts.length === 1) {
      const rawDx = ts[0].clientX - touchState.lastX;
      const rawDy = ts[0].clientY - touchState.lastY;
      touchState.moved += Math.hypot(rawDx, rawDy) * state.sensitivity;
      touchState.lastX = ts[0].clientX;
      touchState.lastY = ts[0].clientY;
      queueMove(rawDx, rawDy);
    } else if (ts.length >= 2) {
      touchState.mode = "two";
      const midX = (ts[0].clientX + ts[1].clientX) / 2;
      const midY = (ts[0].clientY + ts[1].clientY) / 2;
      const dy = midY - touchState.lastY;
      touchState.moved += Math.hypot(midX - touchState.lastX, dy);
      touchState.lastX = midX;
      touchState.lastY = midY;
      if (Math.abs(dy) >= 1) queueScroll(dy * 6);
    }
  }, { passive: false });

  pad.addEventListener("touchend", (e) => {
    e.preventDefault();
    flushPointerQueue(true);
    if (!touchState) return;
    const elapsed = Date.now() - touchState.startTime;
    if (e.touches.length === 0) {
      pad.classList.remove("active");
      if (touchState.moved < 10 && elapsed < 260) {
        if (touchState.mode === "two") wsSend({ type: "click", button: "right", action: "click" });
        else wsSend({ type: "click", button: "left", action: "click" });
      }
      touchState = null;
    }
  }, { passive: false });

  let mouseDownPad = false;
  let lastMouse = null;
  let mouseMoved = 0;
  pad.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "touch") return;
    mouseDownPad = true;
    fracX = 0;
    fracY = 0;
    lastMouse = { x: e.clientX, y: e.clientY };
    mouseMoved = 0;
    pad.classList.add("active");
    pad.setPointerCapture(e.pointerId);
  });
  pad.addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch" || !mouseDownPad || !lastMouse) return;
    const rawDx = e.clientX - lastMouse.x;
    const rawDy = e.clientY - lastMouse.y;
    mouseMoved += Math.hypot(rawDx, rawDy) * state.sensitivity;
    lastMouse = { x: e.clientX, y: e.clientY };
    queueMove(rawDx, rawDy);
  });
  pad.addEventListener("pointerup", (e) => {
    if (e.pointerType === "touch" || !mouseDownPad) return;
    flushPointerQueue(true);
    mouseDownPad = false;
    pad.classList.remove("active");
    if (mouseMoved < 6) wsSend({ type: "click", button: "left", action: "click" });
  });

  $("sens-slider").addEventListener("input", (e) => { state.sensitivity = Number(e.target.value); });
  $("btn-left-click").addEventListener("click", () => wsSend({ type: "click", button: "left", action: "click" }));
  $("btn-right-click").addEventListener("click", () => wsSend({ type: "click", button: "right", action: "click" }));
  $("btn-drag-lock").addEventListener("click", () => {
    state.dragLocked = !state.dragLocked;
    $("btn-drag-lock").setAttribute("aria-pressed", String(state.dragLocked));
    $("btn-drag-lock").textContent = state.dragLocked ? "拖拽中" : "拖拽锁";
    wsSend({ type: "click", button: "left", action: state.dragLocked ? "down" : "up" });
  });

  async function sendRemoteText(pressEnter) {
    const input = $("remote-text");
    const text = input.value;
    if (!text) return;
    const preserve = $("preserve-clip").checked;
    const sent = wsSend({ type: "text", text, enter: pressEnter, preserve_clipboard: preserve });
    if (!sent) {
      try {
        await api("/api/action", {
          method: "POST",
          body: JSON.stringify({ type: "text", text, enter: pressEnter, preserve_clipboard: preserve }),
        });
      } catch (err) {
        showToast(err.message);
        return;
      }
    }
    input.value = "";
    showToast(pressEnter ? "已发送并回车" : "已发送文本");
  }
  $("send-text-btn").addEventListener("click", () => sendRemoteText(false));
  $("send-text-enter-btn").addEventListener("click", () => sendRemoteText(true));
  let remoteTextLastCompEnd = null;
  $("remote-text").addEventListener("compositionend", (e) => {
    remoteTextLastCompEnd = e.timeStamp;
  });
  $("remote-text").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      if (e.isComposing || e.keyCode === 229) return;
      if (remoteTextLastCompEnd !== null && Math.abs(e.timeStamp - remoteTextLastCompEnd) < 50) return;
      sendRemoteText(true);
    }
  });

  // Real-time typing: instant English/symbols, Chinese synced upon candidate commit
  const LIVE_SENTINEL = "\u200B";
  const LIVE_MAX_CHARS = 36;
  const LIVE_KEEP_CHARS = 18;
  const liveInput = $("live-text");
  const liveWrap = $("live-input-wrap");
  const liveStatus = $("live-status");

  let liveCommitted = "";
  let liveComposing = false;
  let liveLastCompEnd = null;
  let liveSyncTimer = null;

  function setLiveStatus(text, active = false) {
    liveStatus.textContent = text;
    liveStatus.classList.toggle("active", active);
  }

  function updateLiveEmptyUI() {
    const rawNoSentinel = liveInput.value.replace(/\u200B/g, "");
    const empty = !liveComposing && rawNoSentinel.length === 0;
    liveWrap.classList.toggle("is-empty", empty);
  }

  function sendLiveEdit(backspaces, text, enter = false) {
    if (backspaces <= 0 && !text && !enter) return;
    const payload = { type: "live_edit", backspaces, text, enter };
    if (!wsSend(payload)) {
      api("/api/action", { method: "POST", body: JSON.stringify(payload) }).catch((err) => showToast(err.message));
    }
  }

  function snapLiveCaretToEnd() {
    if (liveComposing) return;
    const len = liveInput.value.length;
    try {
      if (liveInput.selectionStart !== len || liveInput.selectionEnd !== len) {
        liveInput.setSelectionRange(len, len);
      }
    } catch {}
  }

  function resetLiveLocalBox(keepFocus = false) {
    liveCommitted = "";
    liveComposing = false;
    liveInput.value = (document.activeElement === liveInput || keepFocus) ? LIVE_SENTINEL : "";
    updateLiveEmptyUI();
    if (keepFocus) {
      liveInput.focus();
      snapLiveCaretToEnd();
      requestAnimationFrame(snapLiveCaretToEnd);
      setLiveStatus("已清空预览 · 实时同步中", true);
    } else {
      setLiveStatus("英文直出 · 中文选字上屏", false);
    }
  }

  function syncLiveInput(fromCompositionEnd = false) {
    if (liveComposing) {
      updateLiveEmptyUI();
      return;
    }
    const raw = liveInput.value;
    const hasSentinel = raw.includes(LIVE_SENTINEL);
    const current = raw.replace(/\u200B/g, "");

    if (!hasSentinel && current === "" && liveCommitted === "") {
      if (!fromCompositionEnd) {
        sendLiveEdit(1, "", false);
        setLiveStatus("已退格", true);
      }
      if (document.activeElement === liveInput) {
        liveInput.value = LIVE_SENTINEL;
        snapLiveCaretToEnd();
      }
      updateLiveEmptyUI();
      return;
    }

    if (current !== liveCommitted) {
      const oldChars = Array.from(liveCommitted);
      const newChars = Array.from(current);
      let prefix = 0;
      const limit = Math.min(oldChars.length, newChars.length);
      while (prefix < limit && oldChars[prefix] === newChars[prefix]) {
        prefix += 1;
      }
      const backspaces = oldChars.length - prefix;
      const inserted = newChars.slice(prefix).join("");
      liveCommitted = current;
      sendLiveEdit(backspaces, inserted, false);

      if (newChars.length > LIVE_MAX_CHARS) {
        const trimmed = newChars.slice(-LIVE_KEEP_CHARS).join("");
        liveCommitted = trimmed;
        liveInput.value = LIVE_SENTINEL + trimmed;
        snapLiveCaretToEnd();
      } else if (!raw.startsWith(LIVE_SENTINEL) && document.activeElement === liveInput) {
        liveInput.value = LIVE_SENTINEL + current;
        snapLiveCaretToEnd();
      }

      if (inserted) {
        setLiveStatus("已同步", true);
      } else if (backspaces > 0) {
        setLiveStatus("已退格", true);
      }
      clearTimeout(liveSyncTimer);
      liveSyncTimer = setTimeout(() => {
        if (document.activeElement === liveInput && !liveComposing) {
          setLiveStatus("实时同步中", true);
        }
      }, 900);
    } else if (!raw.startsWith(LIVE_SENTINEL) && document.activeElement === liveInput) {
      liveInput.value = LIVE_SENTINEL + current;
      snapLiveCaretToEnd();
    }

    updateLiveEmptyUI();
  }

  liveInput.addEventListener("focus", () => {
    if (!liveInput.value.startsWith(LIVE_SENTINEL)) {
      liveInput.value = LIVE_SENTINEL + liveCommitted;
    }
    snapLiveCaretToEnd();
    requestAnimationFrame(snapLiveCaretToEnd);
    updateLiveEmptyUI();
    setLiveStatus("实时同步中", true);
  });

  liveInput.addEventListener("blur", () => {
    if (liveComposing) {
      liveComposing = false;
      syncLiveInput(true);
    }
    if (liveCommitted === "") {
      liveInput.value = "";
    }
    updateLiveEmptyUI();
    setLiveStatus("英文直出 · 中文选字上屏", false);
  });

  liveInput.addEventListener("compositionstart", () => {
    liveComposing = true;
    updateLiveEmptyUI();
    setLiveStatus("选字中...", true);
  });

  liveInput.addEventListener("compositionend", (e) => {
    liveComposing = false;
    liveLastCompEnd = e.timeStamp;
    syncLiveInput(true);
    queueMicrotask(() => syncLiveInput(true));
  });

  liveInput.addEventListener("beforeinput", (e) => {
    if (liveComposing || e.isComposing) return;
    if (
      e.inputType === "deleteContentBackward" &&
      liveInput.selectionStart === 0 &&
      liveInput.selectionEnd === 0 &&
      liveInput.value.startsWith(LIVE_SENTINEL)
    ) {
      e.preventDefault();
      sendLiveEdit(1, "", false);
      snapLiveCaretToEnd();
      setLiveStatus("已退格", true);
    }
  });

  liveInput.addEventListener("input", (e) => {
    if (liveComposing || e.isComposing) {
      updateLiveEmptyUI();
      return;
    }
    syncLiveInput(false);
  });

  liveInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      if (liveComposing || e.isComposing || e.keyCode === 229) return;
      if (liveLastCompEnd !== null && Math.abs(e.timeStamp - liveLastCompEnd) < 50) return;
      syncLiveInput(false);
      sendLiveEdit(0, "", true);
      liveCommitted = "";
      liveInput.value = LIVE_SENTINEL;
      snapLiveCaretToEnd();
      updateLiveEmptyUI();
      setLiveStatus("已发送回车", true);
      return;
    }
    if (e.key === "Tab" && !liveComposing && !e.isComposing) {
      e.preventDefault();
      syncLiveInput(false);
      sendKey("tab", 1);
      setLiveStatus("已发送 Tab", true);
      return;
    }
    if (e.key === "Backspace" && !liveComposing && !e.isComposing) {
      if (liveInput.selectionStart === 0 && liveInput.selectionEnd === 0 && liveInput.value.startsWith(LIVE_SENTINEL)) {
        e.preventDefault();
        sendLiveEdit(1, "", false);
        snapLiveCaretToEnd();
        setLiveStatus("已退格", true);
      }
    }
  });

  $("live-clear-btn").addEventListener("click", () => resetLiveLocalBox(true));

  function renderMonitors(monitors) {
    const sel = $("monitor-select");
    sel.replaceChildren();
    for (const m of monitors) {
      const opt = document.createElement("option");
      opt.value = String(m.index);
      opt.textContent = m.label;
      sel.appendChild(opt);
    }
  }

  function makeStamp() {
    const d = new Date();
    const pad2 = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}-${pad2(d.getHours())}${pad2(d.getMinutes())}${pad2(d.getSeconds())}`;
  }

  function updateScreenFrame(blob) {
    const img = $("screen-img");
    const prevUrl = state.lastFrameUrl;
    const url = URL.createObjectURL(blob);
    state.lastFrameBlob = blob;
    state.lastFrameUrl = url;
    img.src = url;
    img.hidden = false;
    $("screen-placeholder").hidden = true;
    const dl = $("screen-download-btn");
    dl.href = url;
    dl.download = `pc-screen-${makeStamp()}.jpg`;
    dl.removeAttribute("aria-disabled");
    dl.classList.remove("disabled-link");
    $("screen-copy-btn").disabled = false;
    if (prevUrl) URL.revokeObjectURL(prevUrl);
  }

  async function jpegBlobToPngBlob(jpegBlob) {
    const bmp = await createImageBitmap(jpegBlob);
    const canvas = document.createElement("canvas");
    canvas.width = bmp.width;
    canvas.height = bmp.height;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(bmp, 0, 0);
    if (bmp.close) bmp.close();
    return new Promise((resolve, reject) => {
      canvas.toBlob((png) => (png ? resolve(png) : reject(new Error("PNG 转换失败"))), "image/png");
    });
  }

  async function copyPngPromiseToClipboard(pngPromise, silentFail = false) {
    if (!window.isSecureContext || !navigator.clipboard || typeof ClipboardItem === "undefined") {
      if (!silentFail) {
        showToast("浏览器无法直接写入剪贴板，请点下载或长按画面拷贝", 3400);
      }
      return false;
    }
    try {
      await navigator.clipboard.write([new ClipboardItem({ "image/png": pngPromise })]);
      return true;
    } catch {
      if (!silentFail) showToast("剪贴板写入被阻止，请长按画面拷贝或点下载", 3000);
      return false;
    }
  }

  function fetchFrameBlob() {
    const generation = sessionGeneration;
    const monitor = Number($("monitor-select").value || 1);
    const quality = Number($("screen-q").value || 55);
    return fetch(`/api/screenshot?monitor=${monitor}&width=1080&quality=${quality}`, {
      credentials: "same-origin",
      cache: "no-store",
    }).then((r) => {
      if (r.status === 401) { showLogin(); throw new Error("未登录"); }
      if (!r.ok) throw new Error("抓屏失败");
      return r.blob();
    }).then((blob) => {
      if (sessionGeneration !== generation) throw new Error("登录状态已变更");
      return blob;
    });
  }

  function requestFrameLive() {
    if (state.framePending) return;
    const monitor = Number($("monitor-select").value || 1);
    const quality = Number($("screen-q").value || 55);
    if (wsSend({ type: "screenshot", monitor, width: 960, quality })) {
      state.framePending = true;
      setTimeout(() => { state.framePending = false; }, 3500);
    } else {
      fetchFrameBlob().then(updateScreenFrame).catch(() => showToast("抓屏失败"));
    }
  }

  async function captureOnceAndAutoCopy() {
    const blobPromise = fetchFrameBlob().then((blob) => {
      updateScreenFrame(blob);
      return blob;
    });
    const pngPromise = blobPromise.then(jpegBlobToPngBlob);
    const copied = await copyPngPromiseToClipboard(pngPromise, true);
    try {
      await blobPromise;
      if (copied) showToast("已抓帧并复制到剪贴板");
      else showToast("已抓帧，可点下载或长按图片拷贝", 2800);
    } catch {
      showToast("抓屏失败");
    }
  }

  function startLive() {
    stopLive();
    state.liveActive = true;
    $("screen-live-btn").setAttribute("aria-pressed", "true");
    $("screen-live-btn").textContent = "停止实时";
    const fps = Number($("screen-fps").value || 2);
    requestFrameLive();
    state.liveTimer = setInterval(requestFrameLive, Math.round(1000 / fps));
  }

  function stopLive() {
    state.liveActive = false;
    clearInterval(state.liveTimer);
    state.liveTimer = null;
    $("screen-live-btn").setAttribute("aria-pressed", "false");
    $("screen-live-btn").textContent = "开始实时";
  }

  $("screen-once-btn").addEventListener("click", captureOnceAndAutoCopy);
  $("screen-copy-btn").addEventListener("click", async () => {
    if (!state.lastFrameBlob) return;
    const ok = await copyPngPromiseToClipboard(jpegBlobToPngBlob(state.lastFrameBlob), false);
    if (ok) showToast("已复制到剪贴板");
  });
  $("screen-live-btn").addEventListener("click", () => (state.liveActive ? stopLive() : startLive()));
  $("screen-fps").addEventListener("input", (e) => {
    $("screen-fps-val").textContent = e.target.value;
    if (state.liveActive) startLive();
  });
  $("screen-q").addEventListener("input", (e) => { $("screen-q-val").textContent = e.target.value; });
  $("screen-rclick-btn").addEventListener("click", () => {
    state.screenRightClick = !state.screenRightClick;
    $("screen-rclick-btn").setAttribute("aria-pressed", String(state.screenRightClick));
    $("screen-rclick-btn").textContent = state.screenRightClick ? "点击:右键" : "点击:左键";
  });
  $("screen-img").addEventListener("click", (e) => {
    const img = e.currentTarget;
    const rect = img.getBoundingClientRect();
    const nx = (e.clientX - rect.left) / rect.width;
    const ny = (e.clientY - rect.top) / rect.height;
    const monitor = Number($("monitor-select").value || 1);
    const button = state.screenRightClick ? "right" : "left";
    wsSend({ type: "screen_click", monitor, x: nx, y: ny, button, action: "click" });
    setTimeout(requestFrameLive, 180);
  });

  function renderMetrics(m) {
    $("host-label").textContent = m.hostname || "PC";
    $("m-cpu").textContent = `${m.cpu_percent}%`;
    $("p-cpu").value = m.cpu_percent;
    $("m-ram").textContent = `${m.ram_percent}%`;
    $("p-ram").value = m.ram_percent;
    $("m-ram-sub").textContent = `${m.ram_used_gb} / ${m.ram_total_gb} GB`;
    $("m-up").textContent = formatRate(m.net_up_kbps || 0);
    $("m-down").textContent = formatRate(m.net_down_kbps || 0);
    $("uptime-label").textContent = `已运行 ${m.uptime_hours} 小时`;

    const disks = $("disk-list");
    disks.replaceChildren();
    for (const d of m.disks || []) {
      const row = document.createElement("div");
      row.className = "disk-row";
      const head = document.createElement("div");
      head.className = "row-between tiny-text";
      const name = document.createElement("span");
      name.textContent = d.mount;
      const free = document.createElement("span");
      free.className = "muted";
      free.textContent = `剩余 ${d.free_gb} / ${d.total_gb} GB (${d.percent}%)`;
      head.append(name, free);
      const prog = document.createElement("progress");
      prog.max = 100;
      prog.value = d.percent;
      row.append(head, prog);
      disks.appendChild(row);
    }
  }

  function startMetricsLoop() {
    stopMetricsLoop();
    state.metricsTimer = setInterval(() => wsSend({ type: "metrics" }), 2000);
  }
  function stopMetricsLoop() {
    clearInterval(state.metricsTimer);
    state.metricsTimer = null;
  }

  function renderQuickApps(apps) {
    const box = $("quick-apps");
    box.replaceChildren();
    for (const a of apps) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn secondary";
      btn.textContent = a.label;
      btn.addEventListener("click", async () => {
        try {
          const r = await api("/api/launch", { method: "POST", body: JSON.stringify({ id: a.id }) });
          showToast(r.message || "已启动");
        } catch (err) {
          showToast(err.message);
        }
      });
      box.appendChild(btn);
    }
  }

  async function loadProcesses() {
    clearArmedConfirm();
    const q = encodeURIComponent($("proc-search").value.trim());
    const sort = encodeURIComponent($("proc-sort").value);
    try {
      const data = await api(`/api/processes?search=${q}&sort=${sort}&limit=60`);
      if (data.metrics) renderMetrics(data.metrics);
      const list = $("proc-list");
      list.replaceChildren();
      for (const p of data.processes || []) {
        const row = document.createElement("div");
        row.className = "proc-item";
        const meta = document.createElement("div");
        meta.className = "item-meta";
        const name = document.createElement("span");
        name.className = "item-name";
        name.textContent = p.name;
        const sub = document.createElement("span");
        sub.className = "item-sub";
        sub.textContent = `PID ${p.pid} | 内存 ${p.mem_mb} MB | CPU ${p.cpu}%`;
        meta.append(name, sub);

        const killBtn = document.createElement("button");
        killBtn.type = "button";
        killBtn.className = "btn danger-outline small";
        killBtn.textContent = p.protected ? "受保护" : "结束";
        killBtn.disabled = Boolean(p.protected);
        killBtn.addEventListener("click", () => {
          handleTwoTapConfirm(killBtn, "确认结束", async () => {
            try {
              await api(`/api/processes/${p.pid}/kill`, { method: "POST" });
              showToast(`已结束 ${p.name}`);
              setTimeout(loadProcesses, 400);
            } catch (err) {
              showToast(err.message);
            }
          });
        });
        row.append(meta, killBtn);
        list.appendChild(row);
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  $("refresh-proc-btn").addEventListener("click", loadProcesses);
  $("proc-sort").addEventListener("change", loadProcesses);
  let procSearchTimer = null;
  $("proc-search").addEventListener("input", () => {
    clearTimeout(procSearchTimer);
    procSearchTimer = setTimeout(loadProcesses, 250);
  });

  async function loadRoots() {
    try {
      const data = await api("/api/files/roots");
      state.roots = data.roots || [];
      const box = $("file-roots");
      box.replaceChildren();
      for (const r of state.roots) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn secondary small";
        btn.textContent = r.label;
        btn.addEventListener("click", () => loadFiles(r.path));
        box.appendChild(btn);
      }
      if (state.roots.length && !state.currentPath) loadFiles(state.roots[0].path);
    } catch (err) {
      showToast(err.message);
    }
  }

  async function loadFiles(path) {
    try {
      const data = await api(`/api/files?path=${encodeURIComponent(path)}`);
      state.currentPath = data.path;
      state.parentPath = data.parent || "";
      $("file-current-path").textContent = data.path;
      $("file-up-btn").disabled = !state.parentPath;

      const list = $("file-list");
      list.replaceChildren();
      const entries = data.entries || [];
      if (!entries.length) {
        const p = document.createElement("p");
        p.className = "muted small-text";
        p.textContent = "目录为空";
        list.appendChild(p);
        return;
      }
      for (const item of entries) {
        const row = document.createElement("div");
        row.className = "file-item";
        const meta = document.createElement("div");
        meta.className = "item-meta";
        const name = document.createElement("span");
        name.className = "item-name";
        name.textContent = item.is_dir ? `[目录] ${item.name}` : item.name;
        const sub = document.createElement("span");
        sub.className = "item-sub";
        sub.textContent = item.is_dir ? item.mtime : `${formatBytes(item.size)} | ${item.mtime}`;
        meta.append(name, sub);

        const acts = document.createElement("div");
        acts.className = "btn-group";
        if (item.is_dir) {
          const openBtn = document.createElement("button");
          openBtn.type = "button";
          openBtn.className = "btn secondary small";
          openBtn.textContent = "打开";
          openBtn.addEventListener("click", () => loadFiles(item.path));
          acts.appendChild(openBtn);
        } else {
          const dl = document.createElement("a");
          dl.className = "btn secondary small";
          dl.href = `/api/files/download?path=${encodeURIComponent(item.path)}`;
          dl.textContent = "下载";
          acts.appendChild(dl);
        }
        row.append(meta, acts);
        list.appendChild(row);
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  $("file-up-btn").addEventListener("click", () => { if (state.parentPath) loadFiles(state.parentPath); });
  $("file-mkdir-btn").addEventListener("click", () => { if (state.currentPath) mkdirDialog.showModal(); });
  $("file-upload-input").addEventListener("change", async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file || !state.currentPath) return;
    const fd = new FormData();
    fd.append("directory", state.currentPath);
    fd.append("file", file);
    showToast(`正在上传 ${file.name}...`, 10000);
    try {
      const r = await api("/api/files/upload", { method: "POST", body: fd });
      showToast(`已上传 ${r.name}`);
      loadFiles(state.currentPath);
    } catch (err) {
      showToast(err.message);
    }
  });

  document.addEventListener("click", async (e) => {
    if (armedConfirm) {
      const path = typeof e.composedPath === "function" ? e.composedPath() : [];
      if (!path.includes(armedConfirm.btn) && !armedConfirm.btn.contains(e.target)) {
        clearArmedConfirm();
      }
    }
    const keyBtn = e.target.closest("[data-key]");
    if (keyBtn) { sendKey(keyBtn.dataset.key, Number(keyBtn.dataset.count || 1)); return; }
    const hkBtn = e.target.closest("[data-hotkey]");
    if (hkBtn) {
      const keys = hkBtn.dataset.hotkey.split(",");
      if (hkBtn.dataset.confirmText) {
        handleTwoTapConfirm(hkBtn, hkBtn.dataset.confirmText, () => {
          sendHotkey(keys);
        });
      } else {
        sendHotkey(keys);
      }
      return;
    }
    const volBtn = e.target.closest("[data-vol-step]");
    if (volBtn) {
      const cur = Number($("master-vol-slider").value || 0);
      const next = Math.max(0, Math.min(100, cur + Number(volBtn.dataset.volStep)));
      $("master-vol-slider").value = String(next);
      $("master-vol-val").textContent = `${next}`;
      if (!wsSend({ type: "master_vol", level: next })) {
        api("/api/audio/master", { method: "POST", body: JSON.stringify({ level: next }) }).catch(() => {});
      }
      return;
    }
    const pwrBtn = e.target.closest("[data-power]");
    if (pwrBtn) {
      const act = pwrBtn.dataset.power;
      const confirmText = pwrBtn.dataset.confirmText || "确认执行";
      handleTwoTapConfirm(pwrBtn, confirmText, async () => {
        try {
          const r = await api("/api/power", { method: "POST", body: JSON.stringify({ action: act }) });
          showToast(r.message || "指令已发送");
        } catch (err) {
          showToast(err.message);
        }
      });
    }
  });

  $("master-vol-slider").addEventListener("input", (e) => {
    const v = Number(e.target.value);
    $("master-vol-val").textContent = `${v}`;
    clearTimeout(state.volTimer);
    state.volTimer = setTimeout(() => {
      if (!wsSend({ type: "master_vol", level: v })) {
        api("/api/audio/master", { method: "POST", body: JSON.stringify({ level: v }) }).catch(() => {});
      }
    }, 45);
  });

  $("master-mute-btn").addEventListener("click", () => {
    if (!wsSend({ type: "master_mute" })) {
      api("/api/audio/mute", { method: "POST", body: JSON.stringify({}) })
        .then(renderMasterAudio)
        .catch(() => {});
    }
  });

  $("refresh-audio-btn").addEventListener("click", refreshAudio);
  $("abort-shutdown-btn").addEventListener("click", async () => {
    try {
      const r = await api("/api/power", { method: "POST", body: JSON.stringify({ action: "abort_shutdown" }) });
      showToast(r.message || "已发送");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("top-lock-btn").addEventListener("click", (e) => {
    const btn = e.currentTarget;
    handleTwoTapConfirm(btn, "确认锁屏", async () => {
      try {
        await api("/api/power", { method: "POST", body: JSON.stringify({ action: "lock" }) });
        showToast("已锁屏");
      } catch (err) {
        showToast(err.message);
      }
    });
  });

  $("top-token-btn").addEventListener("click", () => {
    clearArmedConfirm();
    tokenDialog.showModal();
    loadSessions();
  });
  $("top-logout-btn").addEventListener("click", (e) => {
    const btn = e.currentTarget;
    handleTwoTapConfirm(btn, "确认退出", async () => {
      try {
        await api("/api/logout", { method: "POST" });
        showLogin();
      } catch {
        showToast("未确认退出，请检查网络后重试");
      }
    });
  });

  async function doLogin(credentials) {
    $("login-error").textContent = "";
    try {
      const r = await api("/api/login", { method: "POST", body: JSON.stringify(credentials) });
      showApp(r.hostname);
    } catch (err) {
      $("login-error").textContent = err.message;
      showLogin();
    }
  }

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const token = $("token-input").value.trim();
    if (!token) return;
    $("token-input").value = "";
    await doLogin({ token });
  });

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  (async () => {
    // A fragment is never part of the page request. Clear it before redemption.
    const pair = new URLSearchParams(location.hash.slice(1)).get("pair");
    if (location.hash || location.search) history.replaceState(null, "", location.pathname);
    if (location.protocol !== "https:") {
      $("login-view").hidden = false;
      $("login-form").hidden = true;
      $("login-error").textContent = "请使用电脑端生成的 HTTPS 地址。";
      return;
    }
    if (pair) {
      await doLogin({ pair });
      return;
    }
    try {
      const s = await fetch("/api/session", { credentials: "same-origin" }).then((r) => r.json());
      if (s.authenticated) showApp(s.hostname);
      else showLogin();
    } catch {
      showLogin();
    }
  })();
})();
