// [infra-S7] S7-F4: the S7 rows of Settings (architecture § IT.12.12, data-model § [infra-S7]
// Settings keys): ten numeric limits with range, default and reason (items 30 / 32 / 34), the
// cross-key rules (each down not below its warning; certificate down days not above the warning
// days; the content-database red only when > 0), the pools list / status choice (item 36) and the
// member switch (item 35) — all through PUT /api/settings; shown only while `infra_applications` is
// ON and the server has the key; the event list's `SharePoint` prefix tag; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { NmEvent, Settings } from '../../../api/types';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes, stubViewport } from '../../../test/dash';
import { sharePointEventServer, VendorNodeTag } from '../cluster/VendorNodeTag';
import { InfraFeatureSection } from './InfraFeatureSection';
import { limitErrors, S7_LIMITS } from './InfraLimits';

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
const limitRow = (key: string) => document.querySelector(`[data-limit="${key}"]`) as HTMLElement | null;
const field = (key: string) => within(limitRow(key)!).getByRole('spinbutton') as HTMLInputElement;

const S7_KEYS = {
  infra_sharepoint_web_app_warning_ms: 2000,
  infra_sharepoint_web_app_down_ms: 10_000,
  infra_sharepoint_health_score_warning: 6,
  infra_sharepoint_health_score_down: 9,
  infra_sharepoint_cert_warning_days: 60,
  infra_sharepoint_cert_down_days: 14,
  infra_each_member_requests_max: 400,
  infra_sharepoint_app_pool_sensor_max: 100,
  infra_sharepoint_content_db_warning_gb: 200,
  infra_sharepoint_content_db_down_gb: 0,
  infra_sharepoint_app_pools_ignore: ['SharePoint Web Services Root'],
  infra_sharepoint_app_pool_stopped_status: 'down',
  infra_sharepoint_member_auto: false,
  infra_collect_concurrency: 16,
  infra_write_batch_max: 100,
};
const ON = { feature_infra_applications_enabled: true, ...S7_KEYS };
const sp = (e: object) =>
  Object.fromEntries(Object.entries(e).filter(([k]) => /^infra_(sharepoint|each_member)_/.test(k)));
const puts = <C extends { method: string }>(calls: C[]) => calls.filter((c) => c.method === 'PUT');
const numeric = () =>
  Object.fromEntries(
    Object.entries(S7_KEYS)
      .filter(([, x]) => typeof x === 'number')
      .map(([k, x]) => [k, String(x)]),
  );

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S7] S7-F4 settings rows', () => {
  it('OFF (another area ON): no S7 row even when the server has the keys', () => {
    setup();
    show({ feature_infra_servers_enabled: true, ...S7_KEYS });
    for (const l of S7_LIMITS) expect(limitRow(l.key)).toBeNull();
    expect(screen.queryByTestId('sp-settings')).toBeNull();
  });

  it('an older server without the keys: no S7 row', () => {
    setup();
    show({ feature_infra_applications_enabled: true });
    for (const l of S7_LIMITS) expect(limitRow(l.key)).toBeNull();
    expect(screen.queryByTestId('sp-settings')).toBeNull();
  });

  it('ON: every limit with range, default and reason; owner items named; units', () => {
    setup();
    show(ON);
    const want: [string, string, string][] = [
      ['infra_sharepoint_web_app_warning_ms', '1–600,000', 'default 2,000'],
      ['infra_sharepoint_web_app_down_ms', '1–600,000', 'default 10,000'],
      ['infra_sharepoint_health_score_warning', '0–10', 'default 6'],
      ['infra_sharepoint_health_score_down', '0–10', 'default 9'],
      ['infra_sharepoint_cert_warning_days', '1–3,650', 'default 60'],
      ['infra_sharepoint_cert_down_days', '0–3,650', 'default 14'],
      ['infra_each_member_requests_max', '1–10,000', 'default 400'],
      ['infra_sharepoint_app_pool_sensor_max', '1–100,000', 'default 100'],
      ['infra_sharepoint_content_db_warning_gb', '1–1,000,000', 'default 200'],
      ['infra_sharepoint_content_db_down_gb', '0–1,000,000', 'default 0'],
    ];
    for (const [k, range, def] of want) {
      const r = limitRow(k)!;
      expect(r, k).not.toBeNull();
      expect(r.textContent).toContain(range);
      expect(r.textContent).toContain(def);
    }
    for (const [k, item] of [
      ['infra_sharepoint_web_app_warning_ms', 'Owner item 30'],
      ['infra_sharepoint_cert_down_days', 'Owner item 32'],
      ['infra_sharepoint_content_db_warning_gb', 'Owner item 34'],
      ['infra_sharepoint_member_auto', 'Owner item 35'],
      ['infra_sharepoint_app_pools_ignore', 'Owner item 36'],
      ['infra_sharepoint_app_pool_stopped_status', 'Owner item 36'],
    ])
      expect(limitRow(k)!.textContent, k).toContain(item);
    expect(limitRow('infra_sharepoint_content_db_down_gb')).toHaveTextContent('0 = no red mark');
    expect(limitRow('infra_sharepoint_content_db_down_gb')).toHaveTextContent('gigabytes');
    expect(limitRow('infra_sharepoint_web_app_warning_ms')).toHaveTextContent('milliseconds');
    expect(limitRow('infra_each_member_requests_max')).toHaveTextContent('the farm says so');
    // B12: bounds are crossed by ">" (above 6 = 7–10 yellow, above 9 = 10 red)
    expect(limitRow('infra_sharepoint_health_score_warning')).toHaveTextContent('above 6 = 7–10 yellow');
    expect(limitRow('infra_sharepoint_health_score_down')).toHaveTextContent('above 9 = 10 red'); 
  });

  it('cross-key rules', () => {
    const v = numeric();
    expect(sp(limitErrors(v))).toEqual({});
    expect(sp(limitErrors({ ...v, infra_sharepoint_web_app_down_ms: '1500' }))).toEqual({
      infra_sharepoint_web_app_down_ms: 'orderMin',
    });
    // equal is allowed (down ≥ warning); below is not
    expect(sp(limitErrors({ ...v, infra_sharepoint_health_score_down: '6' }))).toEqual({});
    expect(sp(limitErrors({ ...v, infra_sharepoint_health_score_down: '5' }))).toEqual({
      infra_sharepoint_health_score_down: 'orderMin',
    });
    expect(sp(limitErrors({ ...v, infra_sharepoint_cert_down_days: '61' }))).toEqual({
      infra_sharepoint_cert_down_days: 'orderMax',
    });
    // content database red: 0 = none, never an order error; otherwise at least the yellow size
    expect(sp(limitErrors({ ...v, infra_sharepoint_content_db_down_gb: '0' }))).toEqual({});
    expect(sp(limitErrors({ ...v, infra_sharepoint_content_db_down_gb: '100' }))).toEqual({
      infra_sharepoint_content_db_down_gb: 'orderMin',
    });
    expect(sp(limitErrors({ ...v, infra_sharepoint_content_db_down_gb: '300' }))).toEqual({});
    expect(sp(limitErrors({ ...v, infra_sharepoint_health_score_warning: '11' }))).toEqual({
      infra_sharepoint_health_score_warning: 'range',
    });
  });

  it('a cross-key error blocks saving; a valid change is sent', async () => {
    const calls = setup();
    show(ON);
    fireEvent.change(field('infra_sharepoint_web_app_down_ms'), { target: { value: '1000' } });
    expect(within(limitRow('infra_sharepoint_web_app_down_ms')!).getByTestId('limit-error')).toHaveTextContent(
      'Must be at least the warning value',
    );
    expect(screen.getByTestId('limits-save')).toBeDisabled();
    fireEvent.change(field('infra_sharepoint_web_app_down_ms'), { target: { value: '12000' } });
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({ infra_sharepoint_web_app_down_ms: 12000 });
  });

  it('item 36: pools list (count with its cap) and the status choice are sent together', async () => {
    const calls = setup();
    show(ON);
    const ta = screen.getByTestId('sp-pools') as HTMLTextAreaElement;
    expect(ta.value).toBe('SharePoint Web Services Root');
    expect(screen.getByTestId('sp-pools-count')).toHaveTextContent('1 of at most 100 names');
    expect(screen.getByTestId('sp-settings-save')).toBeDisabled();
    fireEvent.change(ta, { target: { value: 'SharePoint Web Services Root\nSecurityTokenServiceApplicationPool\n\n' } });
    const st = screen.getByTestId('sp-pool-status');
    expect(within(st).getAllByRole('option').map((o) => o.textContent)).toEqual(['Down (red)', 'Warning (yellow)']);
    fireEvent.change(st, { target: { value: 'warning' } });
    fireEvent.click(screen.getByTestId('sp-settings-save'));
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({
      infra_sharepoint_app_pools_ignore: ['SharePoint Web Services Root', 'SecurityTokenServiceApplicationPool'],
      infra_sharepoint_app_pool_stopped_status: 'warning',
    });
  });

  it('item 36: more than 100 names blocks saving, said with the cap', () => {
    setup();
    show(ON);
    fireEvent.change(screen.getByTestId('sp-pools'), {
      target: { value: Array.from({ length: 101 }, (_, i) => `pool${i}`).join('\n') },
    });
    expect(screen.getByTestId('sp-pools-count')).toHaveTextContent("at most 100 names (the setting's own limit)");
    expect(screen.getByTestId('sp-settings-save')).toBeDisabled();
  });

  it('item 35: the member switch (off = offered) is sent at once', async () => {
    const calls = setup();
    show(ON);
    const row = screen.getByTestId('sp-member-auto');
    expect(row).toHaveAttribute('data-on', 'false');
    expect(row).toHaveTextContent('Off: new servers are offered on the farm card');
    fireEvent.click(within(row).getByRole('switch'));
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({ infra_sharepoint_member_auto: true });
  });

  it('Hebrew at phone width', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    setup('he');
    show(ON);
    expect(limitRow('infra_sharepoint_web_app_warning_ms')).toHaveTextContent('פריט בעלים 30');
    expect(limitRow('infra_sharepoint_member_auto')).toHaveTextContent('פריט בעלים 35');
    expect(screen.getByTestId('sp-settings')).toHaveTextContent('הגדרות SharePoint');
  });
});

const spEv = {
  id: 1,
  time: '2026-12-04T08:00:00Z',
  sensor_id: 70,
  device_id: 90,
  group_id: 1,
  sensor_name: 'SharePoint events',
  device_name: 'sp-app1',
  old_status: null,
  new_status: 'warning',
  in_maintenance: false,
  kind: 'infra_vendor_event',
  message: 'SharePoint warning SharePoint Foundation on SP-APP1: timer job failed.',
  vendor: { channel: 'Application', source: 'SharePoint Foundation', name: null, subject: 'SP-APP1', level: 'warning' },
} as unknown as NmEvent;

describe('[infra-S7] S7-F4 SharePoint events in the event list', () => {
  it('only SharePoint vendor rows with a subject', () => {
    expect(sharePointEventServer(spEv)).toBe('SP-APP1');
    expect(sharePointEventServer({ ...spEv, message: 'Exchange warning x' } as NmEvent)).toBeNull();
    expect(sharePointEventServer({ ...spEv, kind: 'status_change' } as NmEvent)).toBeNull();
    expect(sharePointEventServer({ ...spEv, vendor: { subject: null } } as unknown as NmEvent)).toBeNull();
  });

  it('the tag: "SharePoint server <name>", the name LTR; he', async () => {
    mockFetch(() => undefined);
    const { rerender } = render(
      <DashWrap>
        <VendorNodeTag ev={spEv} />
      </DashWrap>,
    );
    const t = screen.getByTestId('event-sharepoint-server');
    expect(t).toHaveTextContent('SharePoint server SP-APP1');
    expect(t.querySelector('bdi')).toHaveAttribute('dir', 'ltr');
    await i18n.changeLanguage('he');
    rerender(
      <DashWrap>
        <VendorNodeTag ev={spEv} />
      </DashWrap>,
    );
    expect(screen.getByTestId('event-sharepoint-server')).toHaveTextContent('שרת SharePoint SP-APP1');
  });
});
