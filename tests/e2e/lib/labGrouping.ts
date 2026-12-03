// [grouping] Release 1.8.0 helpers (docs/alert-grouping.md § Acceptance tests): a killable lab target per device
// (tests/sim/grouping_lab.py: HTTP :8080, TCP :9000 / :9001 on 127.0.0.181-.186), outages made with iptables in
// the OUTPUT chain so ping, HTTP and TCP fail at the same moment ("kill") or one service fails while the host
// still answers ping ("break"); fixtures for the "All" rule, channels, overrides, incidents and webhooks.
//
// Every iptables rule carries the comment "netmon-e2e-grp"; cleanupNet() removes all of them (afterAll of every
// spec, and the start of the next one). Sensors are checked on demand with POST /api/sensors/{id}/run right after a
// change, so a failure is detected within a second instead of up to one 10 s interval (the timing assertions of
// the spec measure from the status-change events, not from the iptables call).
import { expect, type Page } from '@playwright/test';
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { existsSync, mkdirSync } from 'node:fs';
import { connect } from 'node:net';
import { join } from 'node:path';
import { Api, WEBHOOK_URL, uid, webhookRecords } from './helpers';
import { PY, SIM_DIR, TELEGRAM_MOCK_URL, TG_CHAT_OK, TG_VALID_TOKEN, raw } from './lab';

export const IP = { sw: '127.0.0.181', two: '127.0.0.182', parent: '127.0.0.183', sw2: '127.0.0.184' } as const;
const ALL_IPS = ['127.0.0.181', '127.0.0.182', '127.0.0.183', '127.0.0.184'];
export const COMMENT = 'netmon-e2e-grp';
export const SHOT_DIR_GROUPING =
  process.env.QA_GROUPING_SHOT_DIR ?? join(__dirname, '..', 'test-results', 'screenshots', 'qa-grouping');
export const SMTP_SINK_URL = process.env.SMTP_SINK_URL ?? '';
export const SMTP_PORT = Number(process.env.SMTP_PORT ?? 0);
export const TEAMS_CONTROL_URL = process.env.TEAMS_CONTROL_URL ?? '';
export const TEAMS_MOCK_PORT = Number(process.env.TEAMS_MOCK_PORT ?? process.env.TEAMS_PORT ?? 0);

// ---------------------------------------------------------------- network (iptables)
function ipt(args: string[]): { status: number | null; stderr: string } {
  const r = spawnSync('iptables', ['-w', ...args], { encoding: 'utf8', timeout: 20_000 });
  return { status: r.status, stderr: r.stderr };
}
/** iptables usable (root in the e2e container); the specs skip otherwise. */
export function haveIptables(): boolean {
  return ipt(['-S', 'OUTPUT']).status === 0;
}
function rule(op: '-I' | '-D', ip: string, match: string[]) {
  const r = ipt([op, 'OUTPUT', '-d', ip, ...match, '-m', 'comment', '--comment', COMMENT, ...target(match)]);
  if (op === '-I' && r.status !== 0) throw new Error(`iptables ${op} ${ip} ${match.join(' ')}: ${r.stderr}`);
}
function target(match: string[]): string[] {
  return match.includes('icmp') ? ['-j', 'DROP'] : ['-j', 'REJECT', '--reject-with', 'tcp-reset'];
}
const ICMP = ['-p', 'icmp'];
const TCP = ['-p', 'tcp'];
const port = (p: number) => ['-p', 'tcp', '--dport', String(p)];
/** The whole target stops answering: ping times out, every TCP connection is refused. */
export function killHost(ip: string) {
  rule('-I', ip, ICMP);
  rule('-I', ip, TCP);
}
export function reviveHost(ip: string) {
  rule('-D', ip, ICMP);
  rule('-D', ip, TCP);
}
/** Ping only (the host stops answering ICMP; services unchanged). */
export const killPing = (ip: string) => rule('-I', ip, ICMP);
export const revivePing = (ip: string) => rule('-D', ip, ICMP);
/** One service refuses connections while the host still answers ping. */
export const breakPort = (ip: string, p: number) => rule('-I', ip, port(p));
export const fixPort = (ip: string, p: number) => rule('-D', ip, port(p));
/** Removes every rule of these specs (by comment). */
export function cleanupNet(): void {
  const r = spawnSync('iptables', ['-w', '-S', 'OUTPUT'], { encoding: 'utf8' });
  for (const line of (r.stdout ?? '').split('\n')) {
    if (!line.includes(COMMENT) || !line.startsWith('-A ')) continue;
    const args = line.slice(3).match(/"[^"]*"|\S+/g)!.map((a) => a.replace(/^"|"$/g, ''));
    ipt(['-D', ...args]);
  }
}

// ---------------------------------------------------------------- the lab process
let labProc: ChildProcess | null = null;
function tcpOpen(host: string, p: number): Promise<boolean> {
  return new Promise((res) => {
    const s = connect({ host, port: p, timeout: 1000 });
    s.on('connect', () => (s.destroy(), res(true)));
    s.on('error', () => res(false));
    s.on('timeout', () => (s.destroy(), res(false)));
  });
}
/** Starts tests/sim/grouping_lab.py unless it already answers (another spec of the run started it). */
export async function startGroupingLab(): Promise<void> {
  cleanupNet();
  if (await tcpOpen(IP.sw, 9000)) return;
  const py = existsSync(PY) ? PY : 'python3';
  labProc = spawn(py, [join(SIM_DIR, 'grouping_lab.py'), '--hosts', ALL_IPS.join(',')], { stdio: 'ignore', detached: false });
  await expect.poll(() => tcpOpen(IP.sw, 9000), { timeout: 15_000, message: 'grouping lab up' }).toBe(true);
}
export function stopGroupingLab(): void {
  cleanupNet();
  if (labProc && labProc.exitCode === null) labProc.kill('SIGTERM');
  labProc = null;
}

// ---------------------------------------------------------------- devices
export type SensorKey = 'ping' | 'http' | 'tcp' | 'tcp2';
export type LabDevice = { device: any; s: Record<SensorKey, any>; ids: number[]; ip: string; name: string };
const SENSOR_BODY: Record<SensorKey, Record<string, unknown>> = {
  ping: { name: 'Ping', type: 'ping', config: { count: 1, timeout_ms: 500 } },
  http: { name: 'HTTP', type: 'http', config: { url: 'http://{host}:8080/', keyword: 'sim OK', timeout_s: 3 } },
  tcp: { name: 'TCP', type: 'tcp_port', config: { port: 9000, timeout_s: 3 } },
  tcp2: { name: 'TCP2', type: 'tcp_port', config: { port: 9001, timeout_s: 3 } },
};
export const PORT: Record<Exclude<SensorKey, 'ping'>, number> = { http: 8080, tcp: 9000, tcp2: 9001 };

/**
 * A lab device on `ip` with the given sensors (default Ping, HTTP, TCP, TCP2 = 4 sensors ≥ N), all up before
 * it returns. `grouping` = the device's alert_grouping override (e.g. {window_s: 15} to keep tests short).
 */
export async function labDevice(
  api: Api,
  opts: { ip: string; name?: string; group_id: number; sensors?: SensorKey[]; grouping?: Record<string, unknown>; extra?: Record<string, unknown> },
): Promise<LabDevice> {
  const name = opts.name ?? uid('lab-sw');
  const device = await api.post('/api/devices', {
    group_id: opts.group_id,
    name,
    host: opts.ip,
    auto_sensors: [],
    ...(opts.grouping ? { alert_grouping: opts.grouping } : {}),
    ...(opts.extra ?? {}),
  });
  const s = {} as Record<SensorKey, any>;
  for (const k of opts.sensors ?? (['ping', 'http', 'tcp', 'tcp2'] as SensorKey[])) {
    s[k] = await api.post('/api/sensors', { device_id: device.id, interval_s: 10, ...SENSOR_BODY[k] });
  }
  const ids = Object.values(s).map((x) => x.id);
  const d: LabDevice = { device, s, ids, ip: opts.ip, name };
  await checkNow(api, d);
  await waitStatuses(api, ids, 'up');
  return d;
}

/** Runs every sensor's check now (POST /api/sensors/{id}/run). */
export async function checkNow(api: Api, d: LabDevice | number[]): Promise<void> {
  const ids = Array.isArray(d) ? d : d.ids;
  await Promise.all(ids.map((id) => raw(api, 'POST', `/api/sensors/${id}/run`)));
}

export async function waitStatuses(api: Api, ids: number[], status: string | string[], timeout = 45_000): Promise<void> {
  const want = Array.isArray(status) ? status : [status];
  await expect
    .poll(
      async () => {
        const out: string[] = [];
        for (const id of ids) out.push((await api.get(`/api/sensors/${id}`)).status);
        return out.every((x) => want.includes(x)) ? 'ok' : out.join(',');
      },
      { timeout, intervals: [500, 1000, 2000], message: `sensors ${ids} -> ${want}` },
    )
    .toBe('ok');
}

export async function deleteDevice(api: Api, d: LabDevice | null | undefined): Promise<void> {
  if (d) await raw(api, 'DELETE', `/api/devices/${d.device.id}`);
}

// ---------------------------------------------------------------- channels, rules, settings
export async function webhookChannel(api: Api, path: string): Promise<number> {
  return (await api.post('/api/notification-channels', { name: uid('qa-grp-hook'), type: 'webhook', enabled: true, config: { url: `${WEBHOOK_URL}${path}` } })).id;
}
export async function telegramChannel(api: Api, extra: Record<string, unknown> = {}): Promise<number> {
  return (
    await api.post('/api/notification-channels', {
      name: uid('qa-grp-tg'), type: 'telegram', enabled: true,
      config: { bot_token: TG_VALID_TOKEN, chat_id: TG_CHAT_OK, parse_mode: 'HTML', disable_notification: false, ack_buttons: false, ack_link: false, ...extra },
    })
  ).id;
}
export async function emailChannel(api: Api, to = 'noc-grouping@example.test'): Promise<number | null> {
  if (!SMTP_SINK_URL || !SMTP_PORT) return null;
  await api.put('/api/settings', { smtp: { host: '127.0.0.1', port: SMTP_PORT, security: 'none', username: '', password: '', from_address: 'netmon@example.test', from_name: 'NetworkMonitor QA' } });
  return (await api.post('/api/notification-channels', { name: uid('qa-grp-mail'), type: 'email', enabled: true, config: { to: [to] } })).id;
}
export async function teamsChannel(api: Api): Promise<number | null> {
  if (!TEAMS_CONTROL_URL || !TEAMS_MOCK_PORT) return null;
  const url = `https://localhost:${TEAMS_MOCK_PORT}/workflows/qagrp/triggers/manual/paths/invoke?api-version=2016-06-01&sig=QAGRP`;
  return (await api.post('/api/notification-channels', { name: uid('qa-grp-teams'), type: 'teams', enabled: true, config: { url } })).id;
}

/** The design's global rule "All" (down, warning, up; delay 0) unless overridden. */
export async function allRule(api: Api, channel_ids: number[], extra: Record<string, unknown> = {}): Promise<any> {
  return api.post('/api/alert-rules', { name: uid('All'), on_statuses: ['down', 'warning', 'up'], delay_s: 0, enabled: true, channel_ids, ...extra });
}
export async function deleteRule(api: Api, r: any): Promise<void> {
  if (r?.id) await raw(api, 'DELETE', `/api/alert-rules/${r.id}`);
}

/**
 * Other specs' enabled global rules would add rows (other channels, delays) for the lab devices; they are
 * disabled for the duration of a grouping spec and restored afterwards.
 */
export async function quarantineGlobalRules(api: Api): Promise<number[]> {
  const rules = (await api.get('/api/alert-rules?sensor_id=global&page_size=500')).items as any[];
  const off: number[] = [];
  for (const r of rules) {
    if (r.enabled && !String(r.name).startsWith('All-')) {
      await api.patch(`/api/alert-rules/${r.id}`, { enabled: false });
      off.push(r.id);
    }
  }
  return off;
}
export async function restoreGlobalRules(api: Api, ids: number[]): Promise<void> {
  for (const id of ids) await raw(api, 'PATCH', `/api/alert-rules/${id}`, { enabled: true });
}

export const GROUPING_DEFAULTS = {
  alert_grouping_enabled: true,
  alert_grouping_min_sensors: 3,
  alert_grouping_window_s: 30,
  alert_grouping_join_max_age_h: 24,
  alert_grouping_mode: 'wait',
  alert_hold_events_enabled: true,
};
export async function resetGroupingSettings(api: Api): Promise<void> {
  await api.put('/api/settings', GROUPING_DEFAULTS);
}

// ---------------------------------------------------------------- notifications
/** Webhook records on `path` about device `deviceId` (sensor or incident messages). */
export async function hooksFor(path: string, deviceId: number): Promise<any[]> {
  return (await webhookRecords()).filter((r) => r.path === path && r.body?.device?.id === deviceId);
}
export const incidentHooks = (recs: any[], stage?: string) =>
  recs.filter((r) => r.body.event === 'device.incident' && (!stage || r.body.stage === stage));
export const sensorHooks = (recs: any[], stage?: string) =>
  recs.filter((r) => String(r.body.event).startsWith('sensor.') && (!stage || r.body.stage === stage));

export async function tgMessages(): Promise<any[]> {
  const r = await fetch(`${TELEGRAM_MOCK_URL}/_messages`);
  return ((await r.json()) as any[]).filter((m) => m.method_name === 'sendMessage' && m.status === 200);
}
/** Delivered Telegram messages mentioning the device name. */
export async function tgFor(name: string): Promise<any[]> {
  return (await tgMessages()).filter((m) => String(m.body?.text ?? '').includes(name));
}
export async function smtpFor(name: string): Promise<any[]> {
  if (!SMTP_SINK_URL) return [];
  const all = (await (await fetch(`${SMTP_SINK_URL}/messages`)).json()) as any[];
  return all.filter((m) => String(m.subject ?? '').includes(name));
}
export async function teamsFor(name: string): Promise<any[]> {
  if (!TEAMS_CONTROL_URL) return [];
  const all = (await (await fetch(`${TEAMS_CONTROL_URL}/records`)).json()) as any[];
  return all.filter((r) => JSON.stringify(r.body ?? '').includes(name));
}

// ---------------------------------------------------------------- incidents, events, pending
export async function incidents(api: Api, deviceId: number, state = 'all'): Promise<any[]> {
  return (await api.get(`/api/device-incidents?device_id=${deviceId}&state=${state}&page_size=100`)).items;
}
export async function incidentDetail(api: Api, id: number): Promise<any> {
  return api.get(`/api/device-incidents/${id}`);
}
export async function waitIncident(api: Api, deviceId: number, pred: (i: any) => boolean, timeout = 60_000, message = 'incident'): Promise<any> {
  let hit: any = null;
  await expect
    .poll(
      async () => {
        hit = (await incidents(api, deviceId)).find(pred) ?? null;
        return !!hit;
      },
      { timeout, intervals: [500, 1000], message },
    )
    .toBe(true);
  return hit;
}
export async function deviceEvents(api: Api, deviceId: number, query = ''): Promise<any[]> {
  return (await api.get(`/api/events?device_id=${deviceId}&page_size=500${query ? `&${query}` : ''}`)).items;
}
/** The status-change events of the device (oldest first). */
export async function statusChanges(api: Api, deviceId: number): Promise<any[]> {
  // noise=include: the 1.7.0 debounce hides a single unconfirmed change from the default list
  return (await deviceEvents(api, deviceId, 'kind=status_change&noise=include')).sort((a, b) => Date.parse(a.time) - Date.parse(b.time));
}
export const secs = (a: string | number, b: string | number) =>
  ((typeof b === 'number' ? b : Date.parse(b)) - (typeof a === 'number' ? a : Date.parse(a))) / 1000;

export function shotDir(): string {
  mkdirSync(SHOT_DIR_GROUPING, { recursive: true });
  return SHOT_DIR_GROUPING;
}
export const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

// ---------------------------------------------------------------- one spec's fixture
export type Suite = {
  api: Api;
  gid: number;
  hook: string;
  hookId: number;
  tg: number;
  mail: number | null;
  quarantined: number[];
  devices: LabDevice[];
  rules: any[];
};
/** Lab up, defaults restored, other global rules parked, a webhook path / Telegram / email channel. */
export async function suiteSetup(api: Api, tag: string, groupId: number): Promise<Suite> {
  await startGroupingLab();
  await raw(api, 'PUT', '/api/test/clock', { offset_s: 0 });
  await resetGroupingSettings(api);
  const hook = `/${tag}-${Date.now().toString(36)}`;
  return {
    api,
    gid: groupId,
    hook,
    hookId: await webhookChannel(api, hook),
    tg: await telegramChannel(api),
    mail: await emailChannel(api),
    quarantined: await quarantineGlobalRules(api),
    devices: [],
    rules: [],
  };
}
export async function suiteTeardown(s: Suite | undefined): Promise<void> {
  cleanupNet();
  if (!s) return;
  const failed: string[] = [];
  await raw(s.api, 'PUT', '/api/test/clock', { offset_s: 0 });
  for (const r of s.rules) await mustDelete(s.api, `/api/alert-rules/${r?.id}`, r?.id, failed);
  for (const d of s.devices) await mustDelete(s.api, `/api/devices/${d?.device?.id}`, d?.device?.id, failed);
  await raw(s.api, 'PUT', '/api/settings', GROUPING_DEFAULTS);
  await restoreGlobalRules(s.api, s.quarantined);
  for (const id of [s.hookId, s.tg, s.mail]) if (id) await raw(s.api, 'PATCH', `/api/notification-channels/${id}`, { enabled: false });
  throwIfLeftovers('suiteTeardown', failed);
}
/** Removes the per-test devices and rules (end of a test), keeping the channels. */
export async function testCleanup(s: Suite): Promise<void> {
  cleanupNet();
  const failed: string[] = [];
  await raw(s.api, 'PUT', '/api/test/clock', { offset_s: 0 });
  for (const r of s.rules.splice(0)) await mustDelete(s.api, `/api/alert-rules/${r?.id}`, r?.id, failed);
  for (const d of s.devices.splice(0)) await mustDelete(s.api, `/api/devices/${d?.device?.id}`, d?.device?.id, failed);
  await raw(s.api, 'PUT', '/api/settings', GROUPING_DEFAULTS);
  throwIfLeftovers('testCleanup', failed);
}
/**
 * A cleanup DELETE must answer 204 (deleted) or 404 (already gone). Anything else (a 500, a reset
 * connection) is recorded and the cleanup goes on with the other objects; the caller then fails
 * loudly, so a device or rule never silently survives into the next spec (CI run 47380606690: a
 * device left by 108 was notified in 110).
 */
async function mustDelete(api: Api, path: string, id: unknown, failed: string[]): Promise<void> {
  if (id === undefined || id === null) return;
  try {
    const r = await raw(api, 'DELETE', path);
    if (r.status !== 204 && r.status !== 404) failed.push(`DELETE ${path} -> ${r.status} ${r.text.slice(0, 300)}`);
  } catch (e) {
    failed.push(`DELETE ${path} -> ${String((e as Error)?.message ?? e).slice(0, 300)}`);
  }
}
function throwIfLeftovers(where: string, failed: string[]): void {
  if (failed.length) throw new Error(`${where}: ${failed.length} cleanup delete(s) failed, objects may be left over:\n${failed.join('\n')}`);
}
export async function suiteDevice(s: Suite, opts: Omit<Parameters<typeof labDevice>[1], 'group_id'> & { group_id?: number }): Promise<LabDevice> {
  const d = await labDevice(s.api, { group_id: s.gid, ...opts });
  s.devices.push(d);
  return d;
}
export async function suiteRule(s: Suite, extra: Record<string, unknown> = {}, channels?: number[]): Promise<any> {
  const r = await allRule(s.api, channels ?? [s.hookId, s.tg, ...(s.mail ? [s.mail] : [])], extra);
  s.rules.push(r);
  return r;
}
/** Kill the device's target and run its checks now; returns the epoch ms of the kill. */
export async function kill(s: Suite, d: LabDevice): Promise<number> {
  const t = Date.now();
  killHost(d.ip);
  await checkNow(s.api, d);
  return t;
}
export async function revive(s: Suite, d: LabDevice): Promise<void> {
  reviveHost(d.ip);
  await checkNow(s.api, d);
}
/** Plain text of a Telegram HTML message. */
export const tgText = (m: any) => {
  // Tags are removed until none is left (one pass can leave a tag put together from two halves),
  // and every entity is decoded in a single pass, so nothing is decoded twice.
  let t = String(m.body.text ?? '');
  for (let prev = ''; prev !== t; ) {
    prev = t;
    t = t.replace(/<[^>]+>/g, '');
  }
  const ENT: Record<string, string> = { '&lt;': '<', '&gt;': '>', '&amp;': '&', '&quot;': '"' };
  return t.replace(/&(?:lt|gt|amp|quot);/g, (e) => ENT[e]);
};

/** Horizontal page overflow and the widest elements sticking out (for the message). */
export async function horizontalOverflowOf(page: Page): Promise<{ scrollWidth: number; clientWidth: number; offenders: string[] }> {
  return page.evaluate(() => {
    const cw = document.documentElement.clientWidth;
    const offenders: string[] = [];
    for (const el of Array.from(document.querySelectorAll('body *'))) {
      const r = (el as HTMLElement).getBoundingClientRect();
      if (r.width > 0 && (r.right > cw + 1 || r.left < -1) && offenders.length < 5) {
        const id = (el as HTMLElement).dataset.testid;
        offenders.push(`${el.tagName.toLowerCase()}${id ? `[${id}]` : ''}(${Math.round(r.left)}..${Math.round(r.right)})`);
      }
    }
    return { scrollWidth: document.documentElement.scrollWidth, clientWidth: cw, offenders };
  });
}
