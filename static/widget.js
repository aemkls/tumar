/* Tumar checkout widget. Self-contained: injects its own styles (Mercury night tokens inlined),
   renders only with textContent / DOM APIs, never innerHTML with server data. */
(function () {
  "use strict";

  var script = document.currentScript;
  var TOKEN_KEY = "tumar_token";
  var POLL_MS = 5000;
  var DEFAULT_TTL_S = 60 * 60;

  function scriptOrigin() {
    try { return new URL(script.src, window.location.href).origin; } catch (e) { return window.location.origin; }
  }

  var cfg = {
    api: ((script && script.getAttribute("data-tumar-api")) || "").replace(/\/+$/, "") || (script ? scriptOrigin() : window.location.origin),
    plan: script ? script.getAttribute("data-plan") : null,
    demo: script ? script.getAttribute("data-demo") === "true" : false,
    title: (script && script.getAttribute("data-title")) || "Premium content"
  };

  var state = { pollTimer: null, tickTimer: null, flashTimer: null, invoice: null };

  /* Tokens (from docs/design/mercury.md, night world):
     night #171721, night-raised #1e1e2a, on-dark #ededf3, fog #c3c3cc, slate #70707d,
     primary #5266eb, periwinkle #9cb4e8, glass rgba(175,178,206,.2), tint rgba(156,180,232,.2) */
  var CSS = [
    /* merchant content: a fading teaser while locked, full text once unlocked */
    ".tumar-locked:not(.tumar-unlocked){position:relative;max-height:21em;overflow:hidden;user-select:none;pointer-events:none;",
    "-webkit-mask-image:linear-gradient(to bottom,#000 40%,rgba(0,0,0,.25) 75%,transparent 100%);mask-image:linear-gradient(to bottom,#000 40%,rgba(0,0,0,.25) 75%,transparent 100%)}",
    ".tumar-unlocked{max-height:none;-webkit-mask-image:none;mask-image:none}",

    ".tumar-box{--tn:#171721;--tnr:#1e1e2a;--tfg:#ededf3;--tfog:#c3c3cc;--tsl:#70707d;--tpr:#5266eb;--tpw:#9cb4e8;",
    "--tgl:rgba(175,178,206,.2);--tglb:rgba(175,178,206,.36);--ttn:rgba(156,180,232,.2);--thl:rgba(237,237,243,.1);",
    "--tf:'Inter',system-ui,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;--tm:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;",
    "all:initial;display:block;box-sizing:border-box;font-family:var(--tf);font-size:14px;line-height:1.4;font-weight:360;color:var(--tfg);",
    "background:var(--tn);border-radius:16px;padding:28px;max-width:440px;margin:0 auto;text-align:left;",
    "-webkit-font-smoothing:antialiased;font-feature-settings:'cv11','ss01';font-variant-numeric:tabular-nums}",
    ".tumar-box *,.tumar-box *::before,.tumar-box *::after{box-sizing:border-box;font-family:var(--tf)}",
    ".tumar-box :focus-visible{outline:2px solid var(--tpw);outline-offset:2px}",

    /* header */
    ".tumar-head{display:flex;align-items:center;gap:12px;min-height:32px}",
    ".tumar-mark{width:22px;height:22px;flex:none;color:var(--tfg)}",
    ".tumar-title{flex:1;min-width:0;font-size:17px;font-weight:480;letter-spacing:.17px;line-height:1.25;margin:0}",
    ".tumar-sub{color:var(--tfog);font-size:14px;line-height:1.45;margin:8px 0 0}",

    /* pills: one solid indigo, everything else translucent */
    ".tumar-btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;height:40px;padding:0 20px;border:0;margin:0;",
    "border-radius:32px;font-family:var(--tf);font-size:15px;font-weight:420;line-height:1;letter-spacing:0;white-space:nowrap;",
    "text-decoration:none;cursor:pointer;background:var(--tpr);color:#fff;transition:background-color .15s,opacity .15s}",
    ".tumar-btn:hover{background:#4558dc}",
    ".tumar-btn[disabled]{opacity:.55;cursor:default}",
    ".tumar-glass{background:var(--tgl);color:var(--tfg);box-shadow:inset 0 0 0 1px var(--tglb);border-radius:40px}",
    ".tumar-glass:hover{background:rgba(175,178,206,.28)}",
    ".tumar-tint{background:var(--ttn);color:var(--tfg);border-radius:40px}",
    ".tumar-tint:hover{background:rgba(156,180,232,.28)}",
    ".tumar-sm{height:32px;padding:0 14px;font-size:13px;letter-spacing:.07px}",
    ".tumar-wide{width:100%}",
    ".tumar-link{all:unset;cursor:pointer;color:var(--tfog);font-family:var(--tf);font-size:13px;font-weight:420;",
    "text-decoration:underline;text-decoration-color:var(--tsl);text-underline-offset:3px}",
    ".tumar-link:hover{color:var(--tfg)}",

    /* plan chooser */
    ".tumar-chips{display:flex;flex-wrap:wrap;gap:8px;margin:20px 0 0;padding:0;border:0}",
    ".tumar-chip{all:unset;box-sizing:border-box;cursor:pointer;height:36px;padding:0 16px;border-radius:40px;display:inline-flex;align-items:center;",
    "font-family:var(--tf);font-size:14px;font-weight:420;color:var(--tfog);background:transparent;box-shadow:inset 0 0 0 1px var(--thl);transition:background-color .15s,color .15s}",
    ".tumar-chip:hover{color:var(--tfg);background:rgba(175,178,206,.1)}",
    ".tumar-chip[aria-checked=true]{color:var(--tfg);background:var(--ttn);box-shadow:inset 0 0 0 1px rgba(156,180,232,.45)}",
    ".tumar-chip:focus-visible{outline:2px solid var(--tpw);outline-offset:2px}",
    ".tumar-price{margin:24px 0 0}",
    ".tumar-stat{display:block;font-size:44px;font-weight:420;line-height:1.05;letter-spacing:.2px;color:var(--tfg)}",
    ".tumar-stat small{font-size:.5em;font-weight:360;color:var(--tfog);margin-left:6px;letter-spacing:.2px}",
    ".tumar-cap{display:block;margin-top:8px;color:var(--tfog);font-size:13px;line-height:1.45}",
    ".tumar-cta{margin-top:20px}",

    /* checkout */
    ".tumar-pay{display:grid;grid-template-columns:148px minmax(0,1fr);gap:20px;align-items:center;margin-top:24px}",
    ".tumar-qrtile{background:#fff;border-radius:12px;padding:8px;width:148px;height:148px}",
    ".tumar-qr{display:block;width:132px;height:132px;image-rendering:pixelated}",
    ".tumar-amount{display:block;white-space:nowrap;font-size:22px;font-weight:420;line-height:1.1;letter-spacing:.2px;word-break:break-word}",
    ".tumar-amount small{font-size:15px;font-weight:360;color:var(--tfog);margin-left:4px}",
    ".tumar-kzt{display:block;margin-top:6px;color:var(--tfog);font-size:13px}",
    ".tumar-status{display:flex;align-items:center;gap:8px;margin-top:18px;font-size:14px;font-weight:420}",
    ".tumar-dot{width:7px;height:7px;border-radius:50%;flex:none;background:var(--tfog)}",
    ".tumar-dot.is-wait{animation:tumar-pulse 1.6s ease-in-out infinite}",
    ".tumar-dot.is-confirm{background:var(--tpw);animation:tumar-pulse .9s ease-in-out infinite}",
    ".tumar-dot.is-paid{background:#7fcfa4}",
    ".tumar-dot.is-off{background:var(--tsl)}",
    "@keyframes tumar-pulse{0%,100%{opacity:.3}50%{opacity:1}}",
    ".tumar-track{height:2px;border-radius:2px;background:var(--thl);margin-top:14px;margin-bottom:4px;overflow:hidden}",
    ".tumar-fill{height:100%;width:100%;background:var(--tpw);transform-origin:left center;transition:transform 1s linear}",
    ".tumar-time{display:block;margin-top:4px;color:var(--tsl);font-size:12px;letter-spacing:.24px}",
    ".tumar-actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:24px}",
    ".tumar-hint{color:var(--tfog);font-size:13px;line-height:1.45;margin:12px 0 0}",

    /* token block */
    ".tumar-keep{background:var(--tnr);border-radius:12px;padding:16px;margin-top:24px}",
    ".tumar-keep b{display:block;font-weight:480;font-size:14px;color:var(--tfg)}",
    ".tumar-keep p{margin:4px 0 0;color:var(--tfog);font-size:13px;line-height:1.45}",
    ".tumar-row{display:flex;gap:8px;margin-top:12px;align-items:center}",
    ".tumar-input{all:unset;box-sizing:border-box;flex:1;min-width:0;height:36px;padding:0 14px;border-radius:32px;",
    "background:rgba(0,0,0,.28);box-shadow:inset 0 0 0 1px var(--thl);color:var(--tfg);font:12px/36px var(--tm);",
    "white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
    ".tumar-input::placeholder{color:var(--tsl);font-family:var(--tf);font-size:13px}",
    ".tumar-input:focus{box-shadow:inset 0 0 0 1px var(--tpw)}",

    /* restore + footer */
    ".tumar-sep{height:1px;background:var(--thl);border:0;margin:24px 0 0}",
    ".tumar-restore{margin-top:16px}",
    ".tumar-restore summary{cursor:pointer;list-style:none;color:var(--tfog);font-size:13px;font-weight:420;display:inline-flex;align-items:center;gap:8px}",
    ".tumar-restore summary::-webkit-details-marker{display:none}",
    ".tumar-restore summary::before{content:'';width:6px;height:6px;border-right:1.5px solid currentColor;border-bottom:1.5px solid currentColor;transform:rotate(-45deg);transition:transform .15s}",
    ".tumar-restore[open] summary::before{transform:rotate(45deg)}",
    ".tumar-restore summary:hover{color:var(--tfg)}",
    ".tumar-foot{display:flex;align-items:center;gap:8px;margin-top:20px;color:var(--tsl);font-size:12px;letter-spacing:.24px}",
    ".tumar-foot .tumar-mark{width:13px;height:13px;color:var(--tsl)}",
    ".tumar-err{color:#f0a9b0;font-size:13px;line-height:1.45;margin-top:10px}",
    ".tumar-err:empty{display:none}",

    /* paid moment */
    ".tumar-done{text-align:center;padding:12px 0 4px}",
    ".tumar-ok{width:48px;height:48px;display:block;margin:0 auto 16px;color:var(--tfg)}",
    ".tumar-done .tumar-amount{font-size:28px;white-space:normal}",
    ".tumar-done .tumar-status{justify-content:center;margin-top:10px}",

    /* subscribed bar */
    ".tumar-badge{display:flex;align-items:center;gap:16px;flex-wrap:wrap;padding:14px 16px 14px 20px;max-width:none}",
    ".tumar-badge .tumar-head{flex:1;min-width:200px}",
    ".tumar-badge .tumar-title{font-size:15px}",
    ".tumar-meta{display:block;color:var(--tfog);font-size:13px;font-weight:360;margin-top:2px;letter-spacing:0}",
    ".tumar-badge .tumar-actions{margin:0}",

    "@media (max-width:420px){.tumar-box{padding:20px;border-radius:14px}.tumar-pay{grid-template-columns:1fr;justify-items:center;text-align:center;gap:20px}",
    ".tumar-pay .tumar-qrtile{width:196px;height:196px}.tumar-pay .tumar-qr{width:180px;height:180px}.tumar-pay .tumar-status{justify-content:center}.tumar-pay>div:last-child{width:100%}.tumar-stat{font-size:38px}",
    ".tumar-actions .tumar-btn{flex:1 1 auto}}",
    "@media (prefers-reduced-motion:reduce){.tumar-box *{animation:none!important;transition:none!important}.tumar-dot.is-wait,.tumar-dot.is-confirm{opacity:1}}"
  ].join("");

  function injectCss() {
    if (!document.getElementById("tumar-style")) {
      var s = document.createElement("style");
      s.id = "tumar-style";
      s.textContent = CSS;
      document.head.appendChild(s);
    }
    var hasInter = Array.prototype.some.call(document.querySelectorAll("link[href]"), function (l) {
      return /family=Inter[:&]/.test(l.getAttribute("href") || "");
    });
    if (!hasInter && !document.getElementById("tumar-font")) {
      var l = document.createElement("link");
      l.id = "tumar-font";
      l.rel = "stylesheet";
      l.href = "https://fonts.googleapis.com/css2?family=Inter:wght@300..600&display=swap";
      document.head.appendChild(l);
    }
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }

  function button(text, cls, onClick) {
    var b = el("button", "tumar-btn" + (cls ? " " + cls : ""), text);
    b.type = "button";
    if (onClick) b.addEventListener("click", onClick);
    return b;
  }

  var SVGNS = "http://www.w3.org/2000/svg";
  function svg(parts, cls) {
    var t = document.createElementNS(SVGNS, "svg");
    t.setAttribute("viewBox", "0 0 32 32");
    t.setAttribute("fill", "none");
    t.setAttribute("aria-hidden", "true");
    t.setAttribute("class", cls || "tumar-mark");
    parts.forEach(function (p) {
      var n = document.createElementNS(SVGNS, p[0]);
      Object.keys(p[1]).forEach(function (k) { n.setAttribute(k, p[1][k]); });
      t.appendChild(n);
    });
    return t;
  }

  /* the Tumar mark, same paths as static/tumar-mark.svg */
  function amulet() {
    return svg([
      ["path", { d: "M16 3 L29 27 H3 Z", stroke: "currentColor", "stroke-width": "2.2", "stroke-linejoin": "round" }],
      ["path", { d: "M16 11 L23 24 H9 Z", fill: "currentColor" }],
      ["path", { d: "M16 3 V0.5", stroke: "currentColor", "stroke-width": "2.2", "stroke-linecap": "round" }]
    ]);
  }

  function checkmark() {
    return svg([
      ["circle", { cx: "16", cy: "16", r: "14.5", stroke: "currentColor", "stroke-width": "1.2", opacity: ".5" }],
      ["path", { d: "M10.5 16.5 L14.5 20.5 L21.5 12.5", stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round" }]
    ], "tumar-ok");
  }

  function api(method, path, body) {
    var opts = { method: method, headers: {} };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(cfg.api + path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) {
          var err = new Error((data && typeof data.detail === "string" && data.detail) || ("HTTP " + r.status));
          err.status = r.status;
          throw err;
        }
        return data;
      });
    });
  }

  function getToken() { try { return localStorage.getItem(TOKEN_KEY); } catch (e) { return null; } }
  function setToken(t) { try { localStorage.setItem(TOKEN_KEY, t); } catch (e) {} }
  function clearToken() { try { localStorage.removeItem(TOKEN_KEY); } catch (e) {} }

  function zecNum(zat) {
    return (Number(zat) / 1e8).toFixed(8).replace(/0+$/, "").replace(/\.$/, "");
  }
  function zec(zat) { return zecNum(zat) + " ZEC"; }

  function kzt(v) {
    return Math.round(Number(v)).toLocaleString("ru-RU") + " \u20B8";
  }

  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }

  /* "1 234 ₸" with the currency sign set smaller, built with DOM nodes only */
  function stat(cls, value, unit) {
    var s = el("span", cls, value);
    s.appendChild(el("small", null, unit));
    return s;
  }

  var root, lockedSelector;

  function lockedEls() {
    return Array.prototype.slice.call(document.querySelectorAll(lockedSelector));
  }

  function lock() { lockedEls().forEach(function (n) { n.classList.add("tumar-locked"); n.classList.remove("tumar-unlocked"); }); }
  function unlock() { lockedEls().forEach(function (n) { n.classList.add("tumar-locked", "tumar-unlocked"); }); }

  function stopTimers() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    if (state.tickTimer) clearInterval(state.tickTimer);
    if (state.flashTimer) clearTimeout(state.flashTimer);
    state.pollTimer = state.tickTimer = state.flashTimer = null;
  }

  function footer() {
    var f = el("div", "tumar-foot");
    f.appendChild(amulet());
    f.appendChild(el("span", null, "Secured by Tumar \u00B7 shielded ZEC"));
    return f;
  }

  function render(children, extraCls, noFooter) {
    root.textContent = "";
    var box = el("div", "tumar-box" + (extraCls ? " " + extraCls : ""));
    box.setAttribute("role", "region");
    box.setAttribute("aria-label", "Tumar checkout");
    children.forEach(function (c) { if (c) box.appendChild(c); });
    if (!noFooter) box.appendChild(footer());
    root.appendChild(box);
    return box;
  }

  function header(title, sub, aside) {
    var frag = document.createDocumentFragment();
    var h = el("div", "tumar-head");
    h.appendChild(amulet());
    var ht = el("div", "tumar-title", title);
    ht.setAttribute("role", "heading");
    ht.setAttribute("aria-level", "2");
    h.appendChild(ht);
    if (aside) h.appendChild(aside);
    frag.appendChild(h);
    if (sub) frag.appendChild(el("p", "tumar-sub", sub));
    return frag;
  }

  function copyText(value, input) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(value).catch(function () {
        if (input) { input.select(); document.execCommand("copy"); }
      });
    }
    if (input) { input.select(); document.execCommand("copy"); }
    return Promise.resolve();
  }

  function copyButton(value, label, cls, input) {
    var b = button(label, cls);
    b.addEventListener("click", function () {
      copyText(value, input).then(function () {
        b.textContent = "Copied";
        setTimeout(function () { b.textContent = label; }, 1500);
      });
    });
    return b;
  }

  function copyRow(value, label) {
    var row = el("div", "tumar-row");
    var input = el("input", "tumar-input");
    input.readOnly = true;
    input.value = value;
    input.setAttribute("aria-label", label);
    input.addEventListener("focus", function () { input.select(); });
    row.appendChild(input);
    row.appendChild(copyButton(value, "Copy", "tumar-glass tumar-sm", input));
    return row;
  }

  function walletLink(uri, text, cls) {
    var a = el("a", "tumar-btn" + (cls ? " " + cls : ""), text);
    if (/^zcash:/.test(uri)) a.href = uri;
    a.rel = "noopener";
    return a;
  }

  function tokenForm() {
    var d = el("details", "tumar-restore");
    d.appendChild(el("summary", null, "I already have an access token"));
    var row = el("div", "tumar-row");
    var input = el("input", "tumar-input");
    input.placeholder = "Paste your access token";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.setAttribute("aria-label", "Access token");
    var btn = button("Restore", "tumar-glass tumar-sm");
    var err = el("div", "tumar-err");
    function go() {
      var t = input.value.trim();
      if (!t) return;
      btn.disabled = true;
      api("POST", "/access", { token: t }).then(function (a) {
        setToken(t);
        handleAccess(a);
      }).catch(function (e) {
        err.textContent = e.status === 404 ? "This token is not known here. Check that you copied all of it." : e.message;
      }).then(function () { btn.disabled = false; });
    }
    btn.addEventListener("click", go);
    input.addEventListener("keydown", function (e) { if (e.key === "Enter") go(); });
    row.appendChild(input);
    row.appendChild(btn);
    d.appendChild(row);
    d.appendChild(err);
    var wrap = document.createDocumentFragment();
    wrap.appendChild(el("hr", "tumar-sep"));
    wrap.appendChild(d);
    return wrap;
  }

  function showError(msg) {
    var acts = el("div", "tumar-actions");
    acts.appendChild(button("Try again", "tumar-glass", start));
    render([header(cfg.title), el("div", "tumar-err", msg), acts]);
  }

  function showPlans() {
    stopTimers();
    lock();
    var chips = el("div", "tumar-chips");
    chips.setAttribute("role", "radiogroup");
    chips.setAttribute("aria-label", "Plan");
    var price = el("div", "tumar-price");
    var cta = button("Continue to payment", "tumar-wide tumar-cta");
    cta.disabled = true;
    var err = el("div", "tumar-err");
    var selected = null;

    render([header(cfg.title, "Pay in shielded ZEC. No account, email or card."),
      chips, price, cta, err, tokenForm()]);
    price.appendChild(el("span", "tumar-cap", "Loading plans\u2026"));

    function choose(p, chip) {
      selected = p;
      Array.prototype.forEach.call(chips.children, function (c) {
        c.setAttribute("aria-checked", c === chip ? "true" : "false");
        c.tabIndex = c === chip ? 0 : -1;
      });
      price.textContent = "";
      price.appendChild(stat("tumar-stat", Math.round(Number(p.price_kzt)).toLocaleString("ru-RU"), "\u20B8"));
      price.appendChild(el("span", "tumar-cap",
        "for " + plural(Number(p.period_days), "day", "days") + ". Charged in ZEC at today\u2019s rate, shown on the next step."));
      cta.disabled = false;
      cta.textContent = "Continue with " + p.name;
    }

    cta.addEventListener("click", function () { if (selected) subscribe(selected, cta, err); });

    api("GET", "/plans").then(function (plans) {
      price.textContent = "";
      if (cfg.plan) {
        var only = plans.filter(function (p) { return String(p.id) === String(cfg.plan); });
        if (only.length) plans = only;
      }
      if (!plans.length) { price.appendChild(el("span", "tumar-cap", "No plans are available yet.")); return; }
      var chipEls = plans.map(function (p) {
        var c = el("button", "tumar-chip", p.name);
        c.type = "button";
        c.setAttribute("role", "radio");
        c.addEventListener("click", function () { choose(p, c); });
        chips.appendChild(c);
        return c;
      });
      chips.addEventListener("keydown", function (e) {
        var i = chipEls.indexOf(document.activeElement);
        if (i < 0) return;
        var d = (e.key === "ArrowRight" || e.key === "ArrowDown") ? 1 : (e.key === "ArrowLeft" || e.key === "ArrowUp") ? -1 : 0;
        if (!d) return;
        e.preventDefault();
        var n = (i + d + chipEls.length) % chipEls.length;
        chipEls[n].focus();
        chipEls[n].click();
      });
      if (plans.length === 1) chips.style.display = "none";
      var mid = plans.length > 2 ? 1 : 0;
      choose(plans[mid], chipEls[mid]);
    }).catch(function (e) {
      price.textContent = "";
      err.textContent = "Could not load plans: " + e.message;
    });
  }

  function subscribe(plan, btn, err) {
    btn.disabled = true;
    api("POST", "/subscribe", { plan_id: plan.id }).then(function (co) {
      setToken(co.token);
      showCheckout(co, co.token, plan.name);
    }).catch(function (e) {
      btn.disabled = false;
      err.textContent = e.message;
    });
  }

  function countdown(expiresAt, fill, label) {
    var first = Math.max(1, expiresAt - Date.now() / 1000);
    var total = first <= DEFAULT_TTL_S ? DEFAULT_TTL_S : first;
    function tick() {
      var s = Math.max(0, Math.floor(expiresAt - Date.now() / 1000));
      var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
      var mm = (h ? (m < 10 ? "0" : "") : "") + m;
      label.textContent = s > 0 ? "Invoice expires in " + (h ? h + ":" : "") + mm + ":" + (r < 10 ? "0" : "") + r : "Invoice expired";
      fill.style.transform = "scaleX(" + Math.min(1, s / total).toFixed(4) + ")";
    }
    tick();
    state.tickTimer = setInterval(tick, 1000);
  }

  function setStatus(dot, text, kind, msg) {
    dot.className = "tumar-dot is-" + kind;
    text.textContent = msg;
  }

  function showCheckout(co, token, planName) {
    stopTimers();
    lock();
    state.invoice = co.invoice_code;

    var change = button("Change plan", "tumar-glass tumar-sm", function () { clearToken(); showPlans(); });
    var nodes = [header(planName ? "Pay for " + planName : "Complete your payment", null, change)];

    var pay = el("div", "tumar-pay");
    var tile = el("div", "tumar-qrtile");
    var img = el("img", "tumar-qr");
    img.alt = "Zcash payment QR code";
    img.width = 132; img.height = 132;
    img.src = cfg.api + "/qr?data=" + encodeURIComponent(co.uri);
    tile.appendChild(img);
    pay.appendChild(tile);

    var info = el("div");
    if (co.amount_zat) info.appendChild(stat("tumar-amount", zecNum(co.amount_zat), "ZEC"));
    if (co.price_kzt) info.appendChild(el("span", "tumar-kzt", "\u2248 " + kzt(co.price_kzt)));
    if (co.rate_kzt) info.appendChild(el("span", "tumar-time", "at " + kzt(co.rate_kzt) + " per ZEC"));
    var status = el("div", "tumar-status");
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    var dot = el("span", "tumar-dot is-wait");
    var statusText = el("span", null, "Waiting for payment");
    status.appendChild(dot);
    status.appendChild(statusText);
    info.appendChild(status);
    var track = el("div", "tumar-track");
    var fill = el("div", "tumar-fill");
    track.appendChild(fill);
    var expiry = el("span", "tumar-time");
    if (co.expires_at) { info.appendChild(track); info.appendChild(expiry); }
    pay.appendChild(info);
    nodes.push(pay);

    var actions = el("div", "tumar-actions");
    actions.appendChild(walletLink(co.uri, "Open in wallet"));
    actions.appendChild(copyButton(co.uri, "Copy payment link", "tumar-glass"));
    nodes.push(actions);
    nodes.push(el("p", "tumar-hint", "Scan with Zashi, Ywallet or Zingo. The memo is already filled in, so the payment finds this invoice on its own."));

    if (token && co.token) {
      var keep = el("div", "tumar-keep");
      keep.appendChild(el("b", null, "Save your access token"));
      keep.appendChild(el("p", null, "It is the only key to this subscription. There is no account to recover it from."));
      keep.appendChild(copyRow(token, "Access token"));
      nodes.push(keep);
    }

    var err = el("div", "tumar-err");
    nodes.push(err);

    if (cfg.demo) {
      var sim = button("Simulate payment (demo)", "tumar-tint tumar-sm");
      sim.addEventListener("click", function () {
        sim.disabled = true;
        setStatus(dot, statusText, "confirm", "Confirming");
        api("POST", "/demo/simulate", { invoice_code: co.invoice_code }).then(function () {
          poll();
        }).catch(function (e) {
          setStatus(dot, statusText, "wait", "Waiting for payment");
          if (e.status === 404) sim.style.display = "none";
          else { err.textContent = e.message; sim.disabled = false; }
        });
      });
      var w = el("div", "tumar-actions");
      w.style.marginTop = "16px";
      w.appendChild(sim);
      nodes.push(w);
    }

    render(nodes);
    if (co.expires_at) countdown(co.expires_at, fill, expiry);

    function poll() {
      api("GET", "/invoices/" + encodeURIComponent(co.invoice_code)).then(function (inv) {
        if (inv.status === "paid") {
          stopTimers();
          setStatus(dot, statusText, "paid", "Paid");
          var t = getToken();
          if (t) api("POST", "/access", { token: t }).then(function (a) { handleAccess(a, true); }).catch(start);
          else start();
        } else if (inv.status === "underpaid") {
          setStatus(dot, statusText, "confirm", "Received " + zec(inv.received_zat) + " of " + zec(inv.amount_zat) + ". Send the rest with the same memo.");
        } else if (inv.status === "expired") {
          stopTimers();
          setStatus(dot, statusText, "off", "This invoice expired");
          actions.textContent = "";
          actions.appendChild(button("Get a new invoice", null, function () { renew(err); }));
        }
      }).catch(function (e) { err.textContent = e.message; });
    }
    state.pollTimer = setInterval(poll, POLL_MS);
  }

  function renew(errNode) {
    var t = getToken();
    if (!t) return showPlans();
    api("POST", "/renew", { token: t }).then(function (co) { showCheckout(co, null, null); })
      .catch(function (e) { if (errNode) errNode.textContent = e.message; else showError(e.message); });
  }

  function showUnlocked(a, justPaid) {
    stopTimers();
    unlock();
    if (justPaid) {
      var done = el("div", "tumar-done");
      done.setAttribute("role", "status");
      done.appendChild(checkmark());
      done.appendChild(el("span", "tumar-amount", "Paid"));
      var st = el("div", "tumar-status");
      st.appendChild(el("span", "tumar-dot is-paid"));
      st.appendChild(el("span", null, (a.plan || "Your plan") + " is open. The full text is below."));
      done.appendChild(st);
      render([done]);
      state.flashTimer = setTimeout(function () { showUnlocked(a, false); }, 2600);
      return;
    }
    var left = el("div", "tumar-head");
    left.appendChild(amulet());
    var label = el("div", "tumar-title");
    var meta;
    if (a.state === "grace") {
      label.appendChild(document.createTextNode("Payment overdue"));
      meta = "Grace period. Renew to keep " + (a.plan || "your plan") + " open.";
    } else {
      label.appendChild(document.createTextNode("Subscribed to " + (a.plan || "your plan")));
      meta = plural(Number(a.days_left) || 0, "day", "days") + " left, paid in shielded ZEC";
    }
    label.appendChild(el("span", "tumar-meta", meta));
    left.appendChild(label);
    var right = el("div", "tumar-actions");
    if ((a.renew_soon || a.state === "grace") && a.renew_uri) {
      right.appendChild(walletLink(a.renew_uri, "Renew", "tumar-sm"));
      right.appendChild(button("Renew with QR", "tumar-glass tumar-sm", function () { renew(null); }));
    }
    right.appendChild(button("Forget token", "tumar-glass tumar-sm", function () { clearToken(); showPlans(); }));
    render([left, right], "tumar-badge", true);
  }

  function handleAccess(a, justPaid) {
    if (a.active) return showUnlocked(a, justPaid);
    if (a.state === "pending" && a.renew_invoice) {
      return api("GET", "/invoices/" + encodeURIComponent(a.renew_invoice)).then(function (inv) {
        showCheckout({ token: getToken(), invoice_code: inv.code, amount_zat: inv.amount_zat, expires_at: inv.expires_at, uri: a.renew_uri },
          getToken(), a.plan);
      }).catch(function () { showPlans(); });
    }
    if (a.state === "expired" && a.renew_uri) {
      lock();
      var err = el("div", "tumar-err");
      var acts = el("div", "tumar-actions");
      acts.appendChild(button("Renew subscription", null, function () { renew(err); }));
      acts.appendChild(button("Choose another plan", "tumar-glass", function () { clearToken(); showPlans(); }));
      return render([header("Your " + (a.plan ? a.plan + " " : "") + "subscription has expired", "Renew to open the full text again. Your token stays the same."), acts, err]);
    }
    if (a.state === "expired" || a.state === "pending") {
      lock();
      var e2 = el("div", "tumar-err");
      var acts2 = el("div", "tumar-actions");
      acts2.appendChild(button(a.state === "pending" ? "Get a new invoice" : "Renew subscription", null, function () { renew(e2); }));
      return render([header(cfg.title, a.state === "pending" ? "Your invoice expired before the payment arrived." : "Your subscription has expired."), acts2, e2, tokenForm()]);
    }
    clearToken();
    showPlans();
  }

  function start() {
    stopTimers();
    var t = getToken();
    if (!t) return showPlans();
    api("POST", "/access", { token: t }).then(function (a) { handleAccess(a); }).catch(function (e) {
      if (e.status === 404) { clearToken(); showPlans(); } else showError("Could not reach the billing server: " + e.message);
    });
  }

  function init() {
    injectCss();
    root = document.getElementById("tumar-paywall");
    if (!root) {
      root = el("div");
      root.id = "tumar-paywall";
      document.body.appendChild(root);
    }
    lockedSelector = root.getAttribute("data-locked-selector") || ".premium";
    lock();
    start();
  }

  window.Tumar = { refresh: function () { start(); }, logout: function () { clearToken(); showPlans(); } };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
