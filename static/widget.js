(function () {
  "use strict";

  var script = document.currentScript;
  var TOKEN_KEY = "tumar_token";
  var POLL_MS = 5000;

  function scriptOrigin() {
    try { return new URL(script.src, window.location.href).origin; } catch (e) { return window.location.origin; }
  }

  var cfg = {
    api: ((script && script.getAttribute("data-tumar-api")) || "").replace(/\/+$/, "") || (script ? scriptOrigin() : window.location.origin),
    plan: script ? script.getAttribute("data-plan") : null,
    demo: script ? script.getAttribute("data-demo") === "true" : false,
    title: (script && script.getAttribute("data-title")) || "Premium content"
  };

  var state = { pollTimer: null, tickTimer: null, invoice: null };

  var CSS = [
    ".tumar-locked:not(.tumar-unlocked){filter:blur(6px);user-select:none;pointer-events:none;opacity:.55;transition:filter .4s,opacity .4s}",
    ".tumar-unlocked{filter:none;opacity:1;transition:filter .5s,opacity .5s}",
    ".tumar-box{--tg:#d4a24c;--tg2:#f0c977;--tbg:#15130f;--tbg2:#1e1b15;--tfg:#f3ead8;--tmut:#a99d86;--tline:#3a3326;",
    "font:14px/1.5 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;color:var(--tfg);background:linear-gradient(160deg,var(--tbg2),var(--tbg));",
    "border:1px solid var(--tline);border-radius:16px;padding:22px;max-width:460px;margin:24px auto;box-shadow:0 18px 50px rgba(0,0,0,.35);box-sizing:border-box}",
    ".tumar-box *{box-sizing:border-box}",
    ".tumar-head{display:flex;align-items:center;gap:10px;margin-bottom:6px}",
    ".tumar-mark{width:26px;height:26px;flex:none}",
    ".tumar-title{font-weight:700;font-size:17px;letter-spacing:.2px}",
    ".tumar-sub{color:var(--tmut);font-size:13px;margin:0 0 14px}",
    ".tumar-plans{display:grid;gap:10px}",
    ".tumar-plan{display:flex;justify-content:space-between;align-items:center;width:100%;text-align:left;cursor:pointer;",
    "background:rgba(255,255,255,.03);color:var(--tfg);border:1px solid var(--tline);border-radius:12px;padding:12px 14px;font:inherit;transition:border-color .2s,background .2s}",
    ".tumar-plan:hover{border-color:var(--tg);background:rgba(212,162,76,.08)}",
    ".tumar-plan b{display:block;font-size:15px}",
    ".tumar-plan small{color:var(--tmut)}",
    ".tumar-price{color:var(--tg2);font-weight:700;white-space:nowrap}",
    ".tumar-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;cursor:pointer;text-decoration:none;font:600 14px/1 inherit;font-family:inherit;",
    "background:linear-gradient(180deg,var(--tg2),var(--tg));color:#1b1408;border:0;border-radius:10px;padding:11px 16px}",
    ".tumar-btn:hover{filter:brightness(1.07)}",
    ".tumar-btn[disabled]{opacity:.6;cursor:default}",
    ".tumar-ghost{background:transparent;color:var(--tg2);border:1px solid var(--tline)}",
    ".tumar-link{background:none;border:0;color:var(--tmut);text-decoration:underline;cursor:pointer;font:inherit;font-size:12px;padding:0}",
    ".tumar-qr{display:block;width:200px;height:200px;margin:6px auto 12px;border-radius:12px;background:#fff;padding:6px}",
    ".tumar-amount{text-align:center;font-size:22px;font-weight:800;color:var(--tg2)}",
    ".tumar-kzt{text-align:center;color:var(--tmut);font-size:13px;margin-bottom:12px}",
    ".tumar-row{display:flex;gap:8px;margin:8px 0}",
    ".tumar-input{flex:1;min-width:0;background:#0f0d0a;color:var(--tfg);border:1px solid var(--tline);border-radius:8px;padding:9px 10px;font:12px/1.3 ui-monospace,SFMono-Regular,Menlo,monospace}",
    ".tumar-actions{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;margin:12px 0}",
    ".tumar-warn{background:rgba(212,162,76,.1);border:1px solid rgba(212,162,76,.35);border-radius:10px;padding:10px 12px;font-size:12.5px;margin-top:12px}",
    ".tumar-label{font-size:12px;color:var(--tmut);margin-top:10px}",
    ".tumar-status{display:flex;align-items:center;justify-content:center;gap:8px;color:var(--tmut);font-size:13px;margin-top:10px}",
    ".tumar-dot{width:8px;height:8px;border-radius:50%;background:var(--tg);animation:tumar-pulse 1.4s infinite}",
    "@keyframes tumar-pulse{0%,100%{opacity:.25}50%{opacity:1}}",
    ".tumar-err{color:#ff9b8a;font-size:13px;margin-top:8px}",
    ".tumar-sep{border:0;border-top:1px solid var(--tline);margin:16px 0 12px}",
    ".tumar-badge{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;max-width:none;padding:12px 16px;margin:16px 0;border-radius:999px}",
    ".tumar-badge .tumar-title{font-size:14px}",
    ".tumar-pill{color:var(--tg2);font-weight:700}",
    ".tumar-ok{width:56px;height:56px;margin:4px auto 10px;display:block}"
  ].join("");

  function injectCss() {
    if (document.getElementById("tumar-style")) return;
    var s = document.createElement("style");
    s.id = "tumar-style";
    s.textContent = CSS;
    document.head.appendChild(s);
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }

  function svg(markup) {
    var t = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    t.setAttribute("viewBox", "0 0 32 32");
    t.setAttribute("class", "tumar-mark");
    var parts = markup;
    parts.forEach(function (p) {
      var n = document.createElementNS("http://www.w3.org/2000/svg", p[0]);
      Object.keys(p[1]).forEach(function (k) { n.setAttribute(k, p[1][k]); });
      t.appendChild(n);
    });
    return t;
  }

  function amulet() {
    return svg([
      ["path", { d: "M16 3 L28 25 H4 Z", fill: "none", stroke: "#d4a24c", "stroke-width": "2.2", "stroke-linejoin": "round" }],
      ["path", { d: "M16 10 L22 21 H10 Z", fill: "#d4a24c" }],
      ["circle", { cx: "16", cy: "28.5", r: "1.8", fill: "#f0c977" }]
    ]);
  }

  function checkmark() {
    var s = svg([
      ["circle", { cx: "16", cy: "16", r: "14", fill: "none", stroke: "#d4a24c", "stroke-width": "2" }],
      ["path", { d: "M10 16.5 L14.5 21 L22.5 12", fill: "none", stroke: "#f0c977", "stroke-width": "2.6", "stroke-linecap": "round", "stroke-linejoin": "round" }]
    ]);
    s.setAttribute("class", "tumar-ok");
    return s;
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
          var err = new Error((data && data.detail) || ("HTTP " + r.status));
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

  function zec(zat) {
    var s = (Number(zat) / 1e8).toFixed(8).replace(/0+$/, "").replace(/\.$/, "");
    return s + " ZEC";
  }

  function kzt(v) {
    return Math.round(Number(v)).toLocaleString("ru-RU") + " \u20B8";
  }

  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }

  var root, lockedSelector;

  function lockedEls() {
    return Array.prototype.slice.call(document.querySelectorAll(lockedSelector));
  }

  function lock() { lockedEls().forEach(function (n) { n.classList.add("tumar-locked"); n.classList.remove("tumar-unlocked"); }); }
  function unlock() { lockedEls().forEach(function (n) { n.classList.add("tumar-locked", "tumar-unlocked"); }); }

  function stopTimers() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    if (state.tickTimer) clearInterval(state.tickTimer);
    state.pollTimer = state.tickTimer = null;
  }

  function render(children, extraCls) {
    root.textContent = "";
    var box = el("div", "tumar-box" + (extraCls ? " " + extraCls : ""));
    children.forEach(function (c) { if (c) box.appendChild(c); });
    root.appendChild(box);
    return box;
  }

  function header(title, sub) {
    var frag = document.createDocumentFragment();
    var h = el("div", "tumar-head");
    h.appendChild(amulet());
    h.appendChild(el("div", "tumar-title", title));
    frag.appendChild(h);
    if (sub) frag.appendChild(el("p", "tumar-sub", sub));
    return frag;
  }

  function copyRow(value, label) {
    var row = el("div", "tumar-row");
    var input = el("input", "tumar-input");
    input.readOnly = true;
    input.value = value;
    input.setAttribute("aria-label", label);
    input.addEventListener("focus", function () { input.select(); });
    var btn = el("button", "tumar-btn tumar-ghost", "Copy");
    btn.type = "button";
    btn.addEventListener("click", function () {
      var done = function () { btn.textContent = "Copied"; setTimeout(function () { btn.textContent = "Copy"; }, 1500); };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(value).then(done, function () { input.select(); document.execCommand("copy"); done(); });
      } else {
        input.select(); document.execCommand("copy"); done();
      }
    });
    row.appendChild(input);
    row.appendChild(btn);
    return row;
  }

  function walletLink(uri, text, ghost) {
    var a = el("a", "tumar-btn" + (ghost ? " tumar-ghost" : ""), text);
    if (/^zcash:/.test(uri)) a.href = uri;
    a.rel = "noopener";
    return a;
  }

  function tokenForm() {
    var wrap = el("div");
    wrap.appendChild(el("hr", "tumar-sep"));
    wrap.appendChild(el("div", "tumar-label", "I already have a token"));
    var row = el("div", "tumar-row");
    var input = el("input", "tumar-input");
    input.placeholder = "Paste your access token";
    input.autocomplete = "off";
    var btn = el("button", "tumar-btn tumar-ghost", "Restore");
    btn.type = "button";
    var err = el("div", "tumar-err");
    btn.addEventListener("click", function () {
      var t = input.value.trim();
      if (!t) return;
      btn.disabled = true;
      api("POST", "/access", { token: t }).then(function (a) {
        setToken(t);
        handleAccess(a);
      }).catch(function (e) {
        err.textContent = e.status === 404 ? "This token is not known here." : e.message;
      }).then(function () { btn.disabled = false; });
    });
    row.appendChild(input);
    row.appendChild(btn);
    wrap.appendChild(row);
    wrap.appendChild(err);
    return wrap;
  }

  function showError(msg) {
    render([header(cfg.title), el("div", "tumar-err", msg), retryButton()]);
  }

  function retryButton() {
    var b = el("button", "tumar-btn tumar-ghost", "Try again");
    b.type = "button";
    b.addEventListener("click", start);
    var w = el("div", "tumar-actions");
    w.appendChild(b);
    return w;
  }

  function showPlans() {
    stopTimers();
    lock();
    var list = el("div", "tumar-plans");
    var err = el("div", "tumar-err");
    render([header(cfg.title, "Subscribe with shielded ZEC. No account, no email, no card. Your payment is private."), list, err, tokenForm()]);
    list.appendChild(el("div", "tumar-sub", "Loading plans..."));
    api("GET", "/plans").then(function (plans) {
      list.textContent = "";
      if (cfg.plan) {
        var only = plans.filter(function (p) { return String(p.id) === String(cfg.plan); });
        if (only.length) plans = only;
      }
      if (!plans.length) { list.appendChild(el("div", "tumar-sub", "No plans available yet.")); return; }
      plans.forEach(function (p) {
        var b = el("button", "tumar-plan");
        b.type = "button";
        var left = el("span");
        left.appendChild(el("b", null, p.name));
        left.appendChild(el("small", null, "every " + plural(Number(p.period_days), "day", "days")));
        b.appendChild(left);
        b.appendChild(el("span", "tumar-price", kzt(p.price_kzt)));
        b.addEventListener("click", function () { subscribe(p, b, err); });
        list.appendChild(b);
      });
    }).catch(function (e) {
      list.textContent = "";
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

  function countdown(expiresAt, node) {
    function tick() {
      var s = Math.max(0, Math.floor(expiresAt - Date.now() / 1000));
      var m = Math.floor(s / 60), r = s % 60;
      node.textContent = s > 0 ? "Invoice expires in " + m + ":" + (r < 10 ? "0" : "") + r : "Invoice expired";
    }
    tick();
    state.tickTimer = setInterval(tick, 1000);
  }

  function showCheckout(co, token, planName) {
    stopTimers();
    lock();
    state.invoice = co.invoice_code;
    var nodes = [header(planName ? "Pay for " + planName : "Complete your payment", "Scan with a Zcash wallet (Zashi, Ywallet, Zingo). The memo is already filled in.")];

    var img = el("img", "tumar-qr");
    img.alt = "Zcash payment QR code";
    img.src = cfg.api + "/qr?data=" + encodeURIComponent(co.uri);
    nodes.push(img);
    if (co.amount_zat) nodes.push(el("div", "tumar-amount", zec(co.amount_zat)));
    if (co.price_kzt) nodes.push(el("div", "tumar-kzt", "\u2248 " + kzt(co.price_kzt) + (co.rate_kzt ? " at " + kzt(co.rate_kzt) + " / ZEC" : "")));

    var actions = el("div", "tumar-actions");
    actions.appendChild(walletLink(co.uri, "Open in wallet"));
    nodes.push(actions);
    nodes.push(el("div", "tumar-label", "Payment link"));
    nodes.push(copyRow(co.uri, "Payment link"));

    if (token && co.token) {
      var warn = el("div", "tumar-warn");
      warn.appendChild(el("b", null, "Save your access token. "));
      warn.appendChild(document.createTextNode("It is the only key to this subscription. There is no account to recover it from."));
      nodes.push(warn);
      nodes.push(copyRow(token, "Access token"));
    }

    var status = el("div", "tumar-status");
    status.appendChild(el("span", "tumar-dot"));
    var statusText = el("span", null, "Waiting for payment...");
    status.appendChild(statusText);
    nodes.push(status);
    var expiry = el("div", "tumar-kzt");
    nodes.push(expiry);
    var err = el("div", "tumar-err");
    nodes.push(err);

    if (cfg.demo) {
      var sim = el("button", "tumar-btn tumar-ghost", "Demo: simulate payment");
      sim.type = "button";
      sim.addEventListener("click", function () {
        sim.disabled = true;
        api("POST", "/demo/simulate", { invoice_code: co.invoice_code }).then(function () {
          poll();
        }).catch(function (e) {
          if (e.status === 404) sim.style.display = "none";
          else { err.textContent = e.message; sim.disabled = false; }
        });
      });
      var w = el("div", "tumar-actions");
      w.appendChild(sim);
      nodes.push(w);
    }

    var cancel = el("button", "tumar-link", "Choose another plan");
    cancel.type = "button";
    cancel.addEventListener("click", function () { clearToken(); showPlans(); });
    var cw = el("div", "tumar-actions");
    cw.appendChild(cancel);
    nodes.push(cw);

    render(nodes);
    if (co.expires_at) countdown(co.expires_at, expiry);

    function poll() {
      api("GET", "/invoices/" + encodeURIComponent(co.invoice_code)).then(function (inv) {
        if (inv.status === "paid") {
          stopTimers();
          var t = getToken();
          if (t) api("POST", "/access", { token: t }).then(function (a) { handleAccess(a, true); }).catch(start);
          else start();
        } else if (inv.status === "underpaid") {
          statusText.textContent = "Received " + zec(inv.received_zat) + " of " + zec(inv.amount_zat) + ". Send the rest with the same memo.";
        } else if (inv.status === "expired") {
          stopTimers();
          statusText.textContent = "This invoice expired.";
          var again = el("button", "tumar-btn", "Get a new invoice");
          again.type = "button";
          again.addEventListener("click", function () { renew(err); });
          actions.textContent = "";
          actions.appendChild(again);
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
      var box = render([checkmark(), el("div", "tumar-amount", "Unlocked"), el("div", "tumar-kzt", "Payment confirmed. Enjoy " + (a.plan || "your plan") + ".")]);
      box.style.textAlign = "center";
      setTimeout(function () { showUnlocked(a, false); }, 2200);
      return;
    }
    var left = el("div", "tumar-head");
    left.appendChild(amulet());
    var label = el("span", "tumar-title");
    if (a.state === "grace") {
      label.appendChild(document.createTextNode("Payment overdue \u00B7 "));
      label.appendChild(el("span", "tumar-pill", "grace period"));
    } else {
      label.appendChild(document.createTextNode("Subscribed \u00B7 "));
      label.appendChild(el("span", "tumar-pill", plural(Number(a.days_left) || 0, "day", "days") + " left"));
    }
    left.appendChild(label);
    var right = el("div", "tumar-actions");
    right.style.margin = "0";
    if ((a.renew_soon || a.state === "grace") && a.renew_uri) {
      right.appendChild(walletLink(a.renew_uri, "Renew"));
      var qrBtn = el("button", "tumar-btn tumar-ghost", "Renew with QR");
      qrBtn.type = "button";
      qrBtn.addEventListener("click", function () { renew(null); });
      right.appendChild(qrBtn);
    }
    var out = el("button", "tumar-link", "Forget token");
    out.type = "button";
    out.addEventListener("click", function () { clearToken(); showPlans(); });
    right.appendChild(out);
    render([left, right], "tumar-badge");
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
      var b = el("button", "tumar-btn", "Renew subscription");
      b.type = "button";
      b.addEventListener("click", function () { renew(err); });
      acts.appendChild(b);
      var other = el("button", "tumar-link", "Choose another plan");
      other.type = "button";
      other.addEventListener("click", function () { clearToken(); showPlans(); });
      acts.appendChild(other);
      return render([header("Your " + (a.plan || "") + " subscription has expired", "Renew to unlock again. Your token stays the same."), acts, err]);
    }
    if (a.state === "expired" || a.state === "pending") {
      lock();
      var e2 = el("div", "tumar-err");
      var acts2 = el("div", "tumar-actions");
      var rb = el("button", "tumar-btn", a.state === "pending" ? "Get a new invoice" : "Renew subscription");
      rb.type = "button";
      rb.addEventListener("click", function () { renew(e2); });
      acts2.appendChild(rb);
      return render([header(cfg.title, a.state === "pending" ? "Your invoice expired before payment arrived." : "Your subscription has expired."), acts2, e2, tokenForm()]);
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
