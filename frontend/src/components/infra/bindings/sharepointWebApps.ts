// [infra-S7] S7-F1: the pure parts of the farm's `web_apps` list (architecture § IT.12.7, plan row
// NL-V): a web application's `host` is the request's **vhost** (the Host header and TLS SNI name; the
// connection still goes to the device's address) and so a DNS host name only — no IP address, scheme,
// port, path, user name / password or whitespace (the server answers 422 too). A pasted URL fills
// host / scheme / port / path; a URL with a user name or password is refused (S7 sends no credential
// to web applications). The per-URL bounds `warning_ms` / `down_ms`: empty or 0 = the setting.
import type { ObjectRow } from './objectList';

export const VHOST_MAX = 253;
const LABEL_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i;

export type VhostError =
  | 'scheme'
  | 'userinfo'
  | 'port'
  | 'path'
  | 'space'
  | 'ip'
  | 'too_long'
  | 'invalid';

/** Why a text is not a DNS host name (null = it is one); empty text is left to "required". */
export function vhostError(raw: string): VhostError | null {
  const v = raw;
  if (v === '') return null;
  if (/\s/.test(v) || /[\r\n]/.test(v)) return 'space';
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(v)) return 'scheme';
  if (v.includes('@')) return 'userinfo';
  if (v.includes('/') || v.includes('?') || v.includes('#')) return 'path';
  // an IPv6 literal ("[::1]", "fe80::1") before the port check: it holds colons too
  if (v.startsWith('[') || (v.match(/:/g) ?? []).length > 1) return 'ip';
  if (v.includes(':')) return 'port';
  const name = v.endsWith('.') ? v.slice(0, -1) : v;
  if (name.length > VHOST_MAX) return 'too_long';
  const labels = name.split('.');
  // an IPv4 literal, or any name whose last label is numeric (RFC 1123 § 2.1: never a TLD)
  if (/^\d+$/.test(labels[labels.length - 1])) return 'ip';
  if (!labels.every((l) => LABEL_RE.test(l))) return 'invalid';
  return null;
}

export type ParsedUrl =
  | { ok: true; host: string; scheme: 'https' | 'http'; port: string; path: string }
  | { ok: false; error: 'userinfo' | 'scheme' | 'ip' | 'invalid' };

/**
 * A pasted web address as the item's fields: `https://intranet.example.test:8443/sites/hr?x=1` →
 * host `intranet.example.test`, scheme `https`, port `8443` (empty for the scheme's own), path
 * `/sites/hr?x=1` (the fragment is dropped). Without a scheme, https is assumed.
 */
export function parseWebAppUrl(text: string): ParsedUrl {
  const t = text.trim();
  if (!t) return { ok: false, error: 'invalid' };
  const withScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(t) ? t : `https://${t}`;
  let u: URL;
  try {
    u = new URL(withScheme);
  } catch {
    return { ok: false, error: 'invalid' };
  }
  if (u.username || u.password) return { ok: false, error: 'userinfo' };
  const scheme = u.protocol.replace(/:$/, '').toLowerCase();
  if (scheme !== 'https' && scheme !== 'http') return { ok: false, error: 'scheme' };
  const host = u.hostname.toLowerCase();
  const e = vhostError(host);
  if (e === 'ip') return { ok: false, error: 'ip' };
  if (e) return { ok: false, error: 'invalid' };
  return {
    ok: true,
    host,
    scheme,
    port: u.port,
    path: `${u.pathname || '/'}${u.search}`,
  };
}

/** The URL a row checks, for display (`https://host[:port]/path`). */
export function webAppUrl(r: ObjectRow): string {
  const scheme = r.scheme || 'https';
  const port = (r.port ?? '').trim();
  const path = (r.path ?? '').trim() || '/';
  return `${scheme}://${(r.host ?? '').trim()}${port ? `:${port}` : ''}${path}`;
}

/** A per-URL bound that follows the setting: empty or 0 (architecture § IT.12.7, item 30). */
export function followsSetting(raw: string | undefined): boolean {
  const t = (raw ?? '').trim();
  return t === '' || Number(t) === 0;
}

/** The bound in effect for a row: its own value, else the setting's. */
export function effectiveBound(raw: string | undefined, setting: number): number {
  return followsSetting(raw) ? setting : Number(raw);
}

/**
 * Item checks the generic list does not know (keys of `s7.web.err.*`): the host as a vhost, and
 * `down_ms` not below `warning_ms` once both are in effect (the settings' own cross-key rule).
 */
export function webAppRowErrors(
  r: ObjectRow,
  settings: { warning: number; down: number },
): Record<string, string> {
  const out: Record<string, string> = {};
  const h = vhostError((r.host ?? '').trim());
  if (h) out.host = `s7.web.err.${h}`;
  const w = effectiveBound(r.warning_ms, settings.warning);
  const d = effectiveBound(r.down_ms, settings.down);
  if (Number.isFinite(w) && Number.isFinite(d) && d < w) out.down_ms = 's7.web.err.downBelowWarning';
  return out;
}

/** Member requests one pass sends: items checked on members × members (architecture § IT.12.7). */
export function memberRequests(rows: ObjectRow[], members: number): number {
  return rows.filter((r) => r.via_members === 'true').length * members;
}
