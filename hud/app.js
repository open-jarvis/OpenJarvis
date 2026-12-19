/* ==========================================================================
   J.A.R.V.I.S. Tactical HUD — Live Telemetry, Web Audio Visualizer & Chat
   ========================================================================== */

(() => {
  "use strict";

  // DOM References
  const body = document.body;
  const clockTimeEl = document.getElementById("clock-time");
  const clockDateEl = document.getElementById("clock-date");
  const clockMsEl = document.getElementById("clock-ms");
  const clockTzEl = document.getElementById("clock-tz");
  const bootTimeEl = document.getElementById("boot-time");

  const metaModelEl = document.getElementById("meta-model");
  const metaVoiceEl = document.getElementById("meta-voice");
  const metaDocsEl = document.getElementById("meta-docs");
  const metaAgentEl = document.getElementById("meta-agent");
  const linkStatusEl = document.getElementById("link-status");
  const signalDbEl = document.getElementById("signal-db");

  const timersListEl = document.getElementById("timers-list");
  const scheduleListEl = document.getElementById("schedule-list");
  const scheduleCountEl = document.getElementById("schedule-count");

  const coreStateLabelEl = document.getElementById("core-state-label");
  const coreSubLabelEl = document.getElementById("core-sub-label");
  const coreInteractiveEl = document.getElementById("core-interactive");
  const canvas = document.getElementById("visualizer-canvas");
  const ctx = canvas.getContext("2d");

  const transcriptEl = document.getElementById("transcript");
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");
  const sendBtn = document.getElementById("btn-send");
  const micBtn = document.getElementById("btn-mic");
  const micBtnLabel = document.getElementById("mic-btn-label");
  const audioToggleBtn = document.getElementById("btn-audio-toggle");
  const audioToggleLabel = document.getElementById("audio-toggle-label");
  const refreshBtn = document.getElementById("btn-refresh-status");
  const clearBtn = document.getElementById("btn-clear-log");
  const ttsAudio = document.getElementById("tts-audio");

  // Application State
  let hudState = "standby"; // standby | listening | thinking | speaking | alert
  let audioEnabled = true;
  let isListening = false;
  let activeTimers = [];
  let notifiedAlertIds = new Set();
  let recognition = null;

  // Web Audio API State
  let audioCtx = null;
  let analyser = null;
  let freqData = null;
  let ttsSourceNode = null;
  let micStream = null;
  let micSourceNode = null;
  let syntheticSpeaking = false;

  // ------------------------------------------------------------------------
  // HUD State Management
  // ------------------------------------------------------------------------

  const STATE_COPY = {
    standby: ["STANDBY", "CLICK OR PRESS MIC"],
    listening: ["LISTENING", "VOICE CAPTURE ACTIVE"],
    thinking: ["PROCESSING", "QUERYING OPENJARVIS"],
    speaking: ["SPEAKING", "VOCAL SYNTHESIS ACTIVE"],
    alert: ["ALERT", "TIMER / ALARM TRIGGERED"],
  };

  function setHudState(nextState, customSub = null) {
    hudState = nextState;
    body.setAttribute("data-state", nextState);
    const [label, sub] = STATE_COPY[nextState] || STATE_COPY.standby;
    coreStateLabelEl.textContent = label;
    coreSubLabelEl.textContent = customSub || sub;
  }

  function nowTimeStr() {
    return new Date().toLocaleTimeString([], {
      hour12: false,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  // ------------------------------------------------------------------------
  // High-Precision Chronometer
  // ------------------------------------------------------------------------

  function initClock() {
    try {
      const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "LOCAL";
      clockTzEl.textContent = tz.split("/").pop().replace(/_/g, " ").toUpperCase();
    } catch {
      clockTzEl.textContent = "LOCAL";
    }
    bootTimeEl.textContent = nowTimeStr();

    function tick() {
      const now = new Date();
      clockTimeEl.textContent = now.toLocaleTimeString([], {
        hour12: false,
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
      clockMsEl.textContent = `.${String(now.getMilliseconds()).padStart(3, "0")}`;
      clockDateEl.textContent = now
        .toLocaleDateString([], {
          weekday: "short",
          year: "numeric",
          month: "short",
          day: "2-digit",
        })
        .toUpperCase();
      updateCountdownNodes();
      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  }

  // ------------------------------------------------------------------------
  // Web Audio API + Canvas Radial Frequency Visualizer
  // ------------------------------------------------------------------------

  function ensureAudioContext() {
    if (!audioCtx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return null;
      audioCtx = new AudioCtx();
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 128;
      analyser.smoothingTimeConstant = 0.8;
      freqData = new Uint8Array(analyser.frequencyBinCount);
    }
    if (audioCtx.state === "suspended") {
      audioCtx.resume().catch(() => {});
    }
    return audioCtx;
  }

  function connectTtsElement() {
    const ctxObj = ensureAudioContext();
    if (!ctxObj || !analyser || ttsSourceNode) return;
    try {
      ttsSourceNode = ctxObj.createMediaElementSource(ttsAudio);
      ttsSourceNode.connect(analyser);
      analyser.connect(ctxObj.destination);
    } catch {
      // Fallback: audio still plays even if MediaElementSource cannot attach
    }
  }

  async function startMicVisualizer() {
    const ctxObj = ensureAudioContext();
    if (!ctxObj || !analyser || !navigator.mediaDevices?.getUserMedia) return;
    try {
      micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      micSourceNode = ctxObj.createMediaStreamSource(micStream);
      micSourceNode.connect(analyser);
    } catch {
      // Permission denied or headless browser — synthetic pulse still renders
    }
  }

  function stopMicVisualizer() {
    if (micSourceNode) {
      try {
        micSourceNode.disconnect();
      } catch {}
      micSourceNode = null;
    }
    if (micStream) {
      micStream.getTracks().forEach((t) => t.stop());
      micStream = null;
    }
  }

  function startVisualizerLoop() {
    const W = canvas.width;
    const H = canvas.height;
    const cx = W / 2;
    const cy = H / 2;
    const barCount = 64;
    const baseRadius = 104;

    function draw(ts) {
      ctx.clearRect(0, 0, W, H);
      const t = ts * 0.001;

      const isAmber = hudState === "alert" || hudState === "thinking";
      const strokePrimary = isAmber ? "#ff9d00" : "#00f0ff";
      const strokeGlow = isAmber ? "rgba(255, 157, 0, 0.72)" : "rgba(0, 240, 255, 0.72)";

      let hasLiveAudio = false;
      if (analyser && freqData && (isListening || hudState === "speaking")) {
        analyser.getByteFrequencyData(freqData);
        let peak = 0;
        for (let i = 0; i < freqData.length; i++) {
          if (freqData[i] > peak) peak = freqData[i];
        }
        hasLiveAudio = peak > 4;
      }

      let avgEnergy = 0;
      ctx.save();
      ctx.translate(cx, cy);
      ctx.shadowBlur = 14;
      ctx.shadowColor = strokeGlow;

      for (let i = 0; i < barCount; i++) {
        const angle = (i / barCount) * Math.PI * 2 - Math.PI / 2;
        let magnitude = 0.08;

        if (hasLiveAudio && freqData) {
          const bin = Math.floor((i / barCount) * (freqData.length * 0.85));
          magnitude = freqData[bin] / 255;
        } else if (hudState === "speaking" || syntheticSpeaking) {
          magnitude =
            0.22 +
            0.34 * Math.abs(Math.sin(t * 7.2 + i * 0.42)) +
            0.22 * Math.abs(Math.cos(t * 4.5 - i * 0.28));
        } else if (hudState === "listening") {
          magnitude =
            0.18 +
            0.26 * Math.abs(Math.sin(t * 5.0 + i * 0.35)) +
            0.12 * Math.sin(t * 9.0 + i);
        } else if (hudState === "thinking") {
          const sweep = (Math.sin(angle - t * 4.4) + 1) * 0.5;
          magnitude = 0.1 + 0.35 * Math.pow(sweep, 3);
        } else if (hudState === "alert") {
          magnitude = 0.25 + 0.35 * Math.abs(Math.sin(t * 6.5));
        } else {
          // Calm ambient standby harmonic breathing
          magnitude = 0.06 + 0.07 * Math.sin(t * 2.1 + i * 0.3) * Math.cos(t * 0.9 - i * 0.15);
        }

        avgEnergy += magnitude;
        const barLen = 6 + magnitude * 56;
        const x1 = Math.cos(angle) * baseRadius;
        const y1 = Math.sin(angle) * baseRadius;
        const x2 = Math.cos(angle) * (baseRadius + barLen);
        const y2 = Math.sin(angle) * (baseRadius + barLen);

        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.strokeStyle = strokePrimary;
        ctx.lineWidth = i % 4 === 0 ? 3 : 2;
        ctx.lineCap = "round";
        ctx.globalAlpha = 0.38 + Math.min(0.62, magnitude * 0.85);
        ctx.stroke();
      }

      // Inner glowing waveform halo
      const mean = avgEnergy / barCount;
      ctx.beginPath();
      ctx.arc(0, 0, baseRadius - 6 + mean * 10, 0, Math.PI * 2);
      ctx.strokeStyle = strokePrimary;
      ctx.lineWidth = 1.4;
      ctx.globalAlpha = 0.45 + mean * 0.5;
      ctx.stroke();
      ctx.restore();

      const pseudoDb = Math.round(-54 + Math.min(50, mean * 62));
      signalDbEl.textContent = `${pseudoDb} dB`;

      requestAnimationFrame(draw);
    }

    requestAnimationFrame(draw);
  }

  // ------------------------------------------------------------------------
  // Transcript Rendering
  // ------------------------------------------------------------------------

  function appendMessage(role, text, options = {}) {
    const article = document.createElement("article");
    article.className = `msg msg-${role}`;

    const senderLabel =
      role === "user"
        ? "YOU"
        : role === "jarvis"
          ? "J.A.R.V.I.S."
          : role === "alert"
            ? "ALERT"
            : "SYSTEM";

    const meta = document.createElement("div");
    meta.className = "msg-meta";
    meta.innerHTML = `<span class="msg-sender">${senderLabel}</span><span class="msg-time">${nowTimeStr()}</span>`;

    const bodyP = document.createElement("p");
    bodyP.className = "msg-body";
    bodyP.textContent = text;

    article.appendChild(meta);
    article.appendChild(bodyP);

    if ((options.tools && options.tools.length) || options.audioUrl) {
      const footer = document.createElement("div");
      footer.className = "msg-footer";
      if (options.tools && options.tools.length) {
        options.tools.forEach((toolName) => {
          const pill = document.createElement("span");
          pill.className = "tool-pill";
          pill.textContent = `TOOL:${toolName}`;
          footer.appendChild(pill);
        });
      }
      if (options.audioUrl) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "replay-btn";
        btn.textContent = "REPLAY";
        btn.addEventListener("click", () => playAudioUrl(options.audioUrl));
        footer.appendChild(btn);
      }
      article.appendChild(footer);
    }

    transcriptEl.appendChild(article);
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
  }

  // ------------------------------------------------------------------------
  // Audio Playback (ElevenLabs / Local TTS / Browser SpeechSynthesis fallback)
  // ------------------------------------------------------------------------

  async function playAudioUrl(url) {
    if (!audioEnabled || !url) return;
    try {
      connectTtsElement();
      setHudState("speaking");
      ttsAudio.src = url;
      await ttsAudio.play();
    } catch {
      setHudState("standby");
    }
  }

  function speakBrowserFallback(text) {
    if (!audioEnabled || !("speechSynthesis" in window)) return;
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(text);
      const voices = window.speechSynthesis.getVoices();
      const british = voices.find((v) => /en-GB|British|Daniel|Arthur/i.test(`${v.lang} ${v.name}`));
      if (british) utter.voice = british;
      utter.rate = 1.04;
      utter.onstart = () => {
        syntheticSpeaking = true;
        setHudState("speaking", "BROWSER VOICE FALLBACK");
      };
      utter.onend = () => {
        syntheticSpeaking = false;
        if (hudState === "speaking") setHudState("standby");
      };
      utter.onerror = () => {
        syntheticSpeaking = false;
        if (hudState === "speaking") setHudState("standby");
      };
      window.speechSynthesis.speak(utter);
    } catch {
      syntheticSpeaking = false;
    }
  }

  ttsAudio.addEventListener("ended", () => {
    if (hudState === "speaking") setHudState("standby");
  });
  ttsAudio.addEventListener("error", () => {
    if (hudState === "speaking") setHudState("standby");
  });

  // ------------------------------------------------------------------------
  // Backend Bridge: /api/status & /api/chat
  // ------------------------------------------------------------------------

  function formatRemaining(targetIso) {
    const diffSec = Math.round((new Date(targetIso).getTime() - Date.now()) / 1000);
    if (Number.isNaN(diffSec)) return "--:--";
    if (diffSec <= 0) return "TRIGGERED";
    const h = Math.floor(diffSec / 3600);
    const m = Math.floor((diffSec % 3600) / 60);
    const s = diffSec % 60;
    if (h > 0) {
      return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    }
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function renderTimers(items) {
    activeTimers = items || [];
    timersListEl.innerHTML = "";

    if (!activeTimers.length) {
      timersListEl.innerHTML = '<div class="empty-state">No active timers or alarms.</div>';
      return;
    }

    let hasFiredAlert = false;

    activeTimers.forEach((item) => {
      const card = document.createElement("div");
      const diffSec = Math.round((new Date(item.trigger_at).getTime() - Date.now()) / 1000);
      const isUrgent = item.status === "fired" || diffSec <= 60;
      if (item.status === "fired") hasFiredAlert = true;

      card.className = `timer-item${isUrgent ? " alert-urgent" : ""}`;
      card.dataset.triggerAt = item.trigger_at;
      card.dataset.status = item.status;

      const timeLabel = new Date(item.trigger_at).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
      });

      card.innerHTML = `
        <div class="item-top">
          <span class="item-title">${escapeHtml(item.label)}</span>
          <span class="item-countdown">${item.status === "fired" ? "ALERT" : formatRemaining(item.trigger_at)}</span>
        </div>
        <div class="item-sub">
          <span>${escapeHtml(item.kind.toUpperCase())} #${item.id}</span>
          <span>${timeLabel}</span>
        </div>
      `;
      timersListEl.appendChild(card);

      if (item.status === "fired" && !notifiedAlertIds.has(item.id)) {
        notifiedAlertIds.add(item.id);
        appendMessage("alert", `${item.kind.toUpperCase()} "${item.label}" has triggered.`);
      }
    });

    if (hasFiredAlert && hudState === "standby") {
      setHudState("alert");
      setTimeout(() => {
        if (hudState === "alert") setHudState("standby");
      }, 6500);
    }
  }

  function updateCountdownNodes() {
    const cards = timersListEl.querySelectorAll(".timer-item");
    cards.forEach((card) => {
      const triggerAt = card.dataset.triggerAt;
      const status = card.dataset.status;
      if (!triggerAt || status === "fired") return;
      const diffSec = Math.round((new Date(triggerAt).getTime() - Date.now()) / 1000);
      const countdownEl = card.querySelector(".item-countdown");
      if (countdownEl) countdownEl.textContent = formatRemaining(triggerAt);
      if (diffSec <= 60) card.classList.add("alert-urgent");
    });
  }

  function renderSchedule(events) {
    scheduleListEl.innerHTML = "";
    const list = events || [];
    scheduleCountEl.textContent = `${list.length} EVENT${list.length === 1 ? "" : "S"}`;

    if (!list.length) {
      scheduleListEl.innerHTML = '<div class="empty-state">No upcoming events logged.</div>';
      return;
    }

    list.forEach((ev) => {
      const card = document.createElement("div");
      card.className = "schedule-item";
      const dt = new Date(ev.start_time);
      const timeStr = Number.isNaN(dt.getTime())
        ? ev.start_time
        : dt.toLocaleString([], {
            month: "short",
            day: "2-digit",
            hour: "2-digit",
            minute: "2-digit",
          });
      const cat = (ev.category || "general").toLowerCase();

      card.innerHTML = `
        <div class="item-top">
          <span class="item-title">${escapeHtml(ev.title)}</span>
          <span class="cat-tag cat-${escapeHtml(cat)}">${escapeHtml(cat)}</span>
        </div>
        <div class="item-sub">
          <span>${escapeHtml(timeStr)}</span>
          <span>${escapeHtml(ev.location || "")}</span>
        </div>
      `;
      scheduleListEl.appendChild(card);
    });
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function fetchStatus() {
    try {
      const res = await fetch("/api/status");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();

      linkStatusEl.textContent = "ONLINE";
      metaModelEl.textContent = (data.model || "OPENJARVIS").toUpperCase();
      metaAgentEl.textContent = (data.agent || "ORCHESTRATOR").toUpperCase();
      const ttsLabel = data.elevenlabs_ready
        ? `ELEVENLABS (${data.tts_model || "FLASH"})`
        : `${(data.tts_backend || "FALLBACK").toUpperCase()} / FALLBACK`;
      metaVoiceEl.textContent = ttsLabel;
      metaDocsEl.textContent = `${data.study_documents_count || 0} PDF`;

      renderTimers(data.timers_alarms || []);
      renderSchedule(data.today_schedule || []);
    } catch {
      linkStatusEl.textContent = "OFFLINE";
    }
  }

  async function sendCommand(message) {
    const trimmed = message.trim();
    if (!trimmed) return;

    appendMessage("user", trimmed);
    chatInput.value = "";
    sendBtn.disabled = true;
    setHudState("thinking");

    try {
      const res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: trimmed, speak: audioEnabled }),
      });

      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || `HTTP ${res.status}`);
      }

      const replyText = data.reply || "(No response)";
      appendMessage("jarvis", replyText, {
        tools: data.tools_used || [],
        audioUrl: data.audio_url || null,
      });

      if (audioEnabled) {
        if (data.audio_url) {
          await playAudioUrl(data.audio_url);
        } else {
          speakBrowserFallback(replyText);
        }
      } else {
        setHudState("standby");
      }

      // Refresh schedule/timers in case Jarvis added an event, alarm, or timer
      fetchStatus();
    } catch (err) {
      appendMessage("alert", `Backend communication error: ${err.message}`);
      setHudState("alert");
      setTimeout(() => {
        if (hudState === "alert") setHudState("standby");
      }, 3000);
    } finally {
      sendBtn.disabled = false;
      if (hudState === "thinking") setHudState("standby");
    }
  }

  // ------------------------------------------------------------------------
  // Microphone Toggle (Web Speech API + Live Mic Frequency Visualizer)
  // ------------------------------------------------------------------------

  function toggleMic() {
    if (isListening) {
      stopListening();
    } else {
      startListening();
    }
  }

  function startListening() {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      appendMessage(
        "system",
        "Web Speech API is unavailable in this browser. Type your command below or use Chrome/Safari."
      );
      return;
    }

    isListening = true;
    micBtn.setAttribute("aria-pressed", "true");
    micBtnLabel.textContent = "LIVE";
    setHudState("listening");
    startMicVisualizer();

    recognition = new SpeechRec();
    recognition.lang = "en-GB";
    recognition.interimResults = true;
    recognition.continuous = false;

    let finalTranscript = "";
    recognition.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const piece = event.results[i][0].transcript;
        if (event.results[i].isFinal) {
          finalTranscript += piece;
        } else {
          interim += piece;
        }
      }
      chatInput.value = (finalTranscript + interim).trim();
    };

    recognition.onerror = (event) => {
      appendMessage("system", `Microphone notice: ${event.error}`);
      stopListening();
    };

    recognition.onend = () => {
      const captured = finalTranscript.trim() || chatInput.value.trim();
      stopListening();
      if (captured) {
        sendCommand(captured);
      }
    };

    try {
      recognition.start();
    } catch {
      stopListening();
    }
  }

  function stopListening() {
    isListening = false;
    micBtn.setAttribute("aria-pressed", "false");
    micBtnLabel.textContent = "MIC";
    stopMicVisualizer();
    if (recognition) {
      try {
        recognition.stop();
      } catch {}
      recognition = null;
    }
    if (hudState === "listening") setHudState("standby");
  }

  // ------------------------------------------------------------------------
  // Event Bindings
  // ------------------------------------------------------------------------

  chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    sendCommand(chatInput.value);
  });

  micBtn.addEventListener("click", toggleMic);

  coreInteractiveEl.addEventListener("click", toggleMic);
  coreInteractiveEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      toggleMic();
    }
  });

  audioToggleBtn.addEventListener("click", () => {
    audioEnabled = !audioEnabled;
    audioToggleBtn.setAttribute("aria-pressed", String(audioEnabled));
    audioToggleLabel.textContent = audioEnabled ? "AUDIO ON" : "MUTED";
    if (!audioEnabled) {
      ttsAudio.pause();
      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    }
  });

  refreshBtn.addEventListener("click", fetchStatus);

  clearBtn.addEventListener("click", () => {
    transcriptEl.innerHTML = "";
    appendMessage("system", "Transcript cleared. Ready for next directive.");
  });

  document.querySelectorAll(".quick-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const prompt = chip.getAttribute("data-prompt");
      if (prompt) sendCommand(prompt);
    });
  });

  // Boot sequence
  initClock();
  startVisualizerLoop();
  fetchStatus();
  setInterval(fetchStatus, 5000);
})();
