// Сканер контролёра. Камера читает QR (библиотека jsQR), код уходит на сервер, сервер решает «можно» или «нельзя».
// Если сервер не ответил за 5 секунд, показываем «Нет связи», а не «Проходите»: страница не знает, действует ли билет.
(() => {
  const token = document.body.dataset.token;
  const $ = (id) => document.getElementById(id);
  const video = $("video"), canvas = $("canvas"), ctx = canvas.getContext("2d", { willReadFrequently: true });
  const result = $("result");
  let busy = false, lastCode = "", stream = null, hideTimer = null;

  const SIGN = { ok: "✓", bad: "✕", wait: "!" };

  function show(kind, title, detail, canRetry) {
    clearTimeout(hideTimer);
    result.className = "result " + kind;
    $("sign").textContent = SIGN[kind];
    $("result-title").textContent = title;
    $("result-detail").textContent = detail || "";
    $("retry").hidden = !canRetry;
    result.hidden = false;
    if (navigator.vibrate) navigator.vibrate(kind === "ok" ? 80 : [80, 60, 80]);
    if (kind !== "wait") hideTimer = setTimeout(next, 3000);
  }

  function next() {
    clearTimeout(hideTimer);
    result.hidden = true;
    busy = false;
    lastCode = "";
  }

  async function check(code) {
    if (!code) return;
    busy = true;
    lastCode = code;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 5000);
    try {
      const r = await fetch("/api/scan/" + encodeURIComponent(token), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code }), signal: ctrl.signal,
      });
      if (r.status === 404) { show("bad", "Ссылка сканера отключена", "Попросите у организатора новую ссылку.", false); return; }
      if (!r.ok) throw new Error("HTTP " + r.status);
      const d = await r.json();
      show(d.result === "ok" ? "ok" : "bad", d.title, d.detail, false);
    } catch (e) {
      // Повтор проверяет тот же код: если первый запрос всё же дошёл, сервер ответит «уже прошёл в ...» с этим временем.
      show("wait", "Нет связи, повторите", "Сервер не ответил. Проверьте интернет и нажмите «Повторить».", true);
    } finally {
      clearTimeout(timer);
    }
  }

  function tick() {
    if (stream && !busy && video.readyState === video.HAVE_ENOUGH_DATA) {
      const w = video.videoWidth, h = video.videoHeight, s = Math.min(1, 640 / Math.max(w, h));
      canvas.width = Math.round(w * s); canvas.height = Math.round(h * s);
      ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
      const img = ctx.getImageData(0, 0, canvas.width, canvas.height);
      const qr = window.jsQR && jsQR(img.data, img.width, img.height, { inversionAttempts: "dontInvert" });
      if (qr && qr.data) check(qr.data.trim());
    }
    requestAnimationFrame(tick);
  }

  $("start").addEventListener("click", async () => {
    if (!navigator.mediaDevices || !window.isSecureContext) {
      $("camera-msg").textContent = "Камера работает только на сайте с https://. Пока вводите код руками.";
      return;
    }
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
      video.srcObject = stream;
      await video.play();
      $("camera").classList.add("live");
      requestAnimationFrame(tick);
    } catch (e) {
      $("camera-msg").textContent = "Не удалось включить камеру (" + e.name + "). Разрешите доступ к камере в настройках браузера или вводите код руками.";
    }
  });

  $("manual").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const code = $("code").value.trim();
    if (code && !busy) { check(code); $("code").value = ""; }
  });
  $("retry").addEventListener("click", () => { const c = lastCode; busy = false; check(c); });
  $("next").addEventListener("click", next);
})();
