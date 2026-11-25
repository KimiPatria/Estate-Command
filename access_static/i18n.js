/* App-wide page language and the settings menu (theme + language).

   The pages are written in English. When the viewer picks Bahasa Indonesia this
   script swaps every known UI string for its translation (i18n-id.js), and keeps
   doing so as pages draw new content, through a MutationObserver. Nothing on a
   page has to call it, though page code can use I18N.t() for text that never
   reaches the DOM (canvas charts, confirm boxes).

   What is never translated: anything inside [translate="no"] (chat messages,
   data tables, names), code, pre, textarea, script and style. Only whole text
   nodes that match a dictionary entry or a pattern change, so a figure or an
   estate name is never rewritten by accident.

   This is the page language only. The chat model answers in the language the
   question was asked in, whatever this is set to.

   The settings button: any element with [data-settings] (or the old #theme-btn)
   opens the menu. Theme changes fire `app:theme` on window; language changes
   fire `app:lang`. */
(function () {
  'use strict';
  const root = document.documentElement;
  const LANG_KEY = 'app-lang', THEME_KEY = 'chat-theme';
  const LANGS = { en: 'English', id: 'Bahasa Indonesia' };

  function store(key, value) {
    try {
      if (value === undefined) return localStorage.getItem(key);
      localStorage.setItem(key, value);
    } catch (e) { /* storage blocked: the choice lasts for this page only */ }
    return null;
  }
  function initialLang() {
    let l = null;
    try { l = new URLSearchParams(location.search).get('lang'); } catch (e) { /* ignore */ }
    l = l || store(LANG_KEY);
    return l === 'id' ? 'id' : 'en';
  }
  let lang = initialLang();
  root.lang = lang;

  /* ── dictionary ───────────────────────────────────────────────────── */
  const DICT = new Map();
  const PATTERNS = [];
  function load() {
    const src = window.I18N_ID || {};
    Object.keys(src.strings || {}).forEach(k => DICT.set(norm(k), src.strings[k]));
    (src.patterns || []).forEach(p => PATTERNS.push(p));
  }
  function norm(s) { return String(s).replace(/\s+/g, ' ').trim(); }

  // Month names: dates drawn by the pages ("Oct 2026", "May – Jul '26", "November 2026").
  const MON = { Jan: 'Jan', Feb: 'Feb', Mar: 'Mar', Apr: 'Apr', May: 'Mei', Jun: 'Jun', Jul: 'Jul', Aug: 'Agu',
    Sep: 'Sep', Sept: 'Sep', Oct: 'Okt', Nov: 'Nov', Dec: 'Des', January: 'Januari', February: 'Februari',
    March: 'Maret', April: 'April', June: 'Juni', July: 'Juli', August: 'Agustus', September: 'September',
    October: 'Oktober', November: 'November', December: 'Desember' };
  const MON_NAMES = 'January|February|March|April|June|July|August|September|October|November|December'
    + '|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec';
  const MON_RE = new RegExp('\\b(' + MON_NAMES + ')\\b', 'g');
  const GAP = "[\\d\\s'’·–\\-,/:.()]*";
  const DATE_ONLY = new RegExp('^' + GAP + '(?:(?:' + MON_NAMES + ')\\b' + GAP + ')+$');
  function months(s) { return s.replace(MON_RE, m => MON[m] || m); }

  /** The Indonesian for one English string, or null when it is not known. */
  function lookup(s) {
    const key = norm(s);
    if (!key || !/[A-Za-z]{2}/.test(key)) return null;
    if (DICT.has(key)) return DICT.get(key);
    if (DATE_ONLY.test(key)) return months(key);
    for (const [re, to] of PATTERNS) {
      const m = key.match(re);
      if (!m) continue;
      if (typeof to === 'function') {
        const out = to(m, lookup);
        if (out != null) return out;
        continue;
      }
      // $1..$9 in the replacement; a group that is itself a known string is translated
      // too, and month names inside any other group are.
      return to.replace(/\$(\d)/g, (_, i) => { const g = m[+i] || ''; const t = lookup(g); return t == null ? months(g) : t; });
    }
    return null;
  }
  /** Translate when the page is in Indonesian. `vars` fills {name} slots after lookup. */
  function t(s, vars) {
    let out = lang === 'id' ? (lookup(s) ?? s) : s;
    if (vars) out = out.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? vars[k] : m));
    return out;
  }

  /* ── the DOM ──────────────────────────────────────────────────────── */
  const SKIP = 'script,style,code,pre,textarea,noscript,[translate="no"],.i18n-skip';
  const ATTRS = ['title', 'aria-label', 'placeholder', 'alt', 'data-tip'];
  const textOrig = new WeakMap();     // Text node -> English it had before we touched it
  const textMine = new WeakMap();     // Text node -> what we wrote, to tell our writes from the page's
  const attrOrig = new WeakMap();     // Element -> {attr: English}
  const attrMine = new WeakMap();
  const missing = new Set();          // English strings seen without a translation (I18N.missing())

  function skipped(node) {
    // A node already taken out again (redrawn twice before the observer ran) is
    // left alone: detached, it can't see the [translate=no] it came from.
    if (!node.isConnected) return true;
    const el = node.nodeType === 1 ? node : node.parentElement;
    if (!el) return true;
    if (el.tagName === 'TEXTAREA' && node === el) return !!el.closest('[translate="no"]');   // placeholder only
    return !!el.closest(SKIP);
  }
  function doText(n) {
    const v = n.nodeValue;
    if (textMine.get(n) === v) return;                 // our own write coming back
    if (!/[A-Za-z]{2}/.test(v)) return;
    if (lang !== 'id') return;
    const out = lookup(v);
    if (out == null) { if (norm(v).length < 160) missing.add(norm(v)); return; }
    const lead = v.match(/^\s*/)[0], trail = v.match(/\s*$/)[0];
    textOrig.set(n, v);
    const nv = lead + out + trail;
    textMine.set(n, nv);
    n.nodeValue = nv;
  }
  function doAttrs(el) {
    for (const a of ATTRS) {
      if (!el.hasAttribute(a)) continue;
      const v = el.getAttribute(a);
      const mine = attrMine.get(el);
      if (mine && mine[a] === v) continue;
      if (lang !== 'id' || !/[A-Za-z]{2}/.test(v)) continue;
      const out = lookup(v);
      if (out == null) { missing.add(norm(v)); continue; }
      const o = attrOrig.get(el) || {}; o[a] = v; attrOrig.set(el, o);
      const m = mine || {}; m[a] = out; attrMine.set(el, m);
      el.setAttribute(a, out);
    }
    if (el.tagName === 'INPUT' && /^(button|submit|reset)$/i.test(el.type) && el.value) {
      const out = lang === 'id' ? lookup(el.value) : null;
      if (out != null && (attrMine.get(el) || {}).value !== el.value) {
        const o = attrOrig.get(el) || {}; o.value = el.value; attrOrig.set(el, o);
        const m = attrMine.get(el) || {}; m.value = out; attrMine.set(el, m);
        el.value = out;
      }
    }
  }
  function walk(top) {
    if (!top || skipped(top)) return;
    if (top.nodeType === 3) { doText(top); return; }
    if (top.nodeType !== 1) return;
    doAttrs(top);
    if (top.tagName === 'TEXTAREA') return;
    const w = document.createTreeWalker(top, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode(n) {
        if (n.nodeType === 1 && n.matches(SKIP)) {
          // A text box's contents are the user's, but its placeholder is page text.
          if (n.tagName === 'TEXTAREA' && !n.closest('[translate="no"]')) doAttrs(n);
          return NodeFilter.FILTER_REJECT;
        }
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      if (n.nodeType === 3) doText(n); else doAttrs(n);
    }
  }
  function restore(top) {
    const w = document.createTreeWalker(top, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    for (let n = top; n; n = w.nextNode()) {
      if (n.nodeType === 3) {
        if (textOrig.has(n) && textMine.get(n) === n.nodeValue) n.nodeValue = textOrig.get(n);
        textOrig.delete(n); textMine.delete(n);
      } else if (n.nodeType === 1 && attrOrig.has(n)) {
        const o = attrOrig.get(n), m = attrMine.get(n) || {};
        Object.keys(o).forEach(a => {
          if (a === 'value') { if (n.value === m.value) n.value = o.value; }
          else if (n.getAttribute(a) === m[a]) n.setAttribute(a, o[a]);
        });
        attrOrig.delete(n); attrMine.delete(n);
      }
    }
  }

  let titleOrig = null;
  function doTitle() {
    const cur = document.title;
    if (lang === 'id') {
      if (cur === doTitle.mine) return;
      const out = lookup(cur);
      if (out != null) { titleOrig = cur; doTitle.mine = out; document.title = out; }
    } else if (titleOrig != null && cur === doTitle.mine) {
      document.title = titleOrig; titleOrig = null; doTitle.mine = null;
    }
  }

  const observer = new MutationObserver(list => {
    if (lang !== 'id') return;
    for (const m of list) {
      if (m.type === 'childList') m.addedNodes.forEach(walk);
      else if (m.type === 'characterData') { if (!skipped(m.target)) doText(m.target); }
      else if (m.type === 'attributes') { if (!skipped(m.target)) doAttrs(m.target); }
    }
    doTitle();
  });

  /* ── switching ────────────────────────────────────────────────────── */
  const langListeners = [];
  function setLang(next) {
    next = next === 'id' ? 'id' : 'en';
    if (next === lang) return;
    lang = next;
    store(LANG_KEY, lang);
    root.lang = lang;
    if (lang === 'id') { walk(document.body); } else { restore(document.body); }
    doTitle();
    paintMenu();
    window.dispatchEvent(new CustomEvent('app:lang', { detail: { lang } }));
    langListeners.forEach(fn => { try { fn(lang); } catch (e) { console.error('[i18n]', e); } });
  }

  /* ── settings menu ────────────────────────────────────────────────── */
  const GEAR = '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" '
    + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/>'
    + '<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 '
    + '1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83'
    + 'l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82'
    + 'l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51'
    + ' 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4'
    + 'h-.09a1.65 1.65 0 0 0-1.51 1Z"/></svg>';
  let pop = null, btn = null;

  function setTheme(next) {
    if (next !== 'light' && next !== 'dark') return;
    if (root.dataset.theme === next) return;
    root.dataset.theme = next;
    store(THEME_KEY, next);
    paintMenu();
    window.dispatchEvent(new CustomEvent('app:theme', { detail: { theme: next } }));
  }

  function seg(group, items, on) {
    return `<div class="set-seg" role="radiogroup" data-group="${group}">` + items.map(([k, label]) =>
      `<button type="button" role="radio" aria-checked="${k === on}" class="${k === on ? 'on' : ''}" data-k="${k}">${label}</button>`
    ).join('') + '</div>';
  }
  function paintMenu() {
    if (!pop) return;
    // Labels are written in the language they set, so they are never translated.
    pop.innerHTML =
      `<div class="set-row"><div class="set-lbl">${lang === 'id' ? 'Tema' : 'Theme'}</div>`
      + seg('theme', [['light', lang === 'id' ? 'Terang' : 'Light'], ['dark', lang === 'id' ? 'Gelap' : 'Dark']], root.dataset.theme) + '</div>'
      + `<div class="set-row"><div class="set-lbl">${lang === 'id' ? 'Bahasa tampilan' : 'Display language'}</div>`
      + `<div translate="no">${seg('lang', [['en', LANGS.en], ['id', LANGS.id]], lang)}</div></div>`
      + `<p class="set-note">${lang === 'id'
        ? 'Hanya tampilan halaman. Chat menjawab dalam bahasa pertanyaan Anda.'
        : 'Changes the page text only. The chat answers in the language you ask in.'}</p>`;
    if (btn) {
      const label = lang === 'id' ? 'Pengaturan' : 'Settings';
      attrMine.set(btn, { 'aria-label': label, title: label });     // written in the right language already
      attrOrig.delete(btn);
      btn.setAttribute('aria-label', label); btn.setAttribute('title', label);
    }
  }
  function place() {
    const r = btn.getBoundingClientRect();
    const w = pop.offsetWidth || 260;
    pop.style.left = Math.max(8, Math.min(r.right - w, innerWidth - w - 8)) + 'px';
    const below = r.bottom + 6;
    pop.style.top = (below + pop.offsetHeight > innerHeight - 8 ? Math.max(8, r.top - pop.offsetHeight - 6) : below) + 'px';
  }
  function openMenu(show) {
    if (!pop) return;
    const open = show === undefined ? pop.hidden : show;
    pop.hidden = !open;
    btn.setAttribute('aria-expanded', String(open));
    if (open) { paintMenu(); place(); const on = pop.querySelector('.on'); if (on) on.focus(); }
  }
  function mount() {
    btn = document.querySelector('[data-settings]') || document.getElementById('theme-btn');
    if (!btn) return;
    btn.id = btn.id || 'settings-btn';
    btn.classList.add('settings-btn');
    btn.innerHTML = GEAR;
    btn.setAttribute('aria-haspopup', 'dialog');
    btn.setAttribute('aria-expanded', 'false');
    btn.addEventListener('click', e => { e.stopPropagation(); openMenu(); });
    pop = document.createElement('div');
    pop.className = 'set-pop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('translate', 'no');
    pop.hidden = true;
    document.body.appendChild(pop);
    paintMenu();
    pop.addEventListener('click', e => {
      e.stopPropagation();
      const b = e.target.closest('.set-seg button');
      if (!b) return;
      const g = b.parentElement.dataset.group;
      if (g === 'theme') setTheme(b.dataset.k); else setLang(b.dataset.k);
      paintMenu();
      const again = pop.querySelector(`.set-seg[data-group="${g}"] .on`);
      if (again) again.focus();
    });
    document.addEventListener('click', e => { if (!pop.hidden && !pop.contains(e.target) && !btn.contains(e.target)) openMenu(false); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && !pop.hidden) { openMenu(false); btn.focus(); } });
    window.addEventListener('resize', () => { if (!pop.hidden) place(); });
  }

  /* ── Chart.js: text drawn on a canvas never reaches the DOM ───────── */
  // Tooltip lines, axis tick labels and legend entries go through the dictionary
  // as they are drawn. Dataset labels themselves are left alone (page code looks
  // datasets up by label). Pages redraw their charts on `app:lang`.
  function hookCharts() {
    const C = window.Chart;
    if (!C || hookCharts.done) return;
    hookCharts.done = true;
    const tr = v => {
      if (lang !== 'id' || v == null) return v;
      if (Array.isArray(v)) return v.map(tr);
      if (typeof v !== 'string') return v;
      const out = lookup(v);
      return out == null ? v : out;
    };
    const wrap = f => {
      if (typeof f !== 'function' || f._i18n) return f;
      const g = function () { return tr(f.apply(this, arguments)); };
      g._i18n = true;
      return g;
    };
    try {
      C.register({
        id: 'appI18n',
        beforeInit(chart) {
          const o = (chart.config && chart.config.options) || {};
          const cb = o.plugins && o.plugins.tooltip && o.plugins.tooltip.callbacks;
          if (cb) Object.keys(cb).forEach(k => { cb[k] = wrap(cb[k]); });
          Object.values(o.scales || {}).forEach(s => { if (s && s.ticks && s.ticks.callback) s.ticks.callback = wrap(s.ticks.callback); });
        },
      });
      const legends = [C.defaults.plugins.legend.labels, C.overrides && C.overrides.doughnut
        && C.overrides.doughnut.plugins && C.overrides.doughnut.plugins.legend && C.overrides.doughnut.plugins.legend.labels];
      legends.forEach(L => {
        if (!L || typeof L.generateLabels !== 'function' || L.generateLabels._i18n) return;
        const g = L.generateLabels;
        L.generateLabels = function (chart) { return g.call(this, chart).map(i => Object.assign(i, { text: tr(i.text) })); };
        L.generateLabels._i18n = true;
      });
    } catch (e) { console.warn('[i18n] chart hook skipped:', e); }
  }
  hookCharts();

  function boot() {
    load();
    hookCharts();
    mount();
    if (lang === 'id') { walk(document.body); doTitle(); }
    observer.observe(document.body, { subtree: true, childList: true, characterData: true,
                                      attributes: true, attributeFilter: ATTRS });
    new MutationObserver(doTitle).observe(document.querySelector('title') || document.head, { childList: true, subtree: true, characterData: true });
    root.classList.add('i18n-ready');
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();

  window.I18N = {
    t, lookup,
    get lang() { return lang; },
    set: setLang,
    setTheme,
    onChange(fn) { langListeners.push(fn); },
    /** Strings drawn while in Indonesian that have no translation: for filling the dictionary. */
    missing() { return [...missing].sort(); },
    /** Number formatting that follows the page language. */
    locale() { return lang === 'id' ? 'id-ID' : 'en-GB'; },
  };
})();
