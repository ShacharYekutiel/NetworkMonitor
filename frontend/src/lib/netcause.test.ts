// [1.10.0] owner item 3: every connection-failure cause and hint code of the backend
// (netmon/util/netcause.py) has an en and a he text, with the same placeholders.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import en from '../i18n/locales/en.json';
import he from '../i18n/locales/he.json';
import { ApiError } from '../api/client';
import { apiNetCause, NET_CAUSES, NET_HINT_CODES, stepsCarryCause, withNetCause } from './netcause';
import i18n from '../i18n';

type Tree = { netcause: { cause: Record<string, string>; hint: Record<string, string> } };
const EN = (en as unknown as Tree).netcause;
const HE = (he as unknown as Tree).netcause;
const ph = (s: string) => [...s.matchAll(/\{\{(\w+)\}\}/g)].map((m) => m[1]).sort();

function backendTuple(name: string): string[] {
  const src = readFileSync(resolve(__dirname, '../../../backend/netmon/util/netcause.py'), 'utf8');
  const m = new RegExp(`^${name}[^=]*= \\(([^)]*)\\)`, 'm').exec(src);
  if (!m) throw new Error(`${name} not found`);
  return [...m[1].matchAll(/"(\w+)"/g)].map((x) => x[1]);
}
function backendHintCodes(): string[] {
  const src = readFileSync(resolve(__dirname, '../../../backend/netmon/util/netcause.py'), 'utf8');
  const block = /^HINT_TEXTS[^{]*\{([\s\S]*?)^\}/m.exec(src)![1];
  return [...block.matchAll(/^ {4}"(\w+)": \(/gm)].map((x) => x[1]);
}

describe('netcause texts (parity)', () => {
  it('the client lists are the backend lists', () => {
    expect([...NET_CAUSES]).toEqual(backendTuple('CAUSES'));
    expect([...NET_HINT_CODES].sort()).toEqual(backendHintCodes().sort());
  });

  it('every cause and hint code has an en and a he text, and nothing else', () => {
    expect(Object.keys(EN.cause).sort()).toEqual([...NET_CAUSES].sort());
    expect(Object.keys(HE.cause).sort()).toEqual([...NET_CAUSES].sort());
    expect(Object.keys(EN.hint).sort()).toEqual([...NET_HINT_CODES].sort());
    expect(Object.keys(HE.hint).sort()).toEqual([...NET_HINT_CODES].sort());
    for (const c of NET_CAUSES) {
      expect(EN.cause[c], c).toBeTruthy();
      expect(HE.cause[c], c).toMatch(/[֐-׿]/);
    }
    for (const c of NET_HINT_CODES) {
      expect(HE.hint[c], c).toMatch(/[֐-׿]/);
      expect(ph(HE.hint[c]), c).toEqual(ph(EN.hint[c]));
    }
  });

  it('the untrusted-CA hint names deploy/certs, the CA directory and the env variable', () => {
    for (const text of [EN.hint.net_tls_ca, HE.hint.net_tls_ca]) {
      expect(text).toContain('deploy/certs');
      expect(text).toContain('/etc/netmon/certs');
      expect(text).toContain('NETMON_EXTRA_CA_FILE');
    }
  });
});

describe('apiNetCause', () => {
  const hints = [{ code: 'net_dns', text: 'x', values: { host: 'h' } }];

  it('reads error.cause / error.hints; none for other errors', () => {
    const e = new ApiError(502, 'smtp_error', 'm', null, 'dns', hints);
    expect(apiNetCause(e)).toEqual({ cause: 'dns', hints });
    expect(apiNetCause(new ApiError(502, 'smtp_error', 'm'))).toBeNull();
    expect(apiNetCause(new Error('x'))).toBeNull();
  });

  it('the steps carry it: the error box does not repeat it', () => {
    const steps = [{ step: 'connect', ok: false, cause: 'dns', hints }];
    const e = new ApiError(502, 'http_error', 'm', [{ steps } as never], 'dns', hints);
    expect(stepsCarryCause(e)).toBe(true);
    expect(stepsCarryCause(new ApiError(502, 'snmp_error', 'm', null, 'dns', hints))).toBe(false);
  });

  it('a toast gets the plain cause in the reader language', async () => {
    const e = new ApiError(502, 'webhook_error', 'ConnectError', null, 'refused', []);
    await i18n.changeLanguage('he');
    expect(withNetCause(i18n.t, 'נכשל', e)).toBe('נכשל — החיבור נדחה');
    await i18n.changeLanguage('en');
    expect(withNetCause(i18n.t, 'Failed', e)).toBe('Failed — The connection was refused');
    expect(withNetCause(i18n.t, 'Failed', new Error('x'))).toBe('Failed');
  });
});
