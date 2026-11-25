// Saved reports in the chat, in a real browser (buildplan_access_reports.md Part C).
//   ADMIN_USER=admin ADMIN_PASSWORD=... node test/chat_reports.mjs [base] [shotDir]
// Needs the server up without ACCESS_DEV_AUTOLOGIN and the seeded templates
// (python report_seed.py --publish). No model call: every message here is a
// report matter decided before the intent router.
import { chromium } from 'playwright';

const args = process.argv.slice(2);
const base = args[0] || 'http://127.0.0.1:8001';
const shots = args[1] || null;
const ADMIN = process.env.ADMIN_USER || 'admin';
const PW = process.env.ADMIN_PASSWORD;
if (!PW) { console.error('Set ADMIN_PASSWORD'); process.exit(2); }

const fails = [];
const check = (ok, msg) => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${msg}`); if (!ok) fails.push(msg); };

const browser = await chromium.launch({ channel: 'chrome' });
const context = await browser.newContext({ viewport: { width: 1280, height: 960 }, colorScheme: 'light' });
const page = await context.newPage();
const errors = [];
page.on('pageerror', e => errors.push(e.message));
page.on('console', m => { if (m.type() === 'error' && !m.text().startsWith('Failed to load resource')) errors.push(m.text()); });
const shot = async (n) => { if (shots) await page.screenshot({ path: `${shots}/chat_reports_${n}.png` }); };

await page.goto(`${base}/chat?db=live`, { waitUntil: 'networkidle' });
await page.waitForURL(/\/login/);
await page.fill('#username', ADMIN); await page.fill('#password', PW);
await Promise.all([page.waitForURL(u => u.pathname === '/chat'), page.click('#submit')]);
await page.waitForSelector('#msg-input');
await page.evaluate(() => localStorage.setItem('chat-db', 'live'));
await page.goto(`${base}/chat?db=live`, { waitUntil: 'networkidle' });

const input = '#msg-input';
const ask = async (text) => {
  const before = await page.$$eval('.msg.ai', n => n.length);
  await page.fill(input, text);
  await page.keyboard.press('Enter');
  await page.waitForFunction(n => document.querySelectorAll('.msg.ai').length > n && !document.body.classList.contains('busy'), before, { timeout: 60000 });
  return page.$$('.msg.ai').then(a => a[a.length - 1]);
};

// a card, from an Indonesian request with a period in it
let last = await ask('laporan panen per divisi bulan lalu');
await page.waitForSelector('.msg.ai:last-child .rcard', { timeout: 20000 }).catch(() => {});
const card = await last.$('.rcard');
check(!!card, 'an Indonesian report request shows a card');
if (card) {
  check((await card.$eval('.rcard-name', n => n.textContent)) === 'Harvest by division', 'the card is Harvest by division');
  const from = await card.$eval('.rdate[data-d=from]', i => i.value);
  check(/^\d{4}-\d{2}-01$/.test(from), `"bulan lalu" sets the period on the card (${from})`);
  check((await card.$$('.rchip[data-c]')).length === 2, 'the card offers both live estates');
}
await shot('card');

// run it for K3 only
if (card) {
  await (await card.$('.rchip[data-c="BA"]')).click();
  const before = await page.$$eval('.msg.ai', n => n.length);
  await (await card.$('.rcard-run')).click();
  await page.waitForFunction(n => document.querySelectorAll('.msg.ai').length > n && !document.body.classList.contains('busy'), before, { timeout: 60000 });
  last = (await page.$$('.msg.ai')).pop();
  const user = await page.$$eval('.msg.user .user-pill', n => n[n.length - 1].textContent);
  check(user.startsWith('Run “Harvest by division”') && user.includes('K3'), `the run shows as a message (${user})`);
  const tbl = await last.$('.result .tbl');
  check(!!tbl, 'the result opens on its table');
  const txt = await last.$eval('.answer', n => n.textContent);
  check(txt.includes('Harvest by division') && txt.includes('K3') && !txt.includes('BA,'), `the header names the report and estate (${txt.split('\n')[0].slice(0, 90)})`);
  check(!!(await last.$('.answer a[href*="/chat/report-export"]')), 'the answer links the Excel download');
  const xl = await page.evaluate(async () => {
    const a = [...document.querySelectorAll('.answer a[href*="format=xlsx"]')].pop();
    const r = await fetch(a.getAttribute('href')); return [r.status, r.headers.get('content-type')];
  });
  check(xl[0] === 200 && xl[1].includes('spreadsheetml'), 'the Excel download works');
  await shot('result');
}

// follow-ups without a model call
last = await ask('change to March');
let txt = await last.$eval('.answer', n => n.textContent);
check(txt.includes('March') && txt.includes('K3'), `"change to March" runs it again for March, still K3 (${txt.slice(0, 80)})`);
last = await ask('chart that');
check(!!(await last.$('.result .tab[data-tab=chart]')), '"chart that" gives a chart');

// the list
last = await ask('What reports are there?');
const items = await last.$$('.rpick-item');
check(items.length >= 5, `the list shows the saved reports (${items.length})`);
if (items.length) {
  await items[0].click();
  check(!!(await last.$('.rcard')), 'picking one opens its card');
}
await shot('list');

// reopen the chat: cards and results come back
const sid = await page.evaluate(() => new URL(location.href).searchParams.get('c'));
await page.goto(`${base}/chat?c=${sid}`);
await page.waitForSelector('.msg.ai');
check((await page.$$('.rcard')).length >= 1 && (await page.$$('.result .tbl, .result')).length >= 1, 'a reopened chat shows the cards and results again');
check(errors.length === 0, `no console errors (${errors.slice(0, 3).join(' | ')})`);
if (sid) await page.evaluate(async (s) => fetch('/chat/sessions/' + s, { method: 'DELETE' }), sid);

await browser.close();
console.log(fails.length ? `\n${fails.length} failed` : '\nall passed');
process.exit(fails.length ? 1 : 0);
