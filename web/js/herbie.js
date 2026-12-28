/* ==========================================================================
 * H.E.R.B.I.E — shared dashboard helpers (loaded from /static, cached).
 * Defines the same global helpers the templates always used (apiFetch,
 * showAlert, escapeHtml, …) so page scripts keep working unchanged.
 * ========================================================================== */
(function () {
  "use strict";

  function csrfToken() {
    var match = document.cookie.match(/(?:^|; )herby_csrf=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  async function apiFetch(url, options) {
    var opts = Object.assign({ credentials: "same-origin" }, options || {});
    var timeoutMs = Number(opts.timeoutMs) > 0 ? Number(opts.timeoutMs) : 25000;
    delete opts.timeoutMs;
    var method = String(opts.method || "GET").toUpperCase();
    if (method !== "GET" && method !== "HEAD") {
      var token = csrfToken();
      if (token) {
        opts.headers = Object.assign({}, opts.headers || {}, { "X-CSRF-Token": token });
      }
    }
    var timer = null;
    if (typeof AbortController !== "undefined" && !opts.signal) {
      var controller = new AbortController();
      opts.signal = controller.signal;
      timer = setTimeout(function () { controller.abort(); }, timeoutMs);
    }
    var res;
    try {
      res = await fetch(url, opts);
    } catch (err) {
      if (err && err.name === "AbortError") {
        throw new Error("زمان انتظار پاسخ سرور به پایان رسید؛ دوباره تلاش کنید.");
      }
      throw new Error("ارتباط با سرور برقرار نشد؛ اتصال سرور محلی را بررسی کنید.");
    } finally {
      if (timer) clearTimeout(timer);
    }
    if (res.status === 401) {
      window.location.href = "/dashboard";
      throw new Error("نشست شما منقضی شده است.");
    }
    return res;
  }

  async function readJson(res) {
    var data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) {
      var detail = data && (data.detail || data.message);
      throw new Error(typeof detail === "string" ? detail : "خطای سرور: " + res.status);
    }
    return data;
  }

  function showAlert(id, message, kind) {
    var el = document.getElementById(id);
    if (!el) return;
    el.className = "alert show " + (kind || "ok");
    el.textContent = message;
    clearTimeout(el.__herbieTimer);
    el.__herbieTimer = setTimeout(function () { el.className = "alert"; }, 6000);
  }

  function escapeHtml(text) {
    var div = document.createElement("div");
    div.textContent = text == null ? "" : String(text);
    return div.innerHTML;
  }

  function fmtStatus(v) {
    return v === null || v === undefined || v === "" ? "—" : String(v);
  }

  /* Heartbeat clock: updates every second (system pulse). */
  function tickHeartbeat() {
    var timeEl = document.getElementById("heartbeatTime");
    if (timeEl) {
      var now = new Date();
      timeEl.textContent = now.toLocaleTimeString("fa-IR", {
        hour: "2-digit", minute: "2-digit", second: "2-digit",
      });
    }
  }
  setInterval(tickHeartbeat, 1000);
  if (document.readyState !== "loading") tickHeartbeat();
  else document.addEventListener("DOMContentLoaded", tickHeartbeat);

  /* Count-up animation for pure-integer stat values. */
  function initCountUp() {
    var values = document.querySelectorAll(".stat .value");
    Array.prototype.forEach.call(values, function (el) {
      var raw = (el.textContent || "").trim();
      if (!/^\d{1,6}$/.test(raw) || parseInt(raw, 10) === 0) return;
      var target = parseInt(raw, 10);
      if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      var start = null;
      var duration = 750;
      function step(ts) {
        if (!start) start = ts;
        var p = Math.min(1, (ts - start) / duration);
        var eased = 1 - Math.pow(1 - p, 3);
        el.textContent = String(Math.round(target * eased));
        if (p < 1) requestAnimationFrame(step);
        else el.textContent = String(target);
      }
      el.textContent = "0";
      requestAnimationFrame(step);
    });
  }
  if (document.readyState !== "loading") initCountUp();
  else document.addEventListener("DOMContentLoaded", initCountUp);

  /* Show/hide password toggle inside .pw-wrap */
  function bindPasswordToggle(inputId, btnId) {
    var input = document.getElementById(inputId);
    var btn = document.getElementById(btnId);
    if (!input || !btn) return;
    btn.addEventListener("click", function () {
      var hidden = input.type === "password";
      input.type = hidden ? "text" : "password";
      btn.textContent = hidden ? "🙈" : "👁️";
      btn.setAttribute("aria-label", hidden ? "مخفی کردن رمز" : "نمایش رمز");
      input.focus();
    });
  }

  /* CapsLock warning while typing in a field. */
  function bindCapsLock(inputId, warnId) {
    var input = document.getElementById(inputId);
    var warn = document.getElementById(warnId);
    if (!input || !warn) return;
    function update(event) {
      var on = event && event.getModifierState && event.getModifierState("CapsLock");
      warn.classList.toggle("show", !!on);
    }
    input.addEventListener("keydown", update);
    input.addEventListener("keyup", update);
    input.addEventListener("blur", function () { warn.classList.remove("show"); });
  }

  /* Password strength meter (0..4). */
  function bindStrength(inputId, fillId, labelId) {
    var input = document.getElementById(inputId);
    var fill = document.getElementById(fillId);
    var label = document.getElementById(labelId);
    if (!input || !fill || !label) return;
    var labels = ["خیلی ضعیف", "ضعیف", "متوسط", "خوب", "عالی"];
    input.addEventListener("input", function () {
      var v = input.value || "";
      var score = 0;
      if (v.length >= 8) score++;
      if (v.length >= 12) score++;
      if (/[A-Za-z]/.test(v) && /\d/.test(v)) score++;
      if (/[^A-Za-z0-9]/.test(v)) score++;
      if (!v) score = 0;
      fill.style.width = (score * 25) + "%";
      label.textContent = v ? ("قدرت رمز: " + labels[Math.max(0, score - 1 < 0 ? 0 : score)]) : "";
    });
  }

  /* Login form: loading state on submit. */
  function bindLoadingSubmit(formId) {
    var form = document.getElementById(formId);
    if (!form) return;
    form.addEventListener("submit", function () {
      var btn = form.querySelector("button[type='submit']");
      if (btn) {
        btn.classList.add("loading");
        btn.disabled = true;
      }
    });
  }

  /* Page scripts call these helpers directly as globals (CSP-safe: no eval,
     no inline event attributes are generated; the templates already use
     onclick=... handlers which resolve window functions). */
  window.apiFetch = apiFetch;
  window.readJson = readJson;
  window.showAlert = showAlert;
  window.escapeHtml = escapeHtml;
  window.fmtStatus = fmtStatus;
  window.tickHeartbeat = tickHeartbeat;

  window.herbieHelpers = {
    apiFetch: apiFetch,
    readJson: readJson,
    showAlert: showAlert,
    escapeHtml: escapeHtml,
    bindPasswordToggle: bindPasswordToggle,
    bindCapsLock: bindCapsLock,
    bindStrength: bindStrength,
    bindLoadingSubmit: bindLoadingSubmit,
  };
})();
