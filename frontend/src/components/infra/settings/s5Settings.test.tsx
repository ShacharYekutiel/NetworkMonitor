// [infra-S5] S5-F4: the S5 rows of Settings (architecture § IT.10.11): the protection, ten numeric
// limits (backup ages of owner item 19, database sensor cap of item 20) with range, default and
// reason, the cross-key rule (down below warning), and the rows that are not numbers — the skip list
// (item 19, one name per line, count and cap with its reason), the failed-jobs status (item 21) and
// the AG device switch (item 22) — all through PUT /api/settings; shown only while
// `infra_applications` is ON and the server has the key; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes, stubViewport } from '../../../test/dash';
import { InfraFeatureSection } from './InfraFeatureSection';
import { limitErrors, S5_LIMITS } from './InfraLimits';
import { skipNames } from './SqlSettings';

function setup(lang: 'en' | 'he' = 'en') {
  return mockFetch(
    dashRoutes({ lang }, (m, url, body) =>
      m === 'PUT' && url === '/api/settings' ? { status: 200, body: body as object } : undefined,
    ),
  );
}
const show = (s: object) =>
  render(
    <DashWrap>
      <InfraFeatureSection settings={s as Settings} />
    </DashWrap>,
  );
const limitRow = (key: string) =>
  document.querySelector(`[data-limit="${key}"]`) as HTMLElement | null;
const field = (key: string) => within(limitRow(key)!).getByRole('spinbutton') as HTMLInputElement;

/** A server with S5: every key at its default (plus the two F0 keys without a fixed default). */
const S5_KEYS = {
  infra_sql_block_excess_privileges: true,
  infra_sql_statement_timeout_s: 30,
  infra_sql_lock_timeout_ms: 5000,
  infra_sql_privilege_check_interval_s: 86_400,
  infra_sql_privilege_db_batch: 100,
  infra_sql_browser_timeout_ms: 2000,
  infra_sql_backup_full_warning_h: 168,
  infra_sql_backup_full_down_h: 336,
  infra_sql_backup_log_warning_h: 4,
  infra_sql_backup_log_down_h: 24,
  infra_sql_backup_skip_databases: ['model', 'tempdb'],
  infra_sql_database_sensor_max: 500,
  infra_sql_job_failed_status: 'warning',
  infra_sql_ag_device_auto: false,
  infra_collect_concurrency: 16,
  infra_write_batch_max: 100,
};
const ON = { feature_infra_applications_enabled: true, ...S5_KEYS };
/** the S5 part of the errors (the F0 rows are not in this fixture) */
const sql = (e: object) =>
  Object.fromEntries(Object.entries(e).filter(([k]) => k.startsWith('infra_sql_')));
const puts = <C extends { method: string }>(calls: C[]) => calls.filter((c) => c.method === 'PUT');

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S5] S5-F4 settings rows', () => {
  it('OFF (another area ON): no S5 row even when the server has the keys', () => {
    setup();
    show({ feature_infra_servers_enabled: true, ...S5_KEYS });
    expect(
      document.querySelector('[data-protection="infra_sql_block_excess_privileges"]'),
    ).toBeNull();
    for (const l of S5_LIMITS) expect(limitRow(l.key)).toBeNull();
    expect(screen.queryByTestId('sql-settings')).toBeNull();
  });

  it('ON, older server without the keys: no S5 row', () => {
    setup();
    show({ feature_infra_applications_enabled: true });
    for (const l of S5_LIMITS) expect(limitRow(l.key)).toBeNull();
    expect(screen.queryByTestId('sql-settings')).toBeNull();
  });

  it('ON: the protection and every limit with range, default and reason; owner items named', () => {
    setup();
    show(ON);
    const prot = document.querySelector(
      '[data-protection="infra_sql_block_excess_privileges"]',
    ) as HTMLElement;
    expect(prot).toHaveTextContent('Block SQL Server logins that can change the server');
    expect(within(prot).getByRole('switch')).toHaveAttribute('aria-checked', 'true');
    const want: [string, string, string][] = [
      ['infra_sql_statement_timeout_s', '1–600', 'default 30'],
      ['infra_sql_lock_timeout_ms', '0–60,000', 'default 5,000'],
      ['infra_sql_privilege_check_interval_s', '3,600–604,800', 'default 86,400'],
      ['infra_sql_privilege_db_batch', '1–10,000', 'default 100'],
      ['infra_sql_browser_timeout_ms', '100–30,000', 'default 2,000'],
      ['infra_sql_backup_full_warning_h', '1–8,760', 'default 168'],
      ['infra_sql_backup_full_down_h', '1–8,760', 'default 336'],
      ['infra_sql_backup_log_warning_h', '1–8,760', 'default 4'],
      ['infra_sql_backup_log_down_h', '1–8,760', 'default 24'],
      ['infra_sql_database_sensor_max', '1–100,000', 'default 500'],
    ];
    for (const [k, range, def] of want) {
      const r = limitRow(k)!;
      expect(r, k).not.toBeNull();
      expect(r.textContent).toContain(range);
      expect(r.textContent).toContain(def);
      expect(r.textContent).not.toContain(`limits.why`);
    }
    for (const [k, item] of [
      ['infra_sql_backup_full_warning_h', 'Owner item 19'],
      ['infra_sql_backup_skip_databases', 'Owner item 19'],
      ['infra_sql_database_sensor_max', 'Owner item 20'],
      ['infra_sql_job_failed_status', 'Owner item 21'],
      ['infra_sql_ag_device_auto', 'Owner item 22'],
    ])
      expect(limitRow(k)!.textContent, k).toContain(item);
    expect(limitRow('infra_sql_lock_timeout_ms')).toHaveTextContent('milliseconds');
    expect(limitRow('infra_sql_backup_log_down_h')).toHaveTextContent('hours');
  });

  it('cross-key: a down age below its warning age blocks saving', () => {
    const v = Object.fromEntries(
      Object.entries(S5_KEYS)
        .filter(([, x]) => typeof x === 'number')
        .map(([k, x]) => [k, String(x)]),
    );
    expect(sql(limitErrors(v))).toEqual({});
    expect(sql(limitErrors({ ...v, infra_sql_backup_full_down_h: '100' }))).toEqual({
      infra_sql_backup_full_down_h: 'orderAge',
    });
    expect(sql(limitErrors({ ...v, infra_sql_backup_log_down_h: '4' }))).toEqual({});
    expect(sql(limitErrors({ ...v, infra_sql_lock_timeout_ms: '0' }))).toEqual({});
  });

  it('the cross-key error is shown and Save is disabled; a valid change is sent', async () => {
    const calls = setup();
    show(ON);
    fireEvent.change(field('infra_sql_backup_log_down_h'), { target: { value: '2' } });
    expect(
      within(limitRow('infra_sql_backup_log_down_h')!).getByTestId('limit-error'),
    ).toHaveTextContent('Must be at least the warning age');
    expect(screen.getByTestId('limits-save')).toBeDisabled();
    fireEvent.change(field('infra_sql_backup_log_down_h'), { target: { value: '48' } });
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({ infra_sql_backup_log_down_h: 48 });
  });

  it('skip list: one name per line, count against the cap with its reason; the list and the status are sent', async () => {
    expect(skipNames(' model\n\ntempdb\nmodel \n')).toEqual(['model', 'tempdb']);
    const calls = setup();
    show(ON);
    const ta = screen.getByTestId('sql-skip') as HTMLTextAreaElement;
    expect(ta.value).toBe('model\ntempdb');
    expect(screen.getByTestId('sql-skip-count')).toHaveTextContent('2 of at most 100 names');
    const save = screen.getByTestId('sql-settings-save');
    expect(save).toBeDisabled();
    fireEvent.change(ta, {
      target: { value: Array.from({ length: 101 }, (_, i) => `db${i}`).join('\n') },
    });
    expect(screen.getByTestId('sql-skip-count')).toHaveTextContent(
      '101 of at most 100 names — at most 100 names: the settings keep the list short',
    );
    expect(save).toBeDisabled();
    fireEvent.change(ta, { target: { value: 'model\ntempdb\nScratch' } });
    fireEvent.change(screen.getByTestId('sql-job-status'), { target: { value: 'down' } });
    fireEvent.click(save);
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({
      infra_sql_backup_skip_databases: ['model', 'tempdb', 'Scratch'],
      infra_sql_job_failed_status: 'down',
    });
  });

  it('AG device switch (item 22): off by default, a click sends true', async () => {
    const calls = setup();
    show(ON);
    const row = screen.getByTestId('sql-ag-auto');
    expect(row).toHaveTextContent('Off: offered, an administrator confirms');
    fireEvent.click(within(row).getByRole('switch'));
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({ infra_sql_ag_device_auto: true });
  });

  it('the protection is written through PUT /api/settings', async () => {
    const calls = setup();
    show(ON);
    fireEvent.click(
      within(
        document.querySelector(
          '[data-protection="infra_sql_block_excess_privileges"]',
        ) as HTMLElement,
      ).getByRole('switch'),
    );
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({ infra_sql_block_excess_privileges: false });
  });

  it('Hebrew at phone width: the rows in Hebrew, names LTR', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    setup('he');
    show(ON);
    expect(
      document.querySelector('[data-protection="infra_sql_block_excess_privileges"]'),
    ).toHaveTextContent('חסימת כניסות SQL Server');
    expect(limitRow('infra_sql_backup_full_warning_h')).toHaveTextContent('גיל גיבוי מלא לאזהרה');
    expect(limitRow('infra_sql_job_failed_status')).toHaveTextContent('פריט בעלים 21');
    expect(screen.getByTestId('sql-skip')).toHaveAttribute('dir', 'ltr');
  });
});
