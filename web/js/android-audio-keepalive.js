// android-audio-keepalive.js — Prevents Android Chrome/Firefox from suspending
// Web Audio (scsynth.wasm) on tab switch, focus loss, or screen lock.
// Combines:
//  1) Real <audio loop playsinline> PCM WAV anchor (-78 dB dither -> active Android media service)
//  2) MediaSession metadata + play/pause/stop handlers (lockscreen & notification shade)
//  3) AudioContext statechange + visibilitychange + focus + heartbeat auto-resume
//  4) Screen WakeLock while playing
(function (global) {
  "use strict";

  function buildKeepaliveWavUrl() {
    // 2 seconds @ 8000 Hz mono 16-bit PCM with inaudible +-1 LSB triangular dither (~-84 dBFS)
    // so Android Chrome's silence detector keeps the foreground media service alive.
    const sr = 8000;
    const secs = 2;
    const samples = sr * secs;
    const buf = new ArrayBuffer(44 + samples * 2);
    const dv = new DataView(buf);
    const writeStr = (off, s) => {
      for (let i = 0; i < s.length; i++) dv.setUint8(off + i, s.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    dv.setUint32(4, 36 + samples * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    dv.setUint32(16, 16, true);
    dv.setUint16(20, 1, true); // PCM
    dv.setUint16(22, 1, true); // mono
    dv.setUint32(24, sr, true);
    dv.setUint32(28, sr * 2, true);
    dv.setUint16(32, 2, true);
    dv.setUint16(34, 16, true);
    writeStr(36, "data");
    dv.setUint32(40, samples * 2, true);

    let seed = 0x13579bdf;
    for (let i = 0; i < samples; i++) {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      const r1 = (seed >>> 31) & 1;
      seed = (seed * 1664525 + 1013904223) >>> 0;
      const r2 = (seed >>> 31) & 1;
      // -1, 0, or +1 LSB (inaudible, non-zero)
      dv.setInt16(44 + i * 2, r1 - r2, true);
    }
    return URL.createObjectURL(new Blob([buf], { type: "audio/wav" }));
  }

  function createAndroidAudioKeepalive(opts) {
    const getCtx = opts.getContext;
    const isPlaying = opts.isPlaying;
    const onPlay = opts.onPlay || (() => {});
    const onStop = opts.onStop || (() => {});
    const onLog = opts.onLog || (() => {});

    let audioEl = null;
    let wavUrl = null;
    let attachedCtx = null;
    let wakeLock = null;
    let hbTimer = null;
    let lastTitle = "scsynth.wasm";
    let lastArtist = "kof / alex / joach";

    function ensureAudioEl() {
      if (audioEl) return audioEl;
      wavUrl = buildKeepaliveWavUrl();
      audioEl = document.createElement("audio");
      audioEl.src = wavUrl;
      audioEl.loop = true;
      audioEl.preload = "auto";
      audioEl.setAttribute("playsinline", "");
      audioEl.setAttribute("webkit-playsinline", "");
      audioEl.volume = 0.05;
      audioEl.style.display = "none";
      document.body.appendChild(audioEl);
      return audioEl;
    }

    async function acquireWakeLock() {
      if (!("wakeLock" in navigator) || document.visibilityState !== "visible") return;
      if (wakeLock) return;
      try {
        wakeLock = await navigator.wakeLock.request("screen");
        wakeLock.addEventListener("release", () => {
          wakeLock = null;
        });
      } catch {
        // Ignore battery-saver or unsupported errors
      }
    }

    async function releaseWakeLock() {
      if (!wakeLock) return;
      try {
        await wakeLock.release();
      } catch {}
      wakeLock = null;
    }

    function updateMediaSession(playing, title, artist) {
      if (title) lastTitle = title;
      if (artist) lastArtist = artist;
      if (!("mediaSession" in navigator)) return;
      try {
        navigator.mediaSession.metadata = new MediaMetadata({
          title: lastTitle,
          artist: lastArtist,
          album: "scsynth.wasm · live synthesis"
        });
        navigator.mediaSession.playbackState = playing ? "playing" : "paused";
      } catch {}
    }

    function bindMediaSessionHandlers() {
      if (!("mediaSession" in navigator)) return;
      const safeSet = (action, fn) => {
        try { navigator.mediaSession.setActionHandler(action, fn); } catch {}
      };
      safeSet("play", () => {
        resumeIfNeeded("mediaSession:play");
        if (!isPlaying()) onPlay();
      });
      safeSet("pause", () => {
        onStop();
      });
      safeSet("stop", () => {
        onStop();
      });
    }

    async function resumeIfNeeded(reason) {
      if (!isPlaying()) return;
      const ctx = getCtx();
      if (ctx && ctx.state !== "running") {
        try {
          await ctx.resume();
          onLog(`audio: auto-resumed (${reason} → ${ctx.state})`);
        } catch {}
      }
      const el = ensureAudioEl();
      if (el.paused) {
        el.play().catch(() => {});
      }
    }

    function attachContext(ctx) {
      if (!ctx || attachedCtx === ctx) return;
      attachedCtx = ctx;
      ctx.addEventListener("statechange", () => {
        if (isPlaying() && ctx.state !== "running") {
          setTimeout(() => resumeIfNeeded(`statechange:${ctx.state}`), 60);
        }
      });
    }

    function startHeartbeat() {
      if (hbTimer) return;
      hbTimer = setInterval(() => {
        if (!isPlaying()) {
          stopHeartbeat();
          return;
        }
        const ctx = getCtx();
        if (ctx && ctx.state !== "running") {
          ctx.resume().catch(() => {});
        }
        if (audioEl && audioEl.paused) {
          audioEl.play().catch(() => {});
        }
      }, 2500);
    }

    function stopHeartbeat() {
      if (hbTimer) {
        clearInterval(hbTimer);
        hbTimer = null;
      }
    }

    function setActive(playing, title, artist) {
      const ctx = getCtx();
      if (ctx) attachContext(ctx);
      updateMediaSession(playing, title, artist);
      const el = ensureAudioEl();
      if (playing) {
        if (el.paused) {
          el.play().catch(() => {});
        }
        acquireWakeLock();
        startHeartbeat();
      } else {
        if (!el.paused) {
          el.pause();
        }
        releaseWakeLock();
        stopHeartbeat();
      }
    }

    bindMediaSessionHandlers();

    document.addEventListener("visibilitychange", () => {
      if (isPlaying()) {
        resumeIfNeeded(`visibility:${document.visibilityState}`);
        if (document.visibilityState === "visible") acquireWakeLock();
      }
    });
    window.addEventListener("focus", () => resumeIfNeeded("window:focus"));
    window.addEventListener("pageshow", () => resumeIfNeeded("window:pageshow"));
    window.addEventListener("pointerdown", () => resumeIfNeeded("pointerdown"), { passive: true });
    window.addEventListener("touchstart", () => resumeIfNeeded("touchstart"), { passive: true });

    return {
      attachContext,
      setActive,
      resumeIfNeeded
    };
  }

  global.createAndroidAudioKeepalive = createAndroidAudioKeepalive;
})(window);
