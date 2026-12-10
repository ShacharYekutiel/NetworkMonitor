// [1.10] AWS inventory: every enum-driven key exists in he and en.
import { describe, expect, it } from 'vitest';
import en from './locales/en.json';
import he from './locales/he.json';
import { ACCOUNT_ERROR_CODES, INVENTORY_LIMITS } from '../lib/awsInventory';

type Tree = { [k: string]: string | Tree };
function lookup(obj: Tree, key: string): string | undefined {
  let cur: string | Tree | undefined = obj;
  for (const part of key.split('.')) {
    if (!cur || typeof cur === 'string') return undefined;
    cur = cur[part];
  }
  return typeof cur === 'string' ? cur : undefined;
}

describe('[1.10] awsInventory i18n', () => {
  it('covers health, account errors and limits in he and en', () => {
    const keys = [
      ...['ok', 'errors', 'never', 'running', 'queued', 'disabled'].map(
        (h) => `awsInventory.health.${h}`,
      ),
      ...[...ACCOUNT_ERROR_CODES, 'other'].map((c) => `awsInventory.accountError.${c}`),
      ...INVENTORY_LIMITS.flatMap((d) => [
        `awsInventory.limit.${d.key}.label`,
        `awsInventory.limit.${d.key}.reason`,
      ]),
      ...[
        'accountId',
        'name',
        'regionsRequired',
        'region',
        'duplicate',
        'tagKey',
        'tagKeysMax',
      ].map((e) => `awsInventory.err.${e}`),
    ];
    const missing = keys.flatMap((k) => [
      ...(lookup(en as Tree, k) ? [] : [`en ${k}`]),
      ...(lookup(he as Tree, k) ? [] : [`he ${k}`]),
    ]);
    expect(missing).toEqual([]);
  });

  it('the explanation of account_mismatch is exact', () => {
    expect(en.awsInventory.accountError.account_mismatch).toContain(
      'The credentials belong to another AWS account',
    );
    expect(en.awsInventory.allRegions).toBe('All enabled regions');
  });
});
