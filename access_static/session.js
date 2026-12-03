/* The signed-in account on every page (buildplan_access_reports.md B.3):
   hides links the account can't open, and adds the account control (name,
   role, Users for admins, Sign out). The server enforces access; this only
   keeps the pages from showing doors that are locked.

   Where the control goes: an element with [data-account] if the page has one
   (the chat sidebar), else the start of .top-right / .header-right. */
(function () {
  'use strict';

  function esc(s) {
    const d = document.createElement('div');
    d.textContent = s == null ? '' : String(s);
    return d.innerHTML;
  }

  function hideLinks(links) {
    document.querySelectorAll('a[href^="/"]').forEach(a => {
      let path;
      try { path = new URL(a.getAttribute('href'), location.origin).pathname.replace(/\/$/, '') || '/'; }
      catch (e) { return; }
      if (path in links && !links[path]) a.hidden = true;
    });
    // A nav with nothing left to switch between is noise.
    document.querySelectorAll('.app-nav, .sb-pages, .sb-sub, .top-pages, .view-tabs').forEach(nav => {
      const shown = [...nav.querySelectorAll('a')].filter(a => !a.hidden);
      if (shown.length < 2 && nav.classList.contains('app-nav')) nav.hidden = true;
      if (shown.length === 0) nav.hidden = true;
    });
  }

  function control(me) {
    const host = document.querySelector('[data-account]');
    const where = host || document.querySelector('.top-right, .header-right');
    if (!where) return;
    const wrap = document.createElement('div');
    wrap.className = 'acct';
    const name = me.display_name || me.username;
    const estates = me.estates == null ? 'All estates' : me.estates.join(', ');
    wrap.innerHTML =
      `<button type="button" class="acct-btn" aria-haspopup="menu" aria-expanded="false" title="${esc(name)}">`
      + `<span class="acct-av">${esc(name.slice(0, 1))}</span><span class="acct-name">${esc(name)}</span></button>`
      + `<div class="acct-pop${host ? ' up' : ''}" role="menu" hidden>`
      + `<div class="acct-head"><b>${esc(name)}</b><span>${esc(me.role_label)} · ${esc(estates)}</span></div>`
      + (me.links['/admin/users'] ? '<a href="/admin/users" role="menuitem">Users</a>' : '')
      + '<a href="/logout" role="menuitem">Sign out</a></div>';
    if (host) host.appendChild(wrap); else where.insertBefore(wrap, where.firstChild);
    const btn = wrap.querySelector('.acct-btn'), pop = wrap.querySelector('.acct-pop');
    btn.addEventListener('click', e => {
      e.stopPropagation();
      pop.hidden = !pop.hidden;
      btn.setAttribute('aria-expanded', String(!pop.hidden));
    });
    document.addEventListener('click', e => { if (!wrap.contains(e.target)) { pop.hidden = true; btn.setAttribute('aria-expanded', 'false'); } });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') pop.hidden = true; });
  }

  const ready = fetch('/me', { headers: { accept: 'application/json' } })
    .then(r => (r.ok ? r.json() : null))
    .catch(() => null);

  window.Account = { ready };     // pages that need the account (estates, role) await this

  function boot() {
    ready.then(me => {
      if (!me) return;
      hideLinks(me.links || {});
      control(me);
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
