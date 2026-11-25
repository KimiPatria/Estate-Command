// Accounts, roles and the report page in a real browser (buildplan_access_reports.md A + B).
//   ADMIN_USER=admin ADMIN_PASSWORD=... node test/access_reports.mjs [base] [shotDir] [--build]
// Needs the dashboard server up WITHOUT ACCESS_DEV_AUTOLOGIN (the sign-in is
// what is tested). Creates three test accounts (t_e2e_*) and deactivates them at the end.
// --build also writes a query on the Build tab (one Nova call).
import { chromium } from 'playwright';

const args = process.argv.slice(2).filter(a => !a.startsWith('--'));
const base = args[0] || 'http://127.0.0.1:8001';
const shots = args[1] || null;
const doBuild = process.argv.includes('--build');
const ADMIN = process.env.ADMIN_USER || 'admin';
const ADMIN_PW = process.env.ADMIN_PASSWORD;
if (!ADMIN_PW) { console.error('Set ADMIN_PASSWORD'); process.exit(2); }
const PW = 'e2e-pass-12345';
const USERS = [
  { username: 't_e2e_chat', role: 'chat_user', estates: ['K3'] },
  { username: 't_e2e_gm', role: 'forecast_viewer', estates: ['EC'] },
  { username: 't_e2e_reports', role: 'report_admin', estates: null },
];

const fails = [];
const check = (ok, msg) => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${msg}`); if (!ok) fails.push(msg); };

const browser = await chromium.launch({ channel: 'chrome' });

async function session(name) {
  const context = await browser.newContext({ viewport: { width: 1360, height: 960 }, colorScheme: 'light' });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', m => { if (m.type() === 'error' && !m.text().startsWith('Failed to load resource')) errors.push(m.text()); });
  const shot = async (label) => { if (shots) await page.screenshot({ path: `${shots}/${name}_${label}.png`, fullPage: false }); };
  return { context, page, errors, shot };
}

async function signIn(page, user, pw, next = '/chat') {
  await page.goto(`${base}${next}`);
  await page.waitForURL(/\/login/);
  await page.fill('#username', user);
  await page.fill('#password', pw);
  await Promise.all([page.waitForURL(u => !u.pathname.startsWith('/login')), page.click('#submit')]);
}

const api = (page, url, opts = {}) => page.evaluate(async ([url, opts]) => {
  const r = await fetch(url, { headers: { 'content-type': 'application/json' }, ...opts });
  return { status: r.status, body: await r.json().catch(() => null) };
}, [url, opts]);

// ── signed out ─────────────────────────────────────────────────────────────
{
  const { page, shot } = await session('signed_out');
  await page.goto(`${base}/chat`);
  check(page.url().includes('/login?next=%2Fchat') || page.url().includes('/login?next=/chat'), 'signed out: /chat goes to the sign-in page');
  await shot('login');
  await page.fill('#username', ADMIN); await page.fill('#password', 'wrong-password');
  await page.click('#submit');
  await page.waitForSelector('#err:not([hidden])');
  check((await page.textContent('#err')).includes('Wrong username or password'), 'a wrong password is refused');
  await page.context().close();
}

// ── admin: users and reports ───────────────────────────────────────────────
const admin = await session('admin');
{
  const { page, shot, errors } = admin;
  await signIn(page, ADMIN, ADMIN_PW, '/chat');
  check(page.url().endsWith('/chat'), 'admin lands on the chat after signing in');
  await page.waitForSelector('.sb-account .acct-btn');
  check(await page.isVisible('.sb-pages a[href="/report"]'), 'admin sees the Report link');
  await page.click('.sb-account .acct-btn');
  check(await page.isVisible('.acct-pop a[href="/admin/users"]'), 'admin account menu has Users');
  await shot('chat_account');

  for (const u of USERS) {
    const r = await api(page, '/admin/users', { method: 'POST', body: JSON.stringify({ ...u, password: PW }) });
    if (r.status === 400 && /already/.test(r.body.detail)) {
      const list = (await api(page, '/admin/users/data')).body.users;
      const id = list.find(x => x.username === u.username).id;
      await api(page, `/admin/users/${id}`, { method: 'PATCH', body: JSON.stringify({ role: u.role, active: true, every_estate: !u.estates, estates: u.estates || undefined }) });
      await api(page, `/admin/users/${id}/password`, { method: 'POST', body: JSON.stringify({ password: PW }) });
    } else check(r.status === 200, `admin creates ${u.username}`);
  }
  await page.goto(`${base}/admin/users`);
  await page.waitForSelector('#users tbody tr');
  check((await page.textContent('#users')).includes('t_e2e_gm'), 'users page lists the new accounts');
  await shot('users');

  // reports: templates
  await page.goto(`${base}/report#templates`);
  await page.waitForSelector('#tpl-list .tpl');
  const names = await page.$$eval('#tpl-list .tpl-name', n => n.map(x => x.textContent));
  check(names.some(n => n.includes('Harvest by division')), 'templates list has the seeded reports');
  check(names.some(n => n.includes('Draft')), 'migrated old templates show as drafts');
  await shot('templates_live');

  // run one
  await page.click('#tpl-list .tpl:has-text("Harvest by division") [data-act="run"]');
  await page.waitForSelector('#view-run:not(.hidden)');
  check((await page.inputValue('#r-from')) !== '', 'run tab fills the default period');
  await page.click('#run-btn');
  await page.waitForSelector('#run-result:not(.hidden) table', { timeout: 60000 });
  const rows = await page.$$eval('#res-table tbody tr', r => r.length);
  check(rows > 0, `live "Harvest by division" returns rows (${rows})`);
  check((await page.getAttribute('#dl-xlsx', 'href')).includes('format=xlsx&date_from='), 'excel link carries the period');
  const dl = await page.evaluate(async (h) => { const r = await fetch(h); return { s: r.status, t: r.headers.get('content-type') }; },
    await page.getAttribute('#dl-xlsx', 'href'));
  check(dl.s === 200 && dl.t.includes('spreadsheetml'), 'excel export downloads');
  await shot('run_live');

  // staging
  await page.click('#db-chip');
  await page.click('#db-pop .opt[data-db="staging"]');
  await page.waitForFunction(() => document.querySelector('#title-db').textContent.includes('staging'));
  await page.waitForFunction(() => [...document.querySelectorAll('#r-tpl option')].some(o => o.textContent === 'Tonnes delivered per day'));
  await page.selectOption('#r-tpl', { label: 'Tonnes delivered per day' });
  await page.click('#r-estates .est-chip[data-code="EA"]');      // EA off
  await page.click('#run-btn');
  await page.waitForFunction(() => document.querySelector('#res-title').textContent.includes('Tonnes'), null, { timeout: 60000 });
  const meta = await page.textContent('#res-meta');
  check(!meta.includes('Estate A'), `staging run narrowed to the picked estates (${meta})`);
  await shot('run_staging');

  if (doBuild) {
    await page.goto(`${base}/report#build`);
    await page.waitForSelector('#view-build:not(.hidden)');
    await page.fill('#q', 'Ripe bunches per estate per week');
    await page.click('#gen-btn');
    await page.waitForSelector('#build-result:not(.hidden)', { timeout: 120000 });
    const sql = await page.inputValue('#sql');
    check(sql.includes(':date_from'), 'build: the sample dates became parameters');
    await shot('build');
  }
  check(errors.length === 0, `admin pages: no console errors (${errors.slice(0, 3).join(' | ')})`);
}

// ── forecast viewer limited to EC ──────────────────────────────────────────
{
  const { page, shot, errors } = await session('gm_ec');
  await signIn(page, 't_e2e_gm', PW, '/forecast?db=staging');
  await page.waitForSelector('#state-result:not(.hidden)', { timeout: 60000 });
  const chips = await page.$$eval('#scope-chips .scope-chip', b => b.map(x => x.textContent.trim()));
  check(!chips.includes('All estates') && chips.length >= 1, `EC-only account: no group chip (${chips.join(', ')})`);
  check(!(await page.isVisible('#analyst-link')), 'forecast viewer: the analyst link is hidden');
  await shot('outlook_ec');
  const r = await api(page, '/forecast/data?source=staging&estate=eb');
  check(r.status === 403, 'forecast viewer cannot read EB');
  await page.goto(`${base}/report`);
  check((await page.textContent('body')).includes('No access to this page'), 'forecast viewer gets the no-access page on /report');
  await page.goto(`${base}/chat`);
  await page.waitForSelector('.sb-account .acct-btn');
  check(!(await page.isVisible('.sb-pages a[href="/report"]')) && await page.isVisible('.sb-pages a[href="/forecast"]'),
    'forecast viewer sidebar: Forecast, no Report');
  check(errors.filter(e => !/403/.test(e)).length === 0, `forecast viewer: no console errors (${errors.slice(0, 3).join(' | ')})`);
  await page.context().close();
}

// ── chat user limited to K3 ────────────────────────────────────────────────
{
  const { page, shot } = await session('chat_k3');
  await signIn(page, 't_e2e_chat', PW, '/chat');
  await page.waitForSelector('.sb-account .acct-btn');
  check(!(await page.isVisible('.sb-pages a[href="/report"]')) && !(await page.isVisible('.sb-pages a[href="/forecast"]')),
    'chat user sidebar: no Report, no Forecast');
  const r = await api(page, '/chat/message', { method: 'POST', body: JSON.stringify({ message: 'total ripe bunches in BA last month', database: 'live' }) });
  check(r.body && r.body.error_type === 'no_access', `chat user asking about BA is refused (${r.body && r.body.answer})`);
  if (r.body && r.body.session_id) await api(page, `/chat/sessions/${r.body.session_id}`, { method: 'DELETE' });
  const s = await api(page, '/chat/sessions');
  check(s.status === 200, 'chat user lists their chats');
  await shot('chat_user');
  await page.goto(`${base}/logout`);
  check(page.url().includes('/login'), 'sign out goes back to the sign-in page');
  await page.context().close();
}

// ── tidy up ────────────────────────────────────────────────────────────────
{
  const { page } = admin;
  const list = (await api(page, '/admin/users/data')).body.users;
  for (const u of list.filter(x => x.username.startsWith('t_e2e_')))
    await api(page, `/admin/users/${u.id}`, { method: 'PATCH', body: JSON.stringify({ active: false }) });
  await admin.context.close();
}
await browser.close();
console.log(fails.length ? `\n${fails.length} failed` : '\nall passed');
process.exit(fails.length ? 1 : 0);
