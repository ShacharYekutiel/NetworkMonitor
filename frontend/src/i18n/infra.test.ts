// [dash-D1] The infra-line strings: same key set in both languages, merged under `infra.*`, and
// every static `ti('…')` key used in the source exists (the shared static-key test covers `t()`).
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { afterAll, describe, expect, it } from 'vitest';
import en from './locales/en.json';
import he from './locales/he.json';
import infraEn from './locales/infra.en.json';
import infraHe from './locales/infra.he.json';
import i18n from './index';

type Tree = { [k: string]: string | Tree };
function flatten(obj: Tree, prefix = ''): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix}.${k}` : k;
    if (typeof v === 'string') out[key] = v;
    else Object.assign(out, flatten(v, key));
  }
  return out;
}
const PLURAL_RE = /_(zero|one|two|few|many|other)$/;
const baseKeys = (flat: Record<string, string>) =>
  [...new Set(Object.keys(flat).map((k) => k.replace(PLURAL_RE, '')))].sort();
const hasKey = (flat: Record<string, string>, k: string) => k in flat || `${k}_other` in flat;

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((f) => {
    const p = join(dir, f);
    if (statSync(p).isDirectory()) return sourceFiles(p);
    return /\.(ts|tsx)$/.test(f) && !/\.test\./.test(f) ? [p] : [];
  });
}

const enFlat = flatten(infraEn as Tree);
const heFlat = flatten(infraHe as Tree);

afterAll(async () => {
  await i18n.changeLanguage('en');
});

describe('[dash-D1] infra i18n', () => {
  it('has the same key set in English and Hebrew (plural forms folded)', () => {
    expect(baseKeys(heFlat)).toEqual(baseKeys(enFlat));
  });

  it('has no empty strings and the same interpolation variables', () => {
    const vars = (s: string) =>
      [...new Set([...s.matchAll(/\{\{(\w+)\}\}/g)].map((m) => m[1]))].sort();
    for (const [k, v] of Object.entries(enFlat)) {
      expect(v.trim(), k).not.toBe('');
      const base = k.replace(PLURAL_RE, '');
      const heV = heFlat[k] ?? heFlat[`${base}_other`] ?? heFlat[base];
      expect(heV?.trim(), k).toBeTruthy();
      expect(
        vars(heV).filter((x) => x !== 'count'),
        k,
      ).toEqual(vars(v).filter((x) => x !== 'count'));
    }
  });

  it('Hebrew strings are Hebrew (not an untranslated copy)', () => {
    const untranslated = Object.entries(enFlat)
      .filter(([k, v]) => /[a-z]{4}/i.test(v.replace(/\{\{\w+\}\}/g, '')) && heFlat[k] === v)
      .map(([k]) => k);
    expect(untranslated).toEqual([]);
  });

  it('is merged under `infra` in both languages; the shared files have no `infra` key', async () => {
    expect('infra' in en).toBe(false);
    expect('infra' in he).toBe(false);
    await i18n.changeLanguage('en');
    expect(i18n.t('infra.dash.menu')).toBe('Dashboards');
    expect(i18n.t('nav.dashboard')).toBe((en as unknown as Tree & { nav: Tree }).nav.dashboard);
    await i18n.changeLanguage('he');
    expect(i18n.t('infra.dash.menu')).toBe('לוחות מחוונים');
    expect(i18n.t('infra.dash.overview')).toBe('סקירה');
  });

  it('defines every static `ti()` key and every `infra.*` literal used in the source', () => {
    const root = resolve(__dirname, '..');
    const missing: string[] = [];
    for (const file of sourceFiles(root)) {
      const text = readFileSync(file, 'utf8');
      for (const m of text.matchAll(/\bti\(\s*'([a-zA-Z0-9_.]+)'/g))
        if (!hasKey(enFlat, m[1])) missing.push(`${file}: ${m[1]}`);
      for (const m of text.matchAll(/'infra\.([a-zA-Z0-9_.]+)'/g))
        if (!hasKey(enFlat, m[1])) missing.push(`${file}: infra.${m[1]}`);
    }
    expect(missing).toEqual([]);
  });
});
