// [1.10] AWS inventory: every enum-driven key exists in he and en.
import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import en from './locales/en.json';
import he from './locales/he.json';
import { ACCOUNT_ERROR_CODES, INVENTORY_LIMITS } from '../lib/awsInventory';
import {
  INVENTORY_HINT_CODES,
  INVENTORY_TEST_ERRORS,
  INVENTORY_TEST_STEPS,
} from '../components/aws/AwsInventoryTest';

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

  it('covers the account Test (steps, errors, hints, last test) and the policy panel', () => {
    const keys = [
      ...INVENTORY_TEST_STEPS.map((s) => `awsInventory.test.step.${s}`),
      ...[...INVENTORY_TEST_ERRORS, 'other'].map((c) => `awsInventory.testError.${c}`),
      ...INVENTORY_HINT_CODES.map((c) => `awsInventory.hint.${c}`),
      ...['button', 'title', 'intro', 'ok', 'okWarnings', 'identity', 'regions'].map(
        (k) => `awsInventory.test.${k}`,
      ),
      'awsInventory.warning.missing',
      ...['summary', 'ok', 'failed', 'missing'].map((k) => `awsInventory.lastTest.${k}`),
      ...['title', 'intro', 'identityPolicy'].map((k) => `awsInventory.policy.${k}`),
    ];
    const missing = keys.flatMap((k) => [
      ...(lookup(en as Tree, k) ? [] : [`en ${k}`]),
      ...(lookup(he as Tree, k) ? [] : [`he ${k}`]),
    ]);
    expect(missing).toEqual([]);
    // the hints use the placeholders of the server's `values`
    const ph: Record<string, string[]> = {
      account_mismatch: ['got', 'account'],
      regions_not_enabled: ['regions'],
      missing_action: ['action', 'role_arn'],
      ec2_refused: ['action', 'aws_code', 'role_arn'],
    };
    for (const [code, names] of Object.entries(ph))
      for (const lang of [en, he] as Tree[])
        for (const n of names)
          expect(lookup(lang, `awsInventory.hint.${code}`)).toContain(`{{${n}}}`);
    expect(en.awsInventory.testError.account_mismatch).toContain(
      'The credentials belong to another AWS account',
    );
  });

  it('the explanation of account_mismatch is exact', () => {
    expect(en.awsInventory.accountError.account_mismatch).toContain(
      'The credentials belong to another AWS account',
    );
    expect(en.awsInventory.allRegions).toBe('All enabled regions');
  });
});

// ops lead's request: a step / hint / error code the backend sends must never show as a raw code
describe('[1.10] awsInventory i18n parity', () => {
  function flat(t: Tree, prefix = ''): string[] {
    return Object.entries(t).flatMap(([k, v]) =>
      typeof v === 'string' ? [`${prefix}${k}`] : flat(v, `${prefix}${k}.`),
    );
  }

  it('awsInventory.* has the same keys in en and he', () => {
    const e = flat((en as unknown as Tree).awsInventory as Tree).sort();
    const h = flat((he as unknown as Tree).awsInventory as Tree).sort();
    expect(h).toEqual(e);
  });

  it("the backend Test's hint codes, steps and error codes are all known to the UI", () => {
    const src = resolve(__dirname, '../../../backend/netmon/cloud/testacct.py');
    if (!existsSync(src)) return; // a frontend-only checkout
    const py = readFileSync(src, 'utf8');
    const hints = [
      ...py
        .slice(py.indexOf('HINTS:'), py.indexOf('\n}\n', py.indexOf('HINTS:')))
        .matchAll(/^\s{4}"([a-z0-9_]+)":/gm),
    ].map((m) => m[1]);
    expect(hints.length).toBeGreaterThan(3);
    expect([...INVENTORY_HINT_CODES].sort()).toEqual(expect.arrayContaining(hints.sort()));
    const steps = new Set(
      [...py.matchAll(/run\.(?:ok|fail)\(\s*"([a-z0-9_]+)"/g)].map((m) => m[1]).concat(['ec2']),
    );
    steps.delete('config'); // the connection Test's own step (aws.test.step.config)
    for (const s of steps) expect(INVENTORY_TEST_STEPS as readonly string[], s).toContain(s);
    const codes = new Set(
      [...py.matchAll(/run\.fail\(\s*[^,]+,\s*[^,]+,\s*"([a-z0-9_]+)"/g)].map((m) => m[1]),
    );
    codes.delete('validation_error'); // shown through the shared errors.*
    for (const c of codes) expect(INVENTORY_TEST_ERRORS as readonly string[], c).toContain(c);
  });
});
