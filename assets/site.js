/* Home Cost Pulse - page behaviour: calculators, bill check, map, charts, sortable tables. No dependencies. */
(function () {
  'use strict';

  function $$(sel, ctx) { return Array.prototype.slice.call((ctx || document).querySelectorAll(sel)); }
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  var DATA = null;
  var dataEl = document.getElementById('hcp-data');
  if (dataEl) { try { DATA = JSON.parse(dataEl.textContent); } catch (e) { DATA = null; } }

  /* ---------- calculators ---------- */
  var C = window.HCPCalc;

  function roundFor(kind, n) {
    var d = kind === 'coverage' ? 1 : 2;
    var f = Math.pow(10, d);
    return Math.round(n * f) / f;
  }

  function readValues(form, units) {
    var v = {};
    $$('input, select', form).forEach(function (inp) {
      if (!inp.name || inp.name === 'units') return;
      if (inp.type === 'checkbox') { v[inp.name] = inp.checked; return; }
      if (inp.tagName === 'SELECT') { v[inp.name] = inp.value; return; }
      var n = parseFloat(inp.value);
      if (!isFinite(n)) n = 0;
      var kind = inp.getAttribute('data-kind');
      v[inp.name] = kind ? C.toUS(kind, n, units) : n;
    });
    return v;
  }

  function render(box, r) {
    var html = '<dl class="lines">';
    r.lines.forEach(function (l) { html += '<div class="line"><dt>' + esc(l[0]) + '</dt><dd>' + esc(l[1]) + '</dd></div>'; });
    html += '</dl><p class="total"><span>' + esc(r.total[0]) + '</span><strong>' + esc(r.total[1]) + '</strong></p>';
    if (r.extra && r.extra.length) {
      html += '<dl class="lines extra">';
      r.extra.forEach(function (l) { html += '<div class="line"><dt>' + esc(l[0]) + '</dt><dd>' + esc(l[1]) + '</dd></div>'; });
      html += '</dl>';
    }
    (r.notes || []).forEach(function (n) { html += '<p class="note">' + esc(n) + '</p>'; });
    box.innerHTML = html;
  }

  function setUnits(form, next) {
    var prev = form.getAttribute('data-units') || 'us';
    if (prev !== next) {
      $$('input[data-kind]', form).forEach(function (inp) {
        var kind = inp.getAttribute('data-kind');
        var n = parseFloat(inp.value);
        if (!isFinite(n)) return;
        inp.value = roundFor(kind, C.fromUS(kind, C.toUS(kind, n, prev), next));
      });
    }
    $$('.unit[data-kind]', form).forEach(function (s) { s.textContent = C.unitLabel(s.getAttribute('data-kind'), next); });
    form.setAttribute('data-units', next);
  }

  function applyState(form, code) {
    if (!DATA || !DATA[code]) return;
    var s = DATA[code];
    $$('[data-bind]', form).forEach(function (inp) {
      var val = s[inp.getAttribute('data-bind')];
      if (val === null || val === undefined) val = inp.getAttribute('data-default');
      if (val !== null && val !== undefined && val !== '') inp.value = val;
    });
  }

  function initCalc(form) {
    var id = form.getAttribute('data-calc');
    var box = document.querySelector('[data-receipt-for="' + id + '"]');
    if (!C || !box) return;
    var params = new URLSearchParams(window.location.search);

    // Fields with data-when="basis=tariff" show only while that choice is selected.
    function toggleFields() {
      $$('[data-when]', form).forEach(function (el) {
        var w = el.getAttribute('data-when').split('='), src = form.elements[w[0]];
        el.hidden = !(src && src.value === w[1]);
      });
    }

    function update() {
      toggleFields();
      var units = form.getAttribute('data-units') || 'us';
      try { render(box, C.compute(id, readValues(form, units), units)); } catch (e) { /* keep last result */ }
    }

    $$('select[data-sets]', form).forEach(function (sel) {
      sel.addEventListener('change', function () {
        if (sel.value === 'custom') return;
        var target = form.elements[sel.getAttribute('data-sets')];
        if (!target) return;
        var kind = target.getAttribute('data-kind');
        var n = parseFloat(sel.value);
        target.value = kind ? roundFor(kind, C.fromUS(kind, n, form.getAttribute('data-units') || 'us')) : n;
      });
    });

    var stateSel = form.querySelector('select[data-role="state"]');
    if (stateSel) {
      // State links use #state=XX so search engines don't crawl one copy of each calculator per state;
      // old ?state=XX links keep working.
      var hash = new URLSearchParams(window.location.hash.replace(/^#/, ''));
      var q = (hash.get('state') || params.get('state') || '').toUpperCase();
      if (q && DATA && DATA[q]) stateSel.value = q;
      applyState(form, stateSel.value);
      stateSel.addEventListener('change', function () { applyState(form, stateSel.value); });
    }

    var unitsSel = form.elements.units;
    if (unitsSel) {
      form.setAttribute('data-units', 'us');
      if (params.get('units') === 'metric') unitsSel.value = 'metric';
      setUnits(form, unitsSel.value);
      unitsSel.addEventListener('change', function () { setUnits(form, unitsSel.value); });
    }

    form.addEventListener('input', update);
    form.addEventListener('change', update);
    form.addEventListener('submit', function (e) { e.preventDefault(); update(); });
    update();
  }

  $$('form.calc[data-calc]').forEach(initCalc);

  /* ---------- bill check: your bill against the average home, same place, same month ---------- */
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  function monthName(p) { return MONTHS[parseInt(p.slice(5), 10) - 1] + ' ' + p.slice(0, 4); }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function row(dl, a, b) { var d = el('div', 'line'); d.appendChild(el('dt', '', a)); d.appendChild(el('dd', '', b)); dl.appendChild(d); }

  /* The price-against-usage chart: moves every state to the chosen month and adds the visitor's home. */
  function initLines(D) {
    var fig = document.querySelector('[data-lines]');
    if (!fig) return null;
    var svg = fig.querySelector('svg'), v = svg.getAttribute('data-scale').split(',').map(Number);
    var when = fig.querySelector('[data-lines-when]'), play = fig.querySelector('[data-lines-play]');
    var you = svg.querySelector('.home-dot'), last = null, timer = null, F = C.format;
    function X(k) { return v[4] + v[5] * Math.log(k / v[0]) / Math.log(v[1] / v[0]); }
    function Y(p) { return v[6] + v[7] * (1 - Math.log(p / v[2]) / Math.log(v[3] / v[2])); }
    function clamp(n, a, b) { return Math.max(a, Math.min(b, n)); }
    function move(period, code, home) {
      var at = D.months.indexOf(period);
      when.textContent = 'Average home in ' + monthName(period);
      $$('.pd', svg).forEach(function (g) {
        var c = g.getAttribute('data-c'), s = D.places[c];
        if (!s) return;
        var price = s.b[at] / s.k[at] * 100;
        g.style.transform = 'translate(' + X(s.k[at]).toFixed(1) + 'px,' + Y(price).toFixed(1) + 'px)';
        g.setAttribute('data-tip', s.n + '|' + F.money0(s.b[at]) + ' in ' + monthName(period) + '|' + F.num(s.k[at]) + ' kWh at ' + price.toFixed(1) + '¢');
        g.classList.toggle('on', c === code && code !== 'US');
      });
      if (home) {
        var x = clamp(X(home.kwh), v[4] + 9, v[4] + v[5] - 9), y = clamp(Y(home.price), v[6] + 9, v[6] + v[7] - 9);
        you.style.transform = 'translate(' + x.toFixed(1) + 'px,' + y.toFixed(1) + 'px)';
        var label = you.querySelector('text'), left = x > v[4] + v[5] - 70;
        label.setAttribute('x', left ? -14 : 14);
        label.setAttribute('text-anchor', left ? 'end' : 'start');
        you.setAttribute('data-tip', 'Your home|' + F.money0(home.bill) + '|' + F.num(home.kwh) + ' kWh at ' + home.price.toFixed(1) + '¢');
      }
      you.toggleAttribute('hidden', !home);
    }
    function stop() { if (timer) { clearInterval(timer); timer = null; play.textContent = 'Play 12 months'; } }
    play.hidden = false;
    play.addEventListener('click', function () {
      if (timer) { stop(); move.apply(null, last); return; }
      var i = 0;
      play.textContent = 'Stop';
      move(D.months[0], last[1], null);
      timer = setInterval(function () {
        i += 1;
        if (i >= D.months.length) { stop(); move.apply(null, last); return; }
        move(D.months[i], last[1], null);
      }, 1100);
      if (typeof window.gtag === 'function') window.gtag('event', 'state_chart_play');
    });
    return function (period, code, home) { stop(); last = [period, code, home]; move(period, code, home); };
  }

  function initCheck(form) {
    var src = document.getElementById('hcp-check'), box = document.querySelector('[data-check-result]');
    if (!src || !box || !C) return;
    var D, F = C.format;
    try { D = JSON.parse(src.textContent); } catch (e) { return; }
    var month = form.elements.month, state = form.elements.state;
    // Start on last month, which is usually the bill in hand. Older data stands in for months EIA has not published.
    var prev = ('0' + (((new Date()).getMonth() + 11) % 12 + 1)).slice(-2);
    for (var i = 0; i < month.options.length; i++) if (month.options[i].value.slice(5) === prev) month.selectedIndex = i;
    var chart = initLines(D);
    // A bill typed on another page follows the visitor to the chart. It stays in this browser tab and is never sent.
    if (chart) {
      try {
        var kept = JSON.parse(sessionStorage.getItem('hcp-bill') || 'null');
        if (kept && D.places[kept.s] && D.months.indexOf(kept.m) >= 0) {
          state.value = kept.s; month.value = kept.m; form.elements.bill.value = kept.b; form.elements.kwh.value = kept.k;
        }
      } catch (e) { /* no storage: start empty */ }
    }

    function bar(label, value, max, cls) {
      var r = el('div', 'vs ' + cls), track = el('div', 'vs-track'), fill = el('div', 'vs-fill');
      fill.style.width = Math.max(value / max * 100, 1) + '%';
      track.appendChild(fill);
      r.appendChild(el('span', 'vs-label', label)); r.appendChild(track); r.appendChild(el('strong', 'vs-value', F.money0(value)));
      return r;
    }

    var shown = '';
    function update() {
      var code = state.value, s = D.places[code];
      if (!s) return;
      // Leaving a field fires 'change' with the same values. Redrawing then would replace a link while it is being clicked.
      var now0 = [code, month.value, form.elements.bill.value, form.elements.kwh.value].join('|');
      if (now0 === shown) return;
      shown = now0;
      var at = D.months.indexOf(month.value), avg = s.b[at], avgKwh = s.k[at];
      var place = code === 'US' ? 'U.S.' : s.n, when = monthName(month.value);
      var bill = parseFloat(form.elements.bill.value), kwh = parseFloat(form.elements.kwh.value);
      box.textContent = '';
      if (chart) chart(month.value, code, bill > 0 && kwh > 0 ? { kwh: kwh, price: bill / kwh * 100, bill: bill } : null);
      try { if (bill > 0) sessionStorage.setItem('hcp-bill', JSON.stringify({ s: code, m: month.value, b: bill, k: kwh > 0 ? kwh : '' })); } catch (e) { /* optional */ }
      if (!(bill > 0)) {
        var dl0 = el('dl', 'lines');
        row(dl0, 'The average ' + place + ' home, ' + when, F.money(avg));
        row(dl0, 'Electricity used', F.num(avgKwh) + ' kWh');
        box.appendChild(dl0);
        box.appendChild(el('p', 'note', 'Type the total from your bill to compare it.'));
        return;
      }
      var r = C.compute('bill-check', { bill: bill, kwh: kwh > 0 ? kwh : 0, avgBill: avg, avgKwh: avgKwh }).raw;
      var size = Math.round(Math.abs(r.pct));
      var tone = r.pct >= 10 ? 'high' : r.pct <= -10 ? 'low' : 'even';
      var text = size < 3 ? 'About the same as the average ' + place + ' home'
        : size + '% ' + (r.pct > 0 ? 'higher' : 'lower') + ' than the average ' + place + ' home';
      box.appendChild(el('p', 'verdict ' + tone, text));
      var max = Math.max(bill, avg);
      var bars = el('div', 'vs-bars');
      bars.appendChild(bar('Your bill', bill, max, 'you'));
      bars.appendChild(bar('Average, ' + when, avg, max, 'avg'));
      box.appendChild(bars);

      if (r.price) {
        var dk = Math.round(kwh - avgKwh), dp = r.price - r.avgPrice;
        var dl = el('dl', 'lines');
        var sign = function (n) { return (n >= 0 ? '+' : '−') + F.money0(Math.abs(n)); };
        row(dl, 'Usage: ' + F.num(kwh) + ' kWh, average ' + F.num(avgKwh), sign(r.usagePart));
        row(dl, 'Price: ' + F.cents(r.price) + ' per kWh, average ' + F.cents(r.avgPrice), sign(r.pricePart));
        box.appendChild(dl);
        var tip = '';
        if (r.price > 100 || r.price < 4) tip = 'That works out at ' + F.cents(r.price) + ' per kWh, which is unusual. Check that the total is for electricity only and the kWh is for the same month.';
        else if (size >= 3 && r.pct > 0) {
          tip = r.usagePart >= r.pricePart
            ? 'Most of the gap is how much you use: ' + F.num(Math.abs(dk)) + ' kWh more than average. Heating, cooling and hot water are the first places to look.'
            : 'Most of the gap is the price you pay: ' + F.cents(Math.abs(dp)) + ' more per kWh than average. Check your rate plan and the fixed charge.';
        } else if (size >= 3) {
          tip = r.usagePart <= r.pricePart ? 'You pay less mostly because you use less than the average home.' : 'You pay less mostly because your price per kWh is below average.';
        }
        if (tip) box.appendChild(el('p', 'tip', tip));
      } else {
        box.appendChild(el('p', 'note', 'Add the kWh from your bill to see whether the reason is usage or price.'));
      }
      // The same calendar month of the year before, when EIA has not published the newer one yet.
      var now = new Date(), y = parseInt(month.value.slice(0, 4), 10), mo = parseInt(month.value.slice(5), 10);
      var newest = mo <= now.getMonth() ? now.getFullYear() : now.getFullYear() - 1;
      if (y < newest && s.y !== null) {
        box.appendChild(el('p', 'note', when + ' is the newest ' + MONTHS[mo - 1] + ' EIA has published. ' + (code === 'US' ? 'U.S.' : s.n) + ' prices ' +
          (Math.abs(s.y) < 1 ? 'have barely changed over the last year.' : (s.y > 0 ? 'rose ' : 'fell ') + Math.abs(s.y).toFixed(1) + '% over the last year, so allow for that.')));
      }
      var links = el('p', 'check-links');
      var link = function (href, label) { var a = el('a', '', label); a.href = href; links.appendChild(a); };
      if (r.price) link(chart ? '#chart' : D.chart, 'See your home next to every state');
      if (r.price && r.usagePart > 0) link(D.tools + (code === 'US' ? '' : '#state=' + code), 'What each appliance costs to run');
      if (s.u && !document.querySelector('.state-top')) link(D.base + s.u + '/', s.n + ' prices, utilities and bills by month');
      else if (r.price && r.pricePart > 0 && D.choice.indexOf(code) >= 0 && document.getElementById('supplier')) link('#supplier', 'You can choose your supplier in ' + s.n);
      if (links.childNodes.length) box.appendChild(links);
    }
    var sent = false;
    form.addEventListener('input', update);
    form.addEventListener('change', function () {
      update();
      // Counts that the check was used. The bill, the kWh and the state are never sent.
      if (!sent && parseFloat(form.elements.bill.value) > 0 && typeof window.gtag === 'function') { sent = true; window.gtag('event', 'bill_check_used'); }
    });
    form.addEventListener('submit', function (e) { e.preventDefault(); update(); });
    update();
  }
  $$('form[data-bill-check]').forEach(initCheck);

  /* ---------- tile map: switch what the colors show ---------- */
  $$('.tilemap').forEach(function (map) {
    var bar = map.querySelector('.map-views');
    if (!bar) return;
    bar.hidden = false;
    bar.addEventListener('click', function (e) {
      var b = e.target.closest('button');
      if (!b) return;
      map.setAttribute('data-view', b.getAttribute('data-view'));
      $$('button', bar).forEach(function (x) { x.setAttribute('aria-pressed', x === b ? 'true' : 'false'); });
    });
  });

  /* ---------- tooltips for charts and the map ---------- */
  var tipBox = null;
  function showTip(target, x, y) {
    if (!tipBox) { tipBox = el('div', 'tipbox'); tipBox.setAttribute('role', 'status'); document.body.appendChild(tipBox); }
    tipBox.textContent = '';
    target.getAttribute('data-tip').split('|').forEach(function (s, i) { tipBox.appendChild(el('div', i ? '' : 'tip-head', s)); });
    tipBox.hidden = false;
    var w = tipBox.offsetWidth, h = tipBox.offsetHeight;
    tipBox.style.left = Math.max(8, Math.min(x - w / 2, document.documentElement.clientWidth - w - 8)) + 'px';
    tipBox.style.top = (y - h - 14 < 8 ? y + 18 : y - h - 14) + 'px';
    var svg = target.ownerSVGElement, cross = svg && svg.querySelector('.cross');
    if (cross && target.hasAttribute('data-x')) {
      cross.setAttribute('x1', target.getAttribute('data-x')); cross.setAttribute('x2', target.getAttribute('data-x'));
      cross.classList.add('on');
    }
  }
  function hideTip() {
    if (tipBox) tipBox.hidden = true;
    $$('.cross.on').forEach(function (c) { c.classList.remove('on'); });
  }
  if ($$('[data-tip]').length) {
    document.addEventListener('pointermove', function (e) {
      var t = e.target.closest ? e.target.closest('[data-tip]') : null;
      if (t) showTip(t, e.clientX, e.clientY); else hideTip();
    });
    document.addEventListener('pointerdown', function (e) {
      var t = e.target.closest ? e.target.closest('svg [data-tip]') : null;
      if (t) showTip(t, e.clientX, e.clientY);
    });
    document.addEventListener('focusin', function (e) {
      var t = e.target.closest ? e.target.closest('.tile[data-tip]') : null;
      if (!t) { hideTip(); return; }
      var b = t.getBoundingClientRect();
      showTip(t, b.left + b.width / 2, b.top);
    });
    window.addEventListener('scroll', hideTip, { passive: true });
  }

  /* ---------- appliance tables: recalculate at the chosen state's price ---------- */
  var costPick = document.querySelector('[data-cost-state]');
  if (costPick && DATA) {
    var costSel = costPick.querySelector('select');
    costPick.hidden = false;
    var setCosts = function () {
      var s = DATA[costSel.value];
      if (!s) return;
      $$('[data-kwh]').forEach(function (td) { td.textContent = C.format.money(parseFloat(td.getAttribute('data-kwh')) * s.price / 100); });
      costPick.querySelector('[data-cost-price]').textContent = C.format.cents(s.price) + ' per kWh';
    };
    var want = (new URLSearchParams(window.location.hash.replace(/^#/, '')).get('state') || '').toUpperCase();
    if (DATA[want]) costSel.value = want;
    costSel.addEventListener('change', function () {
      setCosts();
      // On a guide page the calculator follows the same state.
      var other = document.querySelector('form.calc select[data-role="state"]');
      if (other && other.value !== costSel.value) { other.value = costSel.value; other.dispatchEvent(new Event('change', { bubbles: true })); }
    });
    setCosts();
  }

  /* ---------- copy a citation ---------- */
  $$('[data-copy]').forEach(function (btn) {
    if (!navigator.clipboard) return;
    btn.hidden = false;
    btn.addEventListener('click', function () {
      var node = document.querySelector(btn.getAttribute('data-copy')), label = btn.textContent;
      navigator.clipboard.writeText(node.textContent).then(function () {
        btn.textContent = 'Citation copied';
        setTimeout(function () { btn.textContent = label; }, 2000);
      });
    });
  });

  /* ---------- sortable tables ---------- */
  $$('table[data-sortable]').forEach(function (table) {
    var tbody = table.tBodies[0];
    $$('th[data-sort] button', table).forEach(function (btn) {
      btn.addEventListener('click', function () {
        var th = btn.parentNode;
        var idx = Array.prototype.indexOf.call(th.parentNode.children, th);
        var numeric = th.getAttribute('data-sort') === 'num';
        var dir = th.getAttribute('aria-sort') === 'ascending' ? 'descending' : 'ascending';
        $$('th[data-sort]', table).forEach(function (h) { h.removeAttribute('aria-sort'); });
        th.setAttribute('aria-sort', dir);
        var rows = Array.prototype.slice.call(tbody.rows);
        rows.sort(function (a, b) {
          var x = a.cells[idx].getAttribute('data-v'), y = b.cells[idx].getAttribute('data-v');
          var cmp;
          if (numeric) {
            var nx = parseFloat(x), ny = parseFloat(y);
            if (!isFinite(nx)) nx = -Infinity;
            if (!isFinite(ny)) ny = -Infinity;
            cmp = nx - ny;
          } else {
            cmp = String(x).localeCompare(String(y));
          }
          return dir === 'ascending' ? cmp : -cmp;
        });
        rows.forEach(function (r) { tbody.appendChild(r); });
      });
    });
  });

  /* ---------- promo video: poster first, the video loads only when Play is pressed ---------- */
  $$('.promo-player').forEach(function (box) {
    var btn = box.querySelector('.promo-play');
    if (!btn) return;
    btn.addEventListener('click', function () {
      var tall = window.matchMedia && window.matchMedia('(max-width: 640px)').matches;
      var v = document.createElement('video');
      v.controls = true;
      v.playsInline = true;
      v.setAttribute('playsinline', '');
      v.preload = 'auto';
      v.poster = box.getAttribute(tall ? 'data-poster-tall' : 'data-poster-wide');
      v.src = box.getAttribute(tall ? 'data-tall' : 'data-wide');
      if (tall) box.classList.add('is-tall');
      box.classList.add('is-playing');
      box.replaceChild(v, btn);
      var p = v.play();
      if (p && p.catch) p.catch(function () { /* the visitor can press play on the controls */ });
      v.focus();
      if (typeof window.gtag === 'function') window.gtag('event', 'promo_video_play', { video_format: tall ? '9x16' : '16x9' });
    });
  });

  /* ---------- contact form (sent in the background; falls back to a normal form post) ---------- */
  $$('form[data-contact-form]').forEach(function (form) {
    var status = form.querySelector('[data-contact-status]');
    var btn = form.querySelector('button[type="submit"]');
    form.addEventListener('submit', function (e) {
      if (!window.fetch || !window.FormData) return;
      e.preventDefault();
      var data = {};
      new FormData(form).forEach(function (v, k) { data[k] = v; });
      if (data.botcheck) return;
      btn.disabled = true;
      status.className = 'cf-status';
      status.textContent = 'Sending...';
      fetch(form.action, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
        body: JSON.stringify(data)
      }).then(function (r) { return r.json(); }).then(function (res) {
        if (!res || !res.success) throw new Error('not sent');
        form.reset();
        status.className = 'cf-status ok';
        status.textContent = 'Message sent. Thank you.';
      }).catch(function () {
        status.className = 'cf-status err';
        status.textContent = 'The message was not sent. Check your connection and try again.';
      }).then(function () { btn.disabled = false; });
    });
  });
})();
