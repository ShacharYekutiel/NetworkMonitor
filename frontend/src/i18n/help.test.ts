// [help] The (i) help catalog (`help.*`, locales/help.{en,he}.json): same keys in both languages, every
// placeholder resolved from the registry (never a number in the catalog), no secret-like sample, every key
// the source names exists. The he / en parity of the whole catalog is in i18n.test.ts.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import helpEn from './locales/help.en.json';
import helpHe from './locales/help.he.json';
import { helpValues } from '../lib/helpValues';
import '../lib/helpRegistry';

type Tree = { [k: string]: string | Tree };
function flatten(obj: Tree, prefix: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(obj)) {
    const key = `${prefix}.${k}`;
    if (typeof v === 'string') out[key] = v;
    else Object.assign(out, flatten(v, key));
  }
  return out;
}
const en = flatten(helpEn as Tree, 'help');
const he = flatten(helpHe as Tree, 'help');
/** The texts (not the button's own strings under help.ui). */
const texts = (flat: Record<string, string>) =>
  Object.entries(flat).filter(([k]) => !k.startsWith('help.ui.'));

/** The placeholders a help text may use. */
const ALLOWED = new Set(['default', 'min', 'max', 'unit']);
const vars = (s: string) => [...s.matchAll(/\{\{\s*(\w+)\s*\}\}/g)].map((m) => m[1]);

// secret-like samples: a help text explains a secret ("stored encrypted, never shown again"), never shows one
const SECRET_LIKE: [string, RegExp][] = [
  ['an AWS access key id', /\b(AKIA|ASIA)[A-Z0-9]{12,}\b/],
  ['a long token-like string', /[A-Za-z0-9+/_-]{32,}/],
  ['a private key block', /-----BEGIN [A-Z ]*PRIVATE KEY-----/],
  [
    'a sample password / key / token value',
    /\b(password|passwd|secret|token|api[_ -]?key)\s*[:=]\s*\S+/i,
  ],
  ['a quoted sample community string', /community[^.]{0,20}["“'](public|private)\b/i],
  ['a URL with credentials', /\/\/[^/\s:@]+:[^/\s@]+@/],
  ['a Telegram-style bot token', /\b\d{6,}:[A-Za-z0-9_-]{20,}\b/],
];

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((f) => {
    const p = join(dir, f);
    if (statSync(p).isDirectory()) return sourceFiles(p);
    return /\.(ts|tsx)$/.test(f) && !/\.test\./.test(f) ? [p] : [];
  });
}

describe('help catalog', () => {
  it('has the same keys in he and en, none empty', () => {
    expect(Object.keys(he).sort()).toEqual(Object.keys(en).sort());
    for (const [k, v] of [...Object.entries(en), ...Object.entries(he)])
      expect(v.trim(), k).not.toBe('');
  });

  it('uses only {{default}} / {{min}} / {{max}} / {{unit}}, the same in both languages', () => {
    for (const [k, v] of texts(en)) {
      for (const x of vars(v)) expect(ALLOWED.has(x), `${k}: {{${x}}}`).toBe(true);
      expect(vars(he[k] ?? '').sort(), k).toEqual(vars(v).sort());
    }
  });

  it('every placeholder resolves from the registry (the form’s own constants)', () => {
    for (const [k, v] of [...texts(en), ...texts(he)]) {
      const have = helpValues(k);
      for (const x of vars(v)) {
        expect(have[x], `${k}: {{${x}}} has no value in lib/helpRegistry`).not.toBeUndefined();
        expect(String(have[x]).trim(), `${k}: {{${x}}}`).not.toBe('');
      }
    }
  });

  it('writes no number of a range or default into a text (those come from placeholders)', () => {
    // a number next to a unit word is a range / default that would drift from the form's constant
    const UNIT =
      /\b\d[\d,.]*\s*(s|sec|seconds?|ms|min|minutes?|h|hours?|days?|MB|GB|KB|%)\b|\d[\d,.]*\s*(שניות|שנייה|דקות|דקה|שעות|שעה|ימים|יום|מ"ב|אחוז)/;
    for (const [k, v] of [...texts(en), ...texts(he)])
      expect(UNIT.test(v), `${k}: ${v}`).toBe(false);
  });

  it('holds no secret-like sample', () => {
    for (const [k, v] of [...texts(en), ...texts(he)])
      for (const [what, re] of SECRET_LIKE) expect(re.test(v), `${k}: ${what}`).toBe(false);
  });

  it('every text is short: at most three sentences', () => {
    for (const [k, v] of texts(en)) {
      const n = v.split(/[.!?](\s|$)/).filter((s) => s && s.trim().length > 1).length;
      expect(n, `${k}: ${n} sentences`).toBeLessThanOrEqual(3);
    }
  });

  it('every help key the source names exists', () => {
    const root = resolve(__dirname, '..');
    const used = new Set<string>();
    for (const f of sourceFiles(root)) {
      const src = readFileSync(f, 'utf8');
      for (const m of src.matchAll(/['"`](help\.[a-zA-Z]\w*\.[a-zA-Z][\w.]*)['"`]/g))
        used.add(m[1]);
    }
    const missing = [...used].filter((k) => !k.startsWith('help.ui.') && !(k in en));
    expect(missing).toEqual([]);
  });
});
