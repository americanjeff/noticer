(() => {
  "use strict";

  const pad2 = (value) => String(value).padStart(2, "0");

  function formatTimestamp(date) {
    return (
      `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}` +
      ` ${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`
    );
  }

  const liveVideo = document.getElementById("live-video");
  const liveTimestamp = document.getElementById("live-timestamp");
  let liveStatusOk = Boolean(liveTimestamp && !liveTimestamp.hidden);

  function reloadLiveVideo() {
    if (liveVideo) {
      liveVideo.src = `/stream?t=${Date.now()}`;
    }
  }
  let liveFrameSequence = -1;
  let liveFrameTimestamp = null;

  function updateLiveTimestampVisibility() {
    if (liveTimestamp) {
      liveTimestamp.hidden = !(liveStatusOk && liveFrameTimestamp !== null);
    }
  }

  function renderLiveTimestamp() {
    if (liveTimestamp && liveFrameTimestamp !== null) {
      liveTimestamp.textContent = formatTimestamp(
        new Date(liveFrameTimestamp * 1000),
      );
    }
  }

  async function pollLiveFrame() {
    try {
      const response = await fetch("/api/live-frame", { cache: "no-store" });
      if (!response.ok) {
        return;
      }
      const data = await response.json();
      if (
        typeof data.sequence !== "number" ||
        data.sequence === liveFrameSequence
      ) {
        return;
      }
      liveFrameSequence = data.sequence;
      if (
        typeof data.timestamp === "number" &&
        Number.isFinite(data.timestamp)
      ) {
        liveFrameTimestamp = data.timestamp;
        renderLiveTimestamp();
      } else {
        liveFrameTimestamp = null;
      }
      updateLiveTimestampVisibility();
    } catch (_error) {
      // Keep the last frame timestamp when polling fails.
    } finally {
      setTimeout(pollLiveFrame, 250);
    }
  }

  if (liveTimestamp) {
    updateLiveTimestampVisibility();
    pollLiveFrame();
  }

  // Back links prefer the browser's own previous page and fall back to href.
  document.querySelectorAll("[data-back]").forEach((link) => {
    link.addEventListener("click", (event) => {
      try {
        if (
          document.referrer &&
          new URL(document.referrer).origin === location.origin &&
          history.length > 1
        ) {
          event.preventDefault();
          history.back();
        }
      } catch (_error) {
        // Keep the default link behavior.
      }
    });
  });

  const shell = document.getElementById("live-shell");
  const paneToggle = document.getElementById("pane-toggle");
  const paneClose = document.getElementById("pane-close");
  const scrim = document.getElementById("scrim");

  function setPane(open, updateUrl = true) {
    if (!shell) {
      return;
    }
    shell.classList.toggle("pane-open", open);
    if (paneToggle) {
      const label = open ? "Hide clips" : "Show clips";
      paneToggle.setAttribute("aria-expanded", String(open));
      paneToggle.setAttribute("aria-label", label);
      paneToggle.title = label;
    }
    if (updateUrl) {
      const url = new URL(window.location.href);
      if (open) {
        url.searchParams.set("clips", "1");
      } else {
        url.searchParams.delete("clips");
      }
      history.replaceState(history.state, "", url);
    }
  }

  if (paneToggle && shell) {
    paneToggle.addEventListener("click", () => {
      setPane(!shell.classList.contains("pane-open"));
    });
  }
  [paneClose, scrim].forEach((element) => {
    if (element) {
      element.addEventListener("click", () => {
        setPane(false);
        if (paneToggle) {
          paneToggle.focus();
        }
      });
    }
  });
  document.addEventListener("keydown", (event) => {
    if (
      event.key === "Escape" &&
      shell &&
      shell.classList.contains("pane-open")
    ) {
      setPane(false);
      if (paneToggle) {
        paneToggle.focus();
      }
    }
  });

  const list = document.querySelector("[data-view]");
  const statusChip = document.getElementById("status-chip");
  const statusText = document.getElementById("status-text");
  const recChip = document.getElementById("rec-chip");
  const stageOverlay = document.getElementById("stage-overlay");
  const stageMessage = document.getElementById("stage-message");
  const stageError = document.getElementById("stage-error");
  const recordToggle = document.getElementById("record-toggle");
  const snapshotButton = document.getElementById("snapshot-button");
  const clipCount = document.getElementById("clip-count");
  const emptyMessage =
    document.getElementById("recent-empty") ||
    document.getElementById("clip-empty");

  function applyStatus(status) {
    if (statusChip) {
      statusChip.dataset.state = status.ok
        ? "ok"
        : status.error
          ? "error"
          : "pending";
    }
    if (statusText) {
      statusText.textContent = status.ok
        ? "Live"
        : status.error
          ? "Offline"
          : "Starting";
    }
    if (recChip) {
      recChip.hidden = !status.recording;
    }
    if (recordToggle) {
      const recording = Boolean(status.recording);
      const label = recording ? "Stop recording" : "Start recording";
      recordToggle.classList.toggle("is-recording", recording);
      recordToggle.setAttribute("aria-pressed", String(recording));
      recordToggle.setAttribute("aria-label", label);
      recordToggle.title = label;
      recordToggle.disabled = !status.ok;
    }
    if (snapshotButton) {
      snapshotButton.disabled = !status.ok;
    }
    if (liveTimestamp) {
      liveStatusOk = Boolean(status.ok);
      updateLiveTimestampVisibility();
    }
    if (stageOverlay) {
      stageOverlay.hidden = Boolean(status.ok);
      if (!status.ok) {
        if (stageMessage) {
          stageMessage.textContent = status.error
            ? "Camera unavailable — retrying"
            : "Starting camera…";
        }
        if (stageError) {
          stageError.textContent = status.error || "";
          stageError.hidden = !status.error;
        }
      }
    }
  }

  if (recordToggle) {
    recordToggle.addEventListener("click", async () => {
      const recording = recordToggle.classList.contains("is-recording");
      recordToggle.disabled = true;
      try {
        const response = await fetch("/api/record", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ recording: !recording }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(data.error || `HTTP ${response.status}`);
        }
        applyStatus(data);
      } catch (_error) {
        // Leave the button state unchanged; the next status event corrects it.
      } finally {
        recordToggle.disabled = !liveStatusOk;
      }
    });
  }

  function snapshotFilename(date) {
    return (
      `noticer-${date.getFullYear()}${pad2(date.getMonth() + 1)}${pad2(date.getDate())}` +
      `-${pad2(date.getHours())}${pad2(date.getMinutes())}${pad2(date.getSeconds())}.jpg`
    );
  }

  if (snapshotButton) {
    snapshotButton.addEventListener("click", async () => {
      snapshotButton.disabled = true;
      try {
        const response = await fetch(`/snapshot?t=${Date.now()}`, {
          cache: "no-store",
        });
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        const blob = await response.blob();
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = snapshotFilename(new Date());
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (_error) {
        // No frame available; the next status event corrects the button state.
      } finally {
        snapshotButton.disabled = !liveStatusOk;
      }
    });
  }

  function applyCount(count) {
    if (clipCount) {
      clipCount.textContent = String(count);
    }
    if (emptyMessage && list) {
      emptyMessage.hidden = list.children.length > 0;
    }
  }

  function findItem(stem) {
    if (!list) {
      return null;
    }
    return Array.from(list.children).find(
      (element) => element.dataset.clip === stem,
    ) || null;
  }

  function addClip(payload) {
    if (!list) {
      return;
    }
    const existing = findItem(payload.stem);
    if (existing) {
      existing.remove();
    }
    list.insertAdjacentHTML("afterbegin", payload.html);
    const first = list.firstElementChild;
    if (first) {
      first.classList.add("is-new");
      first.addEventListener(
        "animationend",
        () => first.classList.remove("is-new"),
        { once: true },
      );
    }
    const limit = Number(list.dataset.limit || 0);
    if (limit > 0) {
      while (list.children.length > limit) {
        list.lastElementChild.remove();
      }
    }
  }

  function removeClip(stem) {
    const existing = findItem(stem);
    if (existing) {
      existing.remove();
    }
  }

  if (list) {
    const view = list.dataset.view || "recent";
    const source = new EventSource(
      `/events?view=${encodeURIComponent(view)}`,
    );
    let sourceWasConnected = false;
    source.addEventListener("open", () => {
      // A reconnect means the server restarted or the connection dropped;
      // the image stream from the old connection is dead, so restart it.
      if (sourceWasConnected) {
        reloadLiveVideo();
      }
      sourceWasConnected = true;
    });
    source.addEventListener("snapshot", (event) => {
      const payload = JSON.parse(event.data);
      list.innerHTML = payload.html;
      applyCount(payload.count);
      applyStatus(payload.status);
    });
    source.addEventListener("status", (event) => {
      applyStatus(JSON.parse(event.data));
    });
    source.addEventListener("clip_added", (event) => {
      const payload = JSON.parse(event.data);
      addClip(payload);
      applyCount(payload.count);
    });
    source.addEventListener("clip_removed", (event) => {
      const payload = JSON.parse(event.data);
      removeClip(payload.stem);
      applyCount(payload.count);
    });
  }

  const clipVideo = document.querySelector("video[data-clip-start]");
  const clipTimestamp = document.getElementById("clip-timestamp");
  if (clipVideo && clipTimestamp) {
    const clipStart = Number(clipVideo.dataset.clipStart);

    function updateClipTimestamp() {
      const position = Number.isFinite(clipVideo.currentTime)
        ? clipVideo.currentTime
        : 0;
      clipTimestamp.textContent = formatTimestamp(
        new Date((clipStart + position) * 1000),
      );
    }

    ["loadedmetadata", "timeupdate", "seeking", "seeked", "ended"].forEach(
      (name) => clipVideo.addEventListener(name, updateClipTimestamp),
    );
    let ticking = false;
    function tick() {
      updateClipTimestamp();
      if (!clipVideo.paused && !clipVideo.ended) {
        requestAnimationFrame(tick);
      } else {
        ticking = false;
      }
    }
    clipVideo.addEventListener("play", () => {
      if (!ticking) {
        ticking = true;
        requestAnimationFrame(tick);
      }
    });
    updateClipTimestamp();
  }

  const settingsToggle = document.getElementById("settings-toggle");
  const settingsDialog = document.getElementById("settings-dialog");
  const settingsForm = document.getElementById("settings-form");
  const settingsClose = document.getElementById("settings-close");
  const settingsCancel = document.getElementById("settings-cancel");
  const settingsError = document.getElementById("settings-error");
  const cameraSelect = document.getElementById("camera-source");
  const modeSelect = document.getElementById("camera-mode");
  const modeSettings = document.getElementById("mode-settings");
  const gainSettings = document.getElementById("gain-settings");
  const autoGainCheckbox = document.getElementById("camera-auto-gain");
  const gainControls = document.getElementById("gain-controls");
  const settingsApply = document.getElementById("settings-apply");

  function showSettingsError(message) {
    if (!settingsError) {
      return;
    }
    settingsError.textContent = message || "";
    settingsError.hidden = !message;
  }

  function formatGainValue(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) {
      return "";
    }
    return String(Math.round(number * 100) / 100);
  }

  function updateGainVisibility() {
    if (gainControls && autoGainCheckbox) {
      gainControls.hidden = autoGainCheckbox.checked;
    }
  }

  function selectedCamera() {
    if (!cameraSelect || !cameraSelect.value) {
      return null;
    }
    try {
      return JSON.parse(cameraSelect.value);
    } catch (_error) {
      return null;
    }
  }

  function updateSettingsVisibility() {
    const camera = selectedCamera();
    const isPicamera = !camera || camera.backend === "picamera";
    if (modeSettings) {
      modeSettings.hidden = !isPicamera;
    }
    if (gainSettings) {
      gainSettings.hidden = !isPicamera;
    }
  }

  function renderGainControls(controls) {
    if (!gainControls) {
      return;
    }
    gainControls.replaceChildren();
    if (controls.length === 0) {
      const empty = document.createElement("p");
      empty.className = "settings-help";
      empty.textContent =
        "No adjustable gain controls are available for this camera.";
      gainControls.append(empty);
      updateGainVisibility();
      return;
    }
    controls.forEach((control) => {
      const row = document.createElement("label");
      row.className = "gain-control";
      const head = document.createElement("span");
      head.className = "gain-head";
      const name = document.createElement("span");
      name.className = "gain-name";
      name.textContent = control.label;
      const output = document.createElement("output");
      output.className = "gain-value";
      output.textContent = formatGainValue(control.value);
      const input = document.createElement("input");
      input.type = "range";
      input.dataset.gainKey = control.key;
      input.min = String(control.min);
      input.max = String(control.max);
      input.step = String(control.step);
      input.value = String(control.value);
      input.setAttribute("aria-label", control.label);
      input.addEventListener("input", () => {
        output.textContent = formatGainValue(input.value);
      });
      head.append(name, output);
      row.append(head, input);
      gainControls.append(row);
    });
    updateGainVisibility();
  }

  async function loadCameraSettings() {
    if (!cameraSelect || !modeSelect || !settingsApply) {
      return;
    }
    showSettingsError("");
    cameraSelect.disabled = true;
    modeSelect.disabled = true;
    settingsApply.disabled = true;
    cameraSelect.replaceChildren(new Option("Loading cameras…", ""));
    modeSelect.replaceChildren(new Option("Loading modes…", ""));
    try {
      const [camerasResponse, modesResponse, gainsResponse] = await Promise.all([
        fetch("/api/cameras", { cache: "no-store" }),
        fetch("/api/camera-modes", { cache: "no-store" }),
        fetch("/api/camera-gains", { cache: "no-store" }),
      ]);
      if (!camerasResponse.ok) {
        throw new Error(`HTTP ${camerasResponse.status}`);
      }
      if (!modesResponse.ok) {
        throw new Error(`HTTP ${modesResponse.status}`);
      }
      if (!gainsResponse.ok) {
        throw new Error(`HTTP ${gainsResponse.status}`);
      }
      const [cameraData, data, gainData] = await Promise.all([
        camerasResponse.json(),
        modesResponse.json(),
        gainsResponse.json(),
      ]);
      const cameras = Array.isArray(cameraData.cameras)
        ? cameraData.cameras
        : [];
      cameraSelect.replaceChildren();
      cameras.forEach((camera) => {
        cameraSelect.add(
          new Option(
            camera.label,
            JSON.stringify({
              backend: camera.backend,
              device: camera.device,
            }),
          ),
        );
      });
      if (cameras.length > 0) {
        const current = cameras.find(
          (camera) =>
            camera.backend === cameraData.backend &&
            (cameraData.backend === "picamera" ||
              camera.device === cameraData.device ||
              cameraData.device === "auto"),
        );
        cameraSelect.value = current
          ? JSON.stringify({
              backend: current.backend,
              device: current.device,
            })
          : cameraSelect.options[0].value;
      }
      const modes = Array.isArray(data.modes) ? data.modes : [];
      const currentMode = modes.find((mode) => mode.id === data.current);
      modeSelect.replaceChildren();
      modeSelect.add(
        new Option(
          currentMode ? `Auto (currently ${currentMode.label})` : "Auto",
          "auto",
        ),
      );
      modes.forEach((mode) => {
        const suffix = mode.id === data.current ? " — current" : "";
        modeSelect.add(new Option(`${mode.label}${suffix}`, mode.id));
      });
      const requested = data.requested;
      const hasRequested =
        requested === "auto" || modes.some((mode) => mode.id === requested);
      modeSelect.value = hasRequested
        ? requested
        : data.current || "auto";
      if (autoGainCheckbox) {
        autoGainCheckbox.checked = Boolean(gainData.auto_gain);
      }
      renderGainControls(
        Array.isArray(gainData.controls) ? gainData.controls : [],
      );
      updateGainVisibility();
      updateSettingsVisibility();
      cameraSelect.disabled = false;
      modeSelect.disabled = false;
      settingsApply.disabled = false;
      const camera = selectedCamera();
      if (
        (!camera || camera.backend === "picamera") &&
        modes.length === 0
      ) {
        showSettingsError("No camera modes are available yet.");
      }
    } catch (_error) {
      showSettingsError("Could not load camera settings.");
    }
  }

  if (settingsToggle && settingsDialog) {
    settingsToggle.addEventListener("click", () => {
      if (!settingsDialog.open) {
        settingsDialog.showModal();
        loadCameraSettings();
      }
    });
  }
  if (autoGainCheckbox) {
    autoGainCheckbox.addEventListener("change", updateGainVisibility);
  }
  if (cameraSelect) {
    cameraSelect.addEventListener("change", updateSettingsVisibility);
  }
  [settingsClose, settingsCancel].forEach((button) => {
    if (button && settingsDialog) {
      button.addEventListener("click", () => settingsDialog.close());
    }
  });
  if (
    settingsForm &&
    settingsDialog &&
    cameraSelect &&
    modeSelect &&
    settingsApply
  ) {
    settingsForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const camera = selectedCamera();
      const isPicamera = !camera || camera.backend === "picamera";
      const mode = modeSelect.value;
      const gainValues = {};
      if (gainControls) {
        gainControls
          .querySelectorAll("input[data-gain-key]")
          .forEach((input) => {
            gainValues[input.dataset.gainKey] = Number(input.value);
          });
      }
      const autoGain = autoGainCheckbox ? autoGainCheckbox.checked : true;
      showSettingsError("");
      settingsApply.disabled = true;
      try {
        if (camera) {
          const cameraResponse = await fetch("/api/camera", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              backend: camera.backend,
              device: camera.device,
            }),
          });
          const cameraData = await cameraResponse.json().catch(() => ({}));
          if (!cameraResponse.ok) {
            throw new Error(cameraData.error || `HTTP ${cameraResponse.status}`);
          }
        }
        if (isPicamera) {
          const modeResponse = await fetch("/api/camera-mode", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ mode }),
          });
          const modeData = await modeResponse.json().catch(() => ({}));
          if (!modeResponse.ok) {
            throw new Error(modeData.error || `HTTP ${modeResponse.status}`);
          }
          const gainResponse = await fetch("/api/camera-gain", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ auto_gain: autoGain, values: gainValues }),
          });
          const gainData = await gainResponse.json().catch(() => ({}));
          if (!gainResponse.ok) {
            throw new Error(gainData.error || `HTTP ${gainResponse.status}`);
          }
        }
        settingsDialog.close();
        reloadLiveVideo();
      } catch (error) {
        showSettingsError(
          error instanceof Error ? error.message : "Could not save settings.",
        );
        settingsApply.disabled = false;
      }
    });
  }
})();
