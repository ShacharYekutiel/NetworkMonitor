// [1.10.0 search, on-prem] The device scope's search texts: every field of the device grammar has a
// name and a description in he and en (its own `flows.search.fields.*` or the shared
// `awsFlow.search.fields.*`), the `flows.search` tree is the same in both languages, and the help
// texts the page names exist.
import { describe, expect, it } from 'vitest';
import en from './locales/en.json';
import he from './locales/he.json';
import helpEn from './locales/help.en.json';
import helpHe from './locales/help.he.json';
import { DEVICE_FILTER_FIELDS, FILTER_ERROR_CODES } from '../api/types';

type Tree = { [k: string]: string | Tree };
function lookup(obj: unknown, key: string): string | undefined {
  let cur: unknown = obj;
  for (const part of key.split('.')) {
    if (!cur || typeof cur !== 'object') return undefined;
    cur = (cur as Tree)[part];
  }
  return typeof cur === 'string' ? cur : undefined;
}
function keys(t: Tree, prefix = ''): string[] {
  return Object.entries(t).flatMap(([k, v]) =>
    typeof v === 'string' ? [`${prefix}${k}`] : keys(v, `${prefix}${k}.`),
  );
}

describe('[1.10.0 search, on-prem] flows.search i18n', () => {
  it('every device field has a name and a description in both languages', () => {
    for (const cat of [en, he])
      for (const f of DEVICE_FILTER_FIELDS)
        for (const part of ['name', 'desc']) {
          const v =
            lookup(cat, `flows.search.fields.${f}.${part}`) ??
            lookup(cat, `awsFlow.search.fields.${f}.${part}`);
          expect(v, `${f}.${part}`).toBeTruthy();
        }
  });

  it('the same keys in he and en; every error code has a text', () => {
    const a = keys((en as unknown as { flows: { search: Tree } }).flows.search).sort();
    const b = keys((he as unknown as { flows: { search: Tree } }).flows.search).sort();
    expect(b).toEqual(a);
    for (const c of FILTER_ERROR_CODES) {
      expect(lookup(en, `awsFlow.filter.err.${c}`), c).toBeTruthy();
      expect(lookup(he, `awsFlow.filter.err.${c}`), c).toBeTruthy();
    }
    for (const k of ['conversations', 'servicePort']) {
      expect(lookup(helpEn, `flowsSearch.${k}`)).toBeTruthy();
      expect(lookup(helpHe, `flowsSearch.${k}`)).toBeTruthy();
    }
  });
});
