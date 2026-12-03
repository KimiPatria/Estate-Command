// Page language (access-static/i18n.js): the settings menu switches theme and
// page language on every page; Indonesian page text is drawn at load and kept up
// as pages redraw; chat answers, tables and names are never translated; English
// comes back exactly when switched back; the choice carries across pages.
//   node test/page_language.mjs [base] [shotDir]
// Needs the dashboard server up with ACCESS_DEV_AUTOLOGIN=admin.
import { chromium } from 'playwright';

const base = process.argv[2] || 'http://127.0.0.1:8001';
const shots = process.argv[3] || null;
const fails = [];
const check = (ok, msg) => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${msg}`); if (!ok) fails.push(msg); };

const browser = await chromium.launch({ channel: 'chrome' });
const context = await browser.newContext({ viewport: { width: 1360, height: 900 }, colorScheme: 'light' });
const page = await context.newPage();
const errors = [];
page.on('pageerror', e => errors.push(e.message));
page.on('console', m => { if (m.type() === 'error' && !m.text().startsWith('Failed to load resource')) errors.push(m.text()); });

async function pick(group, key) {
  if (await page.locator('.set-pop').isHidden()) await page.locator('[data-settings]').click();
  await page.locator(`.set-pop .set-seg[data-group="${group}"] button[data-k="${key}"]`).click();
}
const text = (sel) => page.locator(sel).first().innerText();
const shot = async (name) => { if (shots) await page.screenshot({ path: `${shots}/lang_${name}.png` }); };

// ── chat: switch through the menu ─────────────────────────────────────────
await page.goto(`${base}/chat`, { waitUntil: 'networkidle' });
await page.evaluate(() => localStorage.removeItem('app-lang'));
await page.reload({ waitUntil: 'networkidle' });
check(await page.evaluate(() => document.documentElement.lang) === 'en', 'pages start in English');
check(await page.locator('#theme-btn').count() === 0 && await page.locator('[data-settings]').count() === 1, 'one settings button, no separate theme button');
const enNew = await text('#new-chat');
await page.locator('[data-settings]').click();
check(await page.locator('.set-pop').isVisible(), 'the gear opens the settings menu');
check((await page.locator('.set-pop .set-seg').count()) === 2, 'the menu holds theme and language');
await pick('lang', 'id');
check(await page.evaluate(() => document.documentElement.lang) === 'id', 'html lang becomes id');
check((await text('#new-chat')).includes('Chat baru'), `sidebar button translated (${enNew.trim()} -> ${(await text('#new-chat')).trim()})`);
check(await page.locator('#msg-input').getAttribute('placeholder') === 'Tanyakan tentang kebun Anda…', 'composer placeholder translated');
check((await text('.welcome h1')).startsWith('Selamat'), 'greeting translated');
check(await page.evaluate(() => localStorage.getItem('app-lang')) === 'id', 'choice stored');
await pick('theme', 'dark');
check(await page.evaluate(() => document.documentElement.dataset.theme) === 'dark', 'theme switch in the same menu');
check(await page.evaluate(() => localStorage.getItem('chat-theme')) === 'dark', 'theme still stored under chat-theme');
await shot('chat_id_dark');
await pick('theme', 'light');
await page.keyboard.press('Escape');
check(await page.locator('.set-pop').isHidden(), 'Escape closes the menu');

// a stored chat: answer and table stay as written, the chrome around them is translated
const sessions = await page.evaluate(() => fetch('/chat/sessions').then(r => r.json()).then(b => b.sessions || []));
if (sessions.length) {
  await page.goto(`${base}/chat?c=${encodeURIComponent(sessions[0].id)}`, { waitUntil: 'networkidle' });
  await page.waitForSelector('.msg.ai .msg-tools:not([hidden])', { timeout: 20000 });
  const stored = await page.evaluate((sid) => fetch('/chat/sessions/' + sid).then(r => r.json()), sessions[0].id);
  const answer = ((stored.turns || [])[0] || {}).answer || '';
  const shown = await page.locator('.msg.ai .answer').first().innerText();
  const words = answer.replace(/[*_`#|>-]/g, ' ').split(/\s+/).filter(w => /^[A-Za-z]{4,}$/.test(w)).slice(0, 6);
  check(words.every(w => shown.includes(w)), `the answer is shown as the model wrote it (${words.join(' ')})`);
  check(await page.locator('.msg.ai .answer[translate="no"]').count() > 0, 'answers are marked translate=no');
  check(await page.locator('#chat-title').innerText() === sessions[0].title, 'a chat title is never translated');
} else console.log('skip stored chat (no sessions)');

// ── the choice carries to the other pages ────────────────────────────────
await page.goto(`${base}/forecast`, { waitUntil: 'networkidle' });
await page.waitForSelector('#state-result:not(.hidden), #state-error:not(.hidden)', { timeout: 60000 });
check(await page.evaluate(() => document.documentElement.lang) === 'id', 'outlook opens in Indonesian');
check((await text('.page-name')) === 'Prospek Produksi', 'outlook page name translated');
const headline = await text('#headline');
check(!/production is expected/i.test(headline) && /diperkirakan/.test(headline), `headline sentence translated: "${headline.slice(0, 90)}"`);
check((await text('#trend-title')) === 'Tren produksi', 'card title translated');
const tick = await page.evaluate(() => {
  const c = Chart.getChart('trend-chart'); const s = c.scales.x;
  return s.ticks.map(t => t.label).join(' ');
});
check(!/\b(May|Aug|Oct|Dec)\b/.test(tick), `chart month ticks translated (${tick.slice(0, 60)})`);
await shot('outlook_id');

await page.goto(`${base}/report`, { waitUntil: 'networkidle' });
check(await page.evaluate(() => document.documentElement.lang) === 'id', 'report opens in Indonesian');
await shot('report_id');

// ── back to English: everything as it was ────────────────────────────────
await page.goto(`${base}/forecast`, { waitUntil: 'networkidle' });
await page.waitForSelector('#state-result:not(.hidden), #state-error:not(.hidden)', { timeout: 60000 });
await pick('lang', 'en');
await page.keyboard.press('Escape');
check(await page.evaluate(() => document.documentElement.lang) === 'en', 'switched back to English');
check((await text('.page-name')) === 'Production Outlook', 'page name restored');
check(/production is expected/i.test(await text('#headline')), 'headline restored');
// Page text only: [translate="no"] is content (e.g. the sidebar's chat titles, which may be
// Indonesian), never translated either way.
const missingAfter = await page.evaluate(() => {
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let t = '';
  while (w.nextNode()) {
    const el = w.currentNode.parentElement;
    if (!el || el.closest('[translate="no"], script, style') || !el.checkVisibility()) continue;
    t += w.currentNode.data + ' ';
  }
  return t.match(/\b(Perkiraan|Prospek|janjang|Kebun)\b/g) || [];
});
check(missingAfter.length === 0, `no Indonesian left after switching back (${missingAfter.slice(0, 5).join(', ')})`);

await page.goto(`${base}/login`, { waitUntil: 'networkidle' });
check(await page.locator('[data-settings]').count() === 1, 'the sign-in page has the settings menu too');

check(errors.length === 0, `no page errors (${errors.slice(0, 3).join(' | ')})`);
await browser.close();
console.log(fails.length ? `\n${fails.length} FAILED` : '\nall passed');
process.exit(fails.length ? 1 : 0);
