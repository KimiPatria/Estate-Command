/* The app shell on every page but the chat: the sidebar (brand, New chat,
   recent chats, Pages, account) and its open/close button in the top bar.
   The markup is in each page; this only makes it work, the same way as
   chat.js does on /chat. These pages open with the sidebar collapsed (set
   before first paint in each page's head); the chat opens with it out. Icons: theme.js. */
(function () {
  'use strict';
  const root = document.documentElement;
  const isMobile = () => window.matchMedia && matchMedia('(max-width: 860px)').matches;

  function esc(s) {
    const d = document.createElement('div');
    d.textContent = s == null ? '' : String(s);
    return d.innerHTML;
  }

  function closeDrawer() { root.classList.remove('sb-mobile-open'); }
  function toggle() {
    if (isMobile()) { root.classList.toggle('sb-mobile-open'); return; }
    root.classList.toggle('sb-closed');
    // Charts and the block map size themselves on resize: tell them once the sidebar has moved.
    setTimeout(() => window.dispatchEvent(new Event('resize')), 280);
  }

  /* ── recent chats (the chat's own list, linking back into /chat) ────── */
  // parseTs and groupOf: as in chat.js, so both sidebars group the same way.
  function parseTs(ts) {
    // SQLite CURRENT_TIMESTAMP is UTC "YYYY-MM-DD HH:MM:SS"
    return new Date(ts.includes('T') ? ts : ts.replace(' ', 'T') + 'Z');
  }
  function groupOf(s) {
    if (s.pinned) return 'Pinned';
    const d = parseTs(s.updated_at || '');
    if (isNaN(d)) return 'Earlier';
    const day0 = new Date(); day0.setHours(0, 0, 0, 0);
    const days = Math.floor((day0 - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 864e5);
    if (days <= 0) return 'Today';
    if (days === 1) return 'Yesterday';
    if (days <= 7) return 'Previous 7 days';
    if (days <= 30) return 'Previous 30 days';
    return d.toLocaleDateString('en-GB', { month: 'long', year: 'numeric' });
  }
  async function loadChats(list) {
    try {
      const me = window.Account ? await window.Account.ready : null;
      if (me && me.links && me.links['/chat'] === false) { list.hidden = true; return; }
      const res = await fetch('/chat/sessions');
      if (!res.ok) { list.hidden = true; return; }
      const sessions = (await res.json()).sessions || [];
      if (!sessions.length) { list.innerHTML = '<div class="sb-empty">Your chats will appear here.</div>'; return; }
      let html = '', group = null;
      for (const s of sessions) {
        const g = groupOf(s);
        if (g !== group) { html += `<div class="sb-group">${esc(g)}</div>`; group = g; }
        html += `<a class="sb-item" href="/chat?c=${encodeURIComponent(s.id)}" translate="no" title="${esc(s.title)}">${esc(s.title)}</a>`;
      }
      list.innerHTML = html;
    } catch (e) { /* the sidebar is not critical */ }
  }

  function boot() {
    const sb = document.getElementById('sidebar');
    if (!sb) return;
    document.querySelectorAll('#sb-open, #sb-close').forEach(b => b.addEventListener('click', toggle));
    const scrim = document.getElementById('scrim');
    if (scrim) scrim.addEventListener('click', closeDrawer);
    document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDrawer(); });
    const list = document.getElementById('sb-chats');
    if (list) loadChats(list);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
