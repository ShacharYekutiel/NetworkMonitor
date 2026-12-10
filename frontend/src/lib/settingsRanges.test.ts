// [help] Every range / default the forms and the (i) help texts show equals the backend's: the
// `Field(ge=…, le=…)` of the PUT /api/settings schema and the code default (`"key": value`).
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { SETTING_RANGES, type SettingRange } from './settingsRanges';
import { SNMP_RANGES } from './snmp';
import { SOURCE_ADDRESSES_MAX } from '../components/EntityForms';

function pyFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((f) => {
    const p = join(dir, f);
    if (statSync(p).isDirectory()) return pyFiles(p);
    return f.endsWith('.py') ? [p] : [];
  });
}
const backend = pyFiles(resolve(__dirname, '../../../backend/netmon'))
  .map((f) => readFileSync(f, 'utf8'))
  .join('\n');
/** a number literal, or a module constant (`NAME = 720`) */
const num = (s: string): number => {
  if (/^[\d_]+$/.test(s)) return Number(s.replace(/_/g, ''));
  const c = new RegExp(`\\b${s}\\s*=\\s*([\\d_]+)\\b`).exec(backend);
  return c ? Number(c[1].replace(/_/g, '')) : NaN;
};

describe('SETTING_RANGES matches the backend', () => {
  for (const [key, r] of Object.entries(SETTING_RANGES) as [string, SettingRange][]) {
    it(key, () => {
      const field = new RegExp(
        `\\b${key}: int \\| None = Field\\(\\s*default=None,\\s*ge=(\\w+),\\s*le=(\\w+)`,
      ).exec(backend);
      expect(field, `${key}: schema Field(ge, le) not found`).not.toBeNull();
      expect(num(field![1]), `${key} ge`).toBe(r.zeroOff ? 0 : r.min);
      expect(num(field![2]), `${key} le`).toBe(r.max);
      const def = new RegExp(`"${key}": ([\\d_]+),`).exec(backend);
      expect(def, `${key}: code default not found`).not.toBeNull();
      expect(num(def![1]), `${key} default`).toBe(r.def);
    });
  }
});

describe('other ranges the help texts show match the backend', () => {
  it('SNMP credentials (SnmpIn)', () => {
    const cls = /class SnmpIn\([\s\S]*?\n\n/.exec(backend)?.[0] ?? '';
    for (const [k, r] of Object.entries(SNMP_RANGES)) {
      const m = new RegExp(`\\b${k}: int = Field\\(default=(\\d+), ge=(\\d+), le=(\\d+)\\)`).exec(
        cls,
      );
      expect(m, k).not.toBeNull();
      expect([num(m![1]), num(m![2]), num(m![3])], k).toEqual([r.def, r.min, r.max]);
    }
  });
  it('source addresses of a device', () => {
    expect(num(/MAX_SOURCE_ADDRESSES = (\d+)/.exec(backend)![1])).toBe(SOURCE_ADDRESSES_MAX);
  });
});
