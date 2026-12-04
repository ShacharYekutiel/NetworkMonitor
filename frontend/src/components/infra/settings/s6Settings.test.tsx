// [infra-S6] S6-F4: the S6 rows of Settings (architecture § IT.11.13): two protections (cmdlet
// excess block; HTTPS only = owner item 28), twelve numeric limits with range, default and reason
// (queues = item 24, certificates = item 25), the cross-key rules (queue down ≥ warning, certificate
// down days ≤ warning days), and the status choices of items 26 / 27 — all through PUT
// /api/settings; shown only while `infra_applications` is ON and the server has the key; he / en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes, stubViewport } from '../../../test/dash';
import { InfraFeatureSection } from './InfraFeatureSection';
import { FIRST_RUN_KEY, limitErrors, limitShown, S6_LIMITS } from './InfraLimits';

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

const S6_KEYS = {
  infra_mgmt_cmdlets_block_excess: true,
  infra_exchange_psrp_https_only: true,
  infra_ldap_page_size: 500,
  infra_ldap_timeout_s: 30,
  infra_probe_timeout_s: 10,
  infra_psrp_operation_timeout_s: 60,
  infra_psrp_max_objects: 5000,
  infra_exchange_privilege_check_interval_s: 86_400,
  infra_exchange_psrp_server_retry_s: 300,
  infra_exchange_queue_warning: 100,
  infra_exchange_queue_down: 500,
  infra_exchange_poison_warning: 0,
  infra_exchange_cert_warning_days: 60,
  infra_exchange_cert_down_days: 14,
  infra_first_run_concurrency: 4,
  infra_exchange_db_not_preferred_status: 'warning',
  infra_exchange_maintenance_status: 'warning',
  infra_collect_concurrency: 16,
  infra_write_batch_max: 100,
};
const ON = { feature_infra_applications_enabled: true, ...S6_KEYS };
const sql6 = (e: object) =>
  Object.fromEntries(
    Object.entries(e).filter(([k]) => /^infra_(exchange|ldap|probe|psrp)_/.test(k)),
  );
const puts = <C extends { method: string }>(calls: C[]) => calls.filter((c) => c.method === 'PUT');

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S6] S6-F4 settings rows', () => {
  it('OFF (another area ON): no S6 row even when the server has the keys', () => {
    setup();
    show({ feature_infra_servers_enabled: true, ...S6_KEYS });
    expect(document.querySelector('[data-protection="infra_exchange_psrp_https_only"]')).toBeNull();
    // (the first-run cap is not Exchange-only: shown with servers ON, see its own block)
    for (const l of S6_LIMITS) if (l.key !== FIRST_RUN_KEY) expect(limitRow(l.key)).toBeNull();
    expect(screen.queryByTestId('exchange-settings')).toBeNull();
  });

  it('ON: both protections (default on); every limit with range, default and reason; owner items named', () => {
    setup();
    show(ON);
    for (const [k, name] of [
      ['infra_mgmt_cmdlets_block_excess', 'Block Exchange cmdlet accounts that can run more'],
      ['infra_exchange_psrp_https_only', 'Exchange cmdlets over HTTPS only'],
    ]) {
      const p = document.querySelector(`[data-protection="${k}"]`) as HTMLElement;
      expect(p, k).toHaveTextContent(name);
      expect(within(p).getByRole('switch')).toHaveAttribute('aria-checked', 'true');
    }
    expect(
      document.querySelector('[data-protection="infra_exchange_psrp_https_only"]'),
    ).toHaveTextContent('Owner item 28');
    const want: [string, string, string][] = [
      ['infra_ldap_page_size', '1–1,000', 'default 500'],
      ['infra_ldap_timeout_s', '1–300', 'default 30'],
      ['infra_probe_timeout_s', '1–120', 'default 10'],
      ['infra_psrp_operation_timeout_s', '5–600', 'default 60'],
      ['infra_psrp_max_objects', '1–100,000', 'default 5,000'],
      ['infra_exchange_privilege_check_interval_s', '3,600–604,800', 'default 86,400'],
      ['infra_exchange_psrp_server_retry_s', '60–86,400', 'default 300'],
      ['infra_exchange_queue_warning', '0–1,000,000', 'default 100'],
      ['infra_exchange_queue_down', '0–1,000,000', 'default 500'],
      ['infra_exchange_poison_warning', '0–1,000,000', 'default 0'],
      ['infra_exchange_cert_warning_days', '1–3,650', 'default 60'],
      ['infra_exchange_cert_down_days', '0–3,650', 'default 14'],
      ['infra_first_run_concurrency', '1–1,024', 'default 4'],
    ];
    for (const [k, range, def] of want) {
      const r = limitRow(k)!;
      expect(r, k).not.toBeNull();
      expect(r.textContent).toContain(range);
      expect(r.textContent).toContain(def);
    }
    for (const [k, item] of [
      ['infra_exchange_queue_warning', 'Owner item 24'],
      ['infra_exchange_cert_down_days', 'Owner item 25'],
      ['infra_exchange_db_not_preferred_status', 'Owner item 26'],
      ['infra_exchange_maintenance_status', 'Owner item 27'],
    ])
      expect(limitRow(k)!.textContent, k).toContain(item);
    expect(limitRow('infra_exchange_cert_warning_days')).toHaveTextContent('days');
  });

  it('cross-key: queue down below warning, certificate down days above warning days', () => {
    const v = Object.fromEntries(
      Object.entries(S6_KEYS)
        .filter(([, x]) => typeof x === 'number')
        .map(([k, x]) => [k, String(x)]),
    );
    expect(sql6(limitErrors(v))).toEqual({});
    expect(sql6(limitErrors({ ...v, infra_exchange_queue_down: '50' }))).toEqual({
      infra_exchange_queue_down: 'orderMin',
    });
    expect(sql6(limitErrors({ ...v, infra_exchange_cert_down_days: '61' }))).toEqual({
      infra_exchange_cert_down_days: 'orderMax',
    });
    expect(sql6(limitErrors({ ...v, infra_exchange_cert_down_days: '0' }))).toEqual({});
  });

  it('a cross-key error blocks saving; a valid change is sent', async () => {
    const calls = setup();
    show(ON);
    fireEvent.change(field('infra_exchange_queue_down'), { target: { value: '10' } });
    expect(
      within(limitRow('infra_exchange_queue_down')!).getByTestId('limit-error'),
    ).toHaveTextContent('Must be at least the warning value');
    expect(screen.getByTestId('limits-save')).toBeDisabled();
    fireEvent.change(field('infra_exchange_queue_down'), { target: { value: '800' } });
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({ infra_exchange_queue_down: 800 });
  });

  it('items 26 / 27: warning / down / off with their reasons; the change is sent', async () => {
    const calls = setup();
    show(ON);
    const sel = screen.getByTestId('ex-status-infra_exchange_db_not_preferred_status');
    expect(
      within(sel)
        .getAllByRole('option')
        .map((o) => o.textContent),
    ).toEqual(['Warning', 'Down', 'Off (shown only)']);
    expect(screen.getByTestId('ex-settings-save')).toBeDisabled();
    fireEvent.change(sel, { target: { value: 'off' } });
    fireEvent.change(screen.getByTestId('ex-status-infra_exchange_maintenance_status'), {
      target: { value: 'down' },
    });
    fireEvent.click(screen.getByTestId('ex-settings-save'));
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({
      infra_exchange_db_not_preferred_status: 'off',
      infra_exchange_maintenance_status: 'down',
    });
  });

  it('Hebrew at phone width', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    setup('he');
    show(ON);
    expect(
      document.querySelector('[data-protection="infra_exchange_psrp_https_only"]'),
    ).toHaveTextContent('פקודות Exchange ב-HTTPS בלבד');
    expect(limitRow('infra_exchange_queue_warning')).toHaveTextContent('פריט בעלים 24');
    expect(limitRow('infra_exchange_maintenance_status')).toHaveTextContent('פריט בעלים 27');
  });
});

describe('[infra-S6] f6edc6b infra_first_run_concurrency', () => {
  const KEY = 'infra_first_run_concurrency';
  const withoutKey = Object.fromEntries(Object.entries(ON).filter(([k]) => k !== KEY));

  it('en: label, reason with "the others wait", range 1–1,024 and default 4', () => {
    setup();
    show(ON);
    const r = limitRow(KEY)!;
    expect(r).toHaveTextContent('First runs at a time');
    expect(r).toHaveTextContent(
      'How many newly bound servers get their first version check and collection at the same time; the others wait.',
    );
    expect(r).toHaveTextContent('1–1,024');
    expect(r).toHaveTextContent('default 4');
    expect(field(KEY)).toHaveValue(4);
  });

  it('an older server without the key: no row', () => {
    setup();
    show(withoutKey);
    expect(limitRow(KEY)).toBeNull();
  });

  it('shown with ANY area whose flows create bindings: servers, virtualization, applications', () => {
    setup();
    const { unmount } = show({ feature_infra_servers_enabled: true, ...S6_KEYS });
    expect(limitRow(KEY)).toHaveTextContent('First runs at a time');
    // the Exchange rows stay hidden with applications OFF
    expect(limitRow('infra_exchange_queue_warning')).toBeNull();
    unmount();
    const row = S6_LIMITS.find((l) => l.key === KEY)!;
    for (const area of ['virtualization', 'servers', 'applications'])
      expect(limitShown(row, { [`feature_infra_${area}_enabled`]: true, ...S6_KEYS }), area).toBe(true);
  });

  it('hidden with every area OFF (storage alone creates no bindings)', () => {
    const row = S6_LIMITS.find((l) => l.key === KEY)!;
    expect(limitShown(row, { ...S6_KEYS })).toBe(false);
    expect(limitShown(row, { feature_infra_storage_enabled: true, ...S6_KEYS })).toBe(false);
    setup();
    show({ ...S6_KEYS });
    expect(limitRow(KEY)).toBeNull();
  });

  it('out of range refused in the form; a valid value is sent alone', async () => {
    const calls = setup();
    show(ON);
    fireEvent.change(field(KEY), { target: { value: '1025' } });
    expect(within(limitRow(KEY)!).getByTestId('limit-error')).toBeInTheDocument();
    expect(screen.getByTestId('limits-save')).toBeDisabled();
    fireEvent.change(field(KEY), { target: { value: '1024' } });
    expect(within(limitRow(KEY)!).queryByTestId('limit-error')).toBeNull();
    fireEvent.change(field(KEY), { target: { value: '0' } });
    expect(within(limitRow(KEY)!).getByTestId('limit-error')).toBeInTheDocument();
    expect(screen.getByTestId('limits-save')).toBeDisabled();
    fireEvent.change(field(KEY), { target: { value: '8' } });
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({ [KEY]: 8 });
  });

  it('Hebrew: label and reason', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    setup('he');
    show(ON);
    const r = limitRow(KEY)!;
    expect(r).toHaveTextContent('הרצות ראשונות במקביל');
    expect(r).toHaveTextContent('השאר ממתינים');
  });
});
