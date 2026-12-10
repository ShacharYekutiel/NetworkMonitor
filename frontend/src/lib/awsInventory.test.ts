import { describe, expect, it } from 'vitest';
import type { CloudAccount } from '../api/typesAwsInventory';
import {
  accountErrorKey,
  accountHealth,
  detailField,
  fieldErrors,
  regionProblems,
  splitRegions,
  splitTagKeys,
  tagKeysError,
} from './awsInventory';

const acct = (extra: Partial<CloudAccount> = {}): CloudAccount => ({
  id: 1,
  account_id: '111111111111',
  name: 'a',
  connection_id: null,
  access: { mode: 'direct', role_arn: null, external_id_set: false },
  regions: [],
  all_regions: true,
  enabled: true,
  device_id: null,
  status: {},
  last_test: null,
  ...extra,
});

describe('[1.10] AWS inventory helpers', () => {
  it('splits regions on commas, spaces and lines, once each', () => {
    expect(splitRegions(' eu-west-1,us-east-1\neu-west-1 ; ap-south-1 ')).toEqual([
      'eu-west-1',
      'us-east-1',
      'ap-south-1',
    ]);
  });

  it('tag keys: one per line, validated', () => {
    expect(splitTagKeys('Name\n\n env \r\nName')).toEqual(['Name', 'env']);
    expect(tagKeysError(['Name', 'aws:cloudformation:stack-name', 'שם', 'a b+c=d@e/f'])).toBeNull();
    expect(tagKeysError(['bad#'])).toBe('tagKey');
    expect(tagKeysError(['x'.repeat(129)])).toBe('tagKey');
    expect(tagKeysError(Array.from({ length: 51 }, (_, i) => `k${i}`))).toBe('tagKeysMax');
  });

  it('maps 422 locations to form fields', () => {
    expect(detailField({ loc: ['body', 'regions', 0] })).toBe('regions');
    expect(detailField({ loc: ['body', 'access', 'external_id'] })).toBe('external_id');
    expect(detailField({ loc: ['body', 'account_id'] })).toBe('account_id');
    expect(
      fieldErrors([
        { loc: ['body', 'regions', 0], msg: 'a' },
        { loc: ['body', 'regions', 1], msg: 'b' },
      ]),
    ).toEqual({ regions: 'a · b' });
  });

  it('summarises status: never, ok, errors, disabled', () => {
    expect(accountHealth(acct(), undefined)).toBe('never');
    expect(
      accountHealth(acct({ status: { last_refresh: '2026-12-01T00:00:00Z' } }), undefined),
    ).toBe('ok');
    expect(accountHealth(acct({ status: { error: 'timeout' } }), undefined)).toBe('errors');
    expect(accountHealth(acct({ enabled: false }), undefined)).toBe('disabled');
    expect(
      regionProblems({
        regions: {
          'us-east-1': { ok: true, errors: {}, truncated: [] },
          'eu-west-1': { ok: true, errors: {}, truncated: ['subnet'] },
        },
      }),
    ).toEqual([{ region: 'eu-west-1', errors: [], truncated: ['subnet'] }]);
    expect(accountErrorKey('account_mismatch')).toBe('account_mismatch');
    expect(accountErrorKey('something_else')).toBe('other');
  });
});
