// [1.8.0] The assistant's tables as files (docs/api.md "[1.8.0] Assistant table export"): every table of a chat
// answer has a download control with a choice of Excel (.xlsx) or CSV; a table linked to a tool result downloads
// the full result from the system's data (more rows than the chat shows), a Markdown table without data downloads
// "as shown in the chat"; asking "give me this in Excel" gives a download card (tool export_table). File contents are
// checked (unzipped XLSX XML and CSV), in English and Hebrew (right-to-left sheet, Hebrew headers). Screenshots for
// the owner (he + en, light + dark, desktop + 390 px) go to $EXCEL_SHOT_DIR when set.
import { expect, test, type Download, type Page } from '@playwright/test';
import { mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { inflateRawSync } from 'node:zlib';
import { apiAs, loginViaApi, type Api } from '../lib/helpers';
import { PHASE3B, askOk, audit, changes, ensureAssistant, mock, problem, waitAnswerDone, waitAssistantIdle } from '../lib/lab3b';

test.describe.configure({ mode: 'default' });
test.skip(!PHASE3B, 'phase-3b Bedrock mock not running');

const SHOT_DIR = process.env.EXCEL_SHOT_DIR ?? '';
const NAMES = ['qa-xl-sw1', 'qa-xl-sw2', 'qa-xl-sw3'];
const IPS = ['127.0.0.171', '127.0.0.172', '127.0.0.173'];
const Q_EN = '[qa:xl-table] Which sensors are down right now?';
const Q_HE = '[qa:xl-table] אילו חיישנים למטה עכשיו?';
const Q_EXPORT = '[qa:xl-export] Give me the down sensors in Excel';

let api: Api;
const probs: Awaited<ReturnType<typeof problem>>[] = [];

const TABLE_TEXT = (lead: string, kind: string, count: string) =>
  `${lead}\n\n| Device | Sensor | Status |\n|---|---|---|\n` +
  '{{ $.data.items | each("| {device_name} | {sensor_name} | {status} |") }}\n\n' +
  '[Download](nm:{{ $.table_ref }})\n\n' +
  `| ${kind} | ${count} |\n|---|---|\n| down | {{ $.data.counts.down_count }} |`;

async function scenarios(): Promise<void> {
  // the chat shows ONE row (limit 1); the file must hold every down sensor
  await mock.addScenario({
    name: 'qa_xl_table', purpose: ['ask'], match: '\\[qa:xl-table\\]', priority: 50,
    turns: [{ tool_use: [{ name: 'list_problems', input: { limit: 1 } }] },
      { text: TABLE_TEXT('Sensors in a problem state (first one shown):', 'Kind', 'Count') }],
  });
  await mock.addScenario({
    name: 'qa_xl_table_he', purpose: ['ask'], match: '\\[qa:xl-table\\]', lang: 'he', priority: 60,
    turns: [{ tool_use: [{ name: 'list_problems', input: { limit: 1 } }] },
      { text: TABLE_TEXT('חיישנים במצב תקלה (מוצג הראשון):', 'סוג', 'כמות') }],
  });
  await mock.addScenario({
    name: 'qa_xl_export', purpose: ['ask'], match: '\\[qa:xl-export\\]', priority: 50,
    turns: [{ tool_use: [{ name: 'list_problems', input: { limit: 1 } }] },
      { tool_use: [{ name: 'export_table', input: { table_ref: '{{ $.table_ref }}' } }] },
      { text: 'Your Excel file is ready: use the download under this answer.' }],
  });
}

// ------------------------------------------------------------------------------------------------ file readers
function unzip(buf: Buffer): Record<string, string> {
  const eocd = buf.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  expect(eocd, 'zip end of central directory').toBeGreaterThan(0);
  const count = buf.readUInt16LE(eocd + 10);
  let off = buf.readUInt32LE(eocd + 16);
  const out: Record<string, string> = {};
  for (let i = 0; i < count; i++) {
    expect(buf.readUInt32LE(off)).toBe(0x02014b50);
    const method = buf.readUInt16LE(off + 10);
    const csize = buf.readUInt32LE(off + 20);
    const [nlen, xlen, clen] = [buf.readUInt16LE(off + 28), buf.readUInt16LE(off + 30), buf.readUInt16LE(off + 32)];
    const lho = buf.readUInt32LE(off + 42);
    const name = buf.toString('utf8', off + 46, off + 46 + nlen);
    const start = lho + 30 + buf.readUInt16LE(lho + 26) + buf.readUInt16LE(lho + 28);
    const data = buf.subarray(start, start + csize);
    out[name] = (method === 8 ? inflateRawSync(data) : data).toString('utf8');
    off += 46 + nlen + xlen + clen;
  }
  return out;
}
const unxml = (s: string) => s.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&amp;/g, '&');
type Sheet = { rows: string[][]; rtl: boolean; xml: string };
function sheet(xml: string): Sheet {
  const rows = [...xml.matchAll(/<row [^>]*>(.*?)<\/row>/g)].map((r) =>
    [...r[1].matchAll(/<c [^>]*?(?:\/>|>(.*?)<\/c>)/g)].map((c) => {
      const t = /<t[^>]*>(.*?)<\/t>/.exec(c[1] ?? '');
      if (t) return unxml(t[1]);
      return /<v>(.*?)<\/v>/.exec(c[1] ?? '')?.[1] ?? '';
    }));
  return { rows, rtl: /<sheetView[^>]*rightToLeft="1"/.test(xml), xml };
}
async function readXlsx(d: Download): Promise<{ data: Sheet; about: Sheet; parts: Record<string, string> }> {
  const parts = unzip(readFileSync((await d.path())!));
  for (const p of ['[Content_Types].xml', 'xl/workbook.xml', 'xl/styles.xml', 'xl/worksheets/sheet1.xml', 'xl/worksheets/sheet2.xml'])
    expect(Object.keys(parts), `xlsx part ${p}`).toContain(p);
  return { data: sheet(parts['xl/worksheets/sheet1.xml']), about: sheet(parts['xl/worksheets/sheet2.xml']), parts };
}
function readCsv(d: Download): Promise<string> {
  return d.path().then((p) => readFileSync(p!, 'utf8'));
}

async function download(page: Page, control: ReturnType<Page['locator']>, format: 'xlsx' | 'csv', save?: string): Promise<Download> {
  await control.getByRole('radio', { name: format === 'xlsx' ? 'Excel (.xlsx)' : 'CSV' }).click();
  const [d] = await Promise.all([page.waitForEvent('download'), control.getByTestId('table-download-link').click()]);
  expect(d.suggestedFilename()).toMatch(new RegExp(`^netmon-[\\w-]+-\\d{8}-\\d{4}\\.${format}$`));
  if (save && SHOT_DIR) { mkdirSync(SHOT_DIR, { recursive: true }); await d.saveAs(join(SHOT_DIR, save)); }
  return d;
}

async function askUi(page: Page, q: string) {
  await page.locator('main textarea').first().fill(q);
  await page.locator('main textarea').first().press('Enter');
  const answer = page.getByTestId('answer').last();
  await expect(answer).toHaveAttribute('data-status', 'complete', { timeout: 60_000 });
  await waitAnswerDone(page);
  return answer;
}

let restore: { assistantEnabled: boolean; audit: boolean; cap: number } | null = null;

test.beforeAll(async () => {
  test.setTimeout(240_000);
  api = await apiAs();
  // this spec sorts before 38-features ("fresh install: every feature OFF"): remember the state and put it back
  const before = await api.get('/api/settings');
  restore = {
    assistantEnabled: (await api.get('/api/assistant/settings')).enabled === true,
    audit: before.feature_audit_enabled === true,
    cap: before.assistant_daily_questions_per_user,
  };
  await ensureAssistant(api);
  await mock.clearModes();
  await scenarios();
  for (let i = 0; i < NAMES.length; i++) {
    const p = await problem(api, IPS[i], NAMES[i]);
    probs.push(p);
    await p.down();
  }
});
test.afterAll(async () => {
  await api.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
  for (const p of probs) { await p.ctl('ok').catch(() => undefined); await p.stop(); }
  if (restore) {
    if (!restore.assistantEnabled) await api.put('/api/assistant/settings', { enabled: false }).catch(() => undefined);
    await api.put('/api/settings', {
      feature_audit_enabled: restore.audit,
      assistant_daily_questions_per_user: restore.cap,
    }).catch(() => undefined);
  }
});

test('English: data table -> full result as XLSX and CSV; table as shown; audited', async ({ page }) => {
  test.setTimeout(150_000);
  await loginViaApi(page, undefined, '/assistant');
  const answer = await askUi(page, Q_EN);
  const controls = answer.getByTestId('table-download');
  await expect(controls).toHaveCount(2);
  const data = controls.and(page.locator('[data-kind="data"]'));
  const shown = controls.and(page.locator('[data-kind="shown"]'));
  await expect(data).toContainText('Full data from the system');
  await expect(shown).toContainText('As shown in the chat');
  // the chat table shows one row …
  expect(await answer.locator('table').first().locator('tbody tr').count()).toBe(1);
  // … the file holds every down sensor (ours included), with real header labels
  const x = await readXlsx(await download(page, data, 'xlsx', 'sample-en.xlsx'));
  expect(x.data.rtl).toBe(false);
  expect(x.data.rows[0]).toEqual(expect.arrayContaining(['Sensor', 'Device', 'Status', 'Since']));
  const devCol = x.data.rows[0].indexOf('Device');
  const devices = x.data.rows.slice(1).map((r) => r[devCol]);
  for (const n of NAMES) expect(devices, `${n} in the file`).toContain(n);
  expect(x.data.rows.length - 1).toBeGreaterThanOrEqual(3);
  expect(x.data.xml).toContain('<pane ySplit="1"'); // frozen header
  const about = Object.fromEntries(x.about.rows.map((r) => [r[0], r[1]]));
  expect(about.Question).toBe(Q_EN);
  expect(about.Source).toBe('System data: Current problems');
  expect(about['Generated by']).toBe('admin');
  expect(about['Generated at']).toMatch(/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \(.+, UTC[+-]\d\d:\d\d\)$/);
  expect(Number(about.Rows)).toBe(x.data.rows.length - 1);
  expect(about['Row limit']).toBe('All rows are included.');

  const csv = await readCsv(await download(page, data, 'csv', 'sample-en.csv'));
  expect(csv.charCodeAt(0), 'UTF-8 BOM').toBe(0xfeff);
  const lines = csv.slice(1).split('\r\n');
  expect(lines[0].split(',').slice(0, 3)).toEqual(['Sensor', 'Device', 'Status']);
  for (const n of NAMES) expect(csv).toContain(`,${n},`);
  expect(csv).toContain('# Rows,');

  // the Markdown summary table, as shown
  const s = await readXlsx(await download(page, shown, 'xlsx'));
  expect(s.data.rows[0]).toEqual(['Kind', 'Count']);
  expect(s.data.rows[1][0]).toBe('down');
  expect(Object.fromEntries(s.about.rows.map((r) => [r[0], r[1]])).Source).toMatch(/^As shown in the chat/);

  const rows = await audit(api, 'action=assistant.export');
  const mine = rows.slice(0, 3).map((r: any) => changes(r));
  expect(mine.map((c: any) => [c.source, c.format])).toEqual([['shown', 'xlsx'], ['data', 'csv'], ['data', 'xlsx']]);
  expect(mine[2]).toMatchObject({ tool: 'list_problems', capped: false });
});

test('English: "give me this in Excel" -> export_table download card', async ({ page }) => {
  test.setTimeout(120_000);
  await waitAssistantIdle(api);
  await loginViaApi(page, undefined, '/assistant');
  const answer = await askUi(page, Q_EXPORT);
  const card = answer.getByTestId('export-cards').getByTestId('table-download');
  await expect(card).toContainText('Your file is ready');
  await expect(card.getByRole('radio', { name: 'Excel (.xlsx)' })).toHaveAttribute('aria-checked', 'true');
  await expect(answer.getByTestId('tool-step').filter({ hasText: 'Preparing the file' })).toHaveCount(1);
  const x = await readXlsx(await download(page, card, 'xlsx'));
  const devCol = x.data.rows[0].indexOf('Device');
  for (const n of NAMES) expect(x.data.rows.map((r) => r[devCol])).toContain(n);
});

test('Hebrew: controls in Hebrew; right-to-left XLSX with Hebrew headers; CSV in Hebrew', async ({ page }) => {
  test.setTimeout(150_000);
  await waitAssistantIdle(api);
  await loginViaApi(page, undefined, '/');
  await page.request.patch('/api/auth/me', { data: { language: 'he' } });
  await page.addInitScript(() => localStorage.setItem('netmon.lang', 'he'));
  try {
    await page.goto('/assistant');
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    const answer = await askUi(page, Q_HE);
    await expect(answer).toContainText('חיישנים במצב תקלה');
    const data = answer.locator('[data-testid="table-download"][data-kind="data"]');
    await expect(data).toContainText('הנתונים המלאים מהמערכת');
    await expect(data.getByTestId('table-download-link')).toHaveText('הורדה');
    await expect(answer.locator('[data-testid="table-download"][data-kind="shown"]')).toContainText("כפי שמוצג בצ'אט");
    const x = await readXlsx(await download(page, data, 'xlsx', 'sample-he.xlsx'));
    expect(x.data.rtl, 'data sheet right-to-left').toBe(true);
    expect(x.about.rtl, 'about sheet right-to-left').toBe(true);
    expect(x.data.rows[0]).toEqual(expect.arrayContaining(['חיישן', 'התקן', 'מצב']));
    expect(x.parts['xl/workbook.xml']).toContain('name="נתונים"');
    const about = Object.fromEntries(x.about.rows.map((r) => [r[0], r[1]]));
    expect(about['השאלה']).toBe(Q_HE);
    expect(about['מקור']).toBe('נתוני המערכת: תקלות נוכחיות');
    const csv = await readCsv(await download(page, data, 'csv', 'sample-he.csv'));
    expect(csv.slice(1).split('\r\n')[0].split(',').slice(0, 3)).toEqual(['חיישן', 'התקן', 'מצב']);
    for (const n of NAMES) expect(csv).toContain(n);
  } finally {
    await page.request.patch('/api/auth/me', { data: { language: 'en' } });
  }
});

test('screenshots for the owner: he + en, light + dark, desktop + 390 px (deviceScaleFactor 2)', async ({ browser }) => {
  test.skip(!SHOT_DIR, 'EXCEL_SHOT_DIR not set');
  test.setTimeout(300_000);
  await waitAssistantIdle(api);
  mkdirSync(SHOT_DIR, { recursive: true });
  const en = (await askOk(api, Q_EN)).msg.conversation_id;
  const he = (await askOk(api, Q_HE)).msg.conversation_id;
  try {
    for (const lang of ['en', 'he'] as const) {
      await api.patch('/api/auth/me', { language: lang });
      for (const theme of ['light', 'dark'] as const) {
        for (const vp of [{ name: 'desktop', width: 1440, height: 900 }, { name: '390', width: 390, height: 844 }]) {
          const ctx = await browser.newContext({ viewport: { width: vp.width, height: vp.height }, deviceScaleFactor: 2, colorScheme: theme });
          const page = await ctx.newPage();
          await loginViaApi(page, undefined, '/', { prefs: { theme } });
          await page.addInitScript((l) => localStorage.setItem('netmon.lang', l), lang);
          await page.goto(`/assistant/c/${lang === 'en' ? en : he}`);
          const answer = page.getByTestId('answer').last();
          await expect(answer.getByTestId('table-download')).toHaveCount(2, { timeout: 30_000 });
          // the tables and their controls in the middle of the screen (above the sticky composer at 390 px)
          await answer.locator('table').first().evaluate((el, phone) => {
            el.scrollIntoView({ block: phone ? 'start' : 'center' });
            if (phone) window.scrollBy(0, -90);
          }, vp.width < 600);
          await page.screenshot({ path: join(SHOT_DIR, `chat-table-${lang}-${theme}-${vp.name}.png`) });
          await ctx.close();
        }
      }
    }
  } finally {
    await api.patch('/api/auth/me', { language: 'en' });
    await api.patch('/api/auth/me', { preferences: { theme: null } }).catch(() => undefined);
  }
});
