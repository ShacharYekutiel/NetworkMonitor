// [infra-S2] S2-F4: the S2 rows of Settings (data-model § [infra-S2] Settings keys: one protection,
// five limits; the S1 keys S2 uses shown with `infra_storage` too), the support phase `full` ("full
// support" / "תמיכה מלאה") on the binding text and the Templates page table, and the event list's
// `infra_vendor_event` filter option (hidden while the feature is OFF); he / en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import { authRoutes, mockFetch, Wrap, type Route } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { EventsPage } from '../../../pages/EventsPage';
import { SupportText } from '../bindings/SupportText';
import { SupportPhasesTable } from '../templates/SupportPhasesTable';
import { InfraFeatureSection } from './InfraFeatureSection';
import { limitErrors, S2_LIMITS } from './InfraLimits';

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

/** What a server with S2 answers: every S2 key at its default, plus the S1 keys S2 uses. */
const S2_KEYS = {
  infra_storage_block_excess_privileges: true,
  infra_storage_privilege_check_interval_s: 86_400,
  infra_rest_page_size: 1000,
  infra_rest_server_timeout_s: 15,
  infra_rest_cursor_lookback_s: 900,
  infra_vendor_events_max_per_poll: 100,
  infra_inventory_removed_retention_days: 30,
  infra_support_end_notice_days: 90,
  infra_forecast_window_days: 14,
  infra_forecast_min_days: 3,
  infra_forecast_min_r2_pct: 50,
  infra_forecast_max_days: 3650,
  // an S1 vSphere-only key: not shown with storage alone
  infra_vsphere_update_interval_s: 15,
  infra_vsphere_block_excess_privileges: true,
};

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S2] S2-F4 settings rows', () => {
  it('storage OFF (another area ON): no S2 row, even when the server has the keys', () => {
    setup();
    // [infra-S3] not `infra_servers`: the Windows line reuses the forecast and vendor-events keys
    show({ feature_infra_hardware_enabled: true, ...S2_KEYS });
    expect(
      document.querySelector('[data-protection="infra_storage_block_excess_privileges"]'),
    ).toBeNull();
    for (const l of S2_LIMITS) expect(limitRow(l.key)).toBeNull();
    expect(limitRow('infra_forecast_window_days')).toBeNull();
  });

  it('storage ON, older server without the keys: no S2 row', () => {
    setup();
    show({ feature_infra_storage_enabled: true });
    expect(
      document.querySelector('[data-protection="infra_storage_block_excess_privileges"]'),
    ).toBeNull();
    for (const l of S2_LIMITS) expect(limitRow(l.key)).toBeNull();
  });

  it('storage ON: the protection (default on) and every S2 limit with range and default; shared S1 rows; no vSphere-only row', () => {
    setup();
    show({ feature_infra_storage_enabled: true, ...S2_KEYS });
    const prot = document.querySelector(
      '[data-protection="infra_storage_block_excess_privileges"]',
    ) as HTMLElement;
    expect(prot).toHaveTextContent('Block storage accounts that can change the system');
    expect(within(prot).getByRole('switch')).toHaveAttribute('aria-checked', 'true');
    expect(
      document.querySelector('[data-protection="infra_vsphere_block_excess_privileges"]'),
    ).toBeNull();
    const want: [string, string, string][] = [
      ['infra_storage_privilege_check_interval_s', '3,600–604,800', 'default 86,400'],
      ['infra_rest_page_size', '50–10,000', 'default 1,000'],
      ['infra_rest_server_timeout_s', '1–120', 'default 15'],
      ['infra_rest_cursor_lookback_s', '60–86,400', 'default 900'],
      ['infra_vendor_events_max_per_poll', '0–10,000', 'default 100'],
    ];
    for (const [k, range, def] of want) {
      const r = limitRow(k)!;
      expect(r, k).not.toBeNull();
      expect(r.textContent).toContain(range);
      expect(r.textContent).toContain(def);
    }
    expect(limitRow('infra_vendor_events_max_per_poll')!.textContent).toContain(
      'never dropped silently',
    );
    for (const k of [
      'infra_inventory_removed_retention_days',
      'infra_support_end_notice_days',
      'infra_forecast_window_days',
      'infra_forecast_min_days',
      'infra_forecast_min_r2_pct',
      'infra_forecast_max_days',
    ])
      expect(limitRow(k), k).not.toBeNull();
    expect(limitRow('infra_inventory_removed_retention_days')!.textContent).toContain(
      'deleted at the source',
    );
    expect(limitRow('infra_vsphere_update_interval_s')).toBeNull();
  });

  it('ranges: 0 vendor events is allowed (count only); out of range blocks saving', () => {
    const base = Object.fromEntries(Object.entries(S2_KEYS).map(([k, v]) => [k, String(v)]));
    expect(
      limitErrors({ ...base, infra_vendor_events_max_per_poll: '0' })
        .infra_vendor_events_max_per_poll,
    ).toBeUndefined();
    expect(limitErrors({ ...base, infra_rest_page_size: '49' }).infra_rest_page_size).toBe('range');
    expect(
      limitErrors({ ...base, infra_rest_server_timeout_s: '121' }).infra_rest_server_timeout_s,
    ).toBe('range');
    expect(
      limitErrors({ ...base, infra_rest_cursor_lookback_s: '1.5' }).infra_rest_cursor_lookback_s,
    ).toBe('number');
  });

  it('a changed limit and the protection are written through PUT /api/settings', async () => {
    const calls = setup();
    // the two keys without a fixed default need a value (or the automatic signal) to save
    show({
      feature_infra_storage_enabled: true,
      ...S2_KEYS,
      infra_collect_concurrency: 16,
      infra_write_batch_max: 100,
    });
    fireEvent.click(
      within(
        document.querySelector(
          '[data-protection="infra_storage_block_excess_privileges"]',
        ) as HTMLElement,
      ).getByRole('switch'),
    );
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      infra_storage_block_excess_privileges: false,
    });
    fireEvent.change(field('infra_rest_page_size'), { target: { value: '500' } });
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(2));
    expect(calls.filter((c) => c.method === 'PUT')[1].body).toEqual({ infra_rest_page_size: 500 });
  });

  it('a link to one limit (#infra-limit-<key>) opens the collapsed section', () => {
    setup();
    render(
      <DashWrap path="/settings?tab=features#infra-limit-infra_set_max_instances">
        <InfraFeatureSection
          settings={{ feature_infra_storage_enabled: true, ...S2_KEYS } as unknown as Settings}
        />
      </DashWrap>,
    );
    expect((screen.getByTestId('infra-limits') as HTMLDetailsElement).open).toBe(true);
    expect(document.getElementById('infra-limit-infra_set_max_instances')).not.toBeNull();
  });

  it('Hebrew: the protection and a limit in Hebrew', async () => {
    await i18n.changeLanguage('he');
    setup('he');
    show({ feature_infra_storage_enabled: true, ...S2_KEYS });
    expect(
      document.querySelector('[data-protection="infra_storage_block_excess_privileges"]'),
    ).toHaveTextContent('חסימת חשבונות אחסון שיכולים לשנות את המערכת');
    expect(limitRow('infra_rest_page_size')).toHaveTextContent('רשומות לעמוד REST');
  });
});

describe('[infra-S2] S2-F4 support phase "full"', () => {
  const support = {
    range: '>=9.16.1,<9.17',
    phase: 'full',
    phase_ends: '2028-02-26',
    support_ends: '2030-01-31',
    ended: false,
    days_left: 1520,
    notice: false,
  };
  it('the binding text names it', async () => {
    render(<SupportText support={support} />);
    expect(screen.getByTestId('support-text')).toHaveTextContent(
      'vendor-supported — full support until',
    );
    await i18n.changeLanguage('he');
    render(<SupportText support={support} />);
    expect(screen.getAllByTestId('support-text')[1]).toHaveTextContent('תמיכה מלאה');
  });

  it('the Templates page table names it and counts it', () => {
    render(
      <SupportPhasesTable
        ranges={[
          {
            range: '>=9.16.1,<9.17',
            phases: [
              { phase: 'full', ends: '2028-02-26', counted: true },
              { phase: 'limited', ends: '2030-01-31', counted: true },
              { phase: 'self_service', ends: '2033-01-31', counted: false },
            ],
            support_ends: '2030-01-31',
          },
        ]}
        note={null}
      />,
    );
    const phases = screen.getAllByTestId('tpl-support-phase');
    expect(phases[0]).toHaveTextContent('full support until');
    expect(phases[0]).toHaveAttribute('data-counted', 'true');
    expect(phases[2]).toHaveTextContent('not counted');
  });
});

describe('[infra-S2] S2-F4 event list filter option', () => {
  const ev: Route = (_m, url) => {
    if (url.startsWith('/api/events'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 50 } };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
    return undefined;
  };
  const routes =
    (on: boolean): Route =>
    (m, url, body) => {
      const a = authRoutes(m, url);
      if (a) return a;
      if (url.startsWith('/api/settings/public'))
        return { status: 200, body: { default_language: 'en', features: { infra_storage: on } } };
      return ev(m, url, body);
    };

  it('OFF: no "Vendor event" option; the network kinds unchanged', async () => {
    const calls = mockFetch(routes(false));
    render(
      <Wrap auth>
        <EventsPage />
      </Wrap>,
    );
    const chips = await screen.findByTestId('event-kind-chips');
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    await new Promise((r) => setTimeout(r, 20));
    expect(within(chips).queryByRole('button', { name: 'Vendor event' })).toBeNull();
    expect(within(chips).getByRole('button', { name: 'Status change' })).toBeInTheDocument();
  });

  it('ON: the option filters by kind infra_vendor_event', async () => {
    const calls = mockFetch(routes(true));
    render(
      <Wrap auth>
        <EventsPage />
      </Wrap>,
    );
    const chips = await screen.findByTestId('event-kind-chips');
    fireEvent.click(await within(chips).findByRole('button', { name: 'Vendor event' }));
    await waitFor(() =>
      expect(calls.some((c) => c.url.includes('kind=infra_vendor_event'))).toBe(true),
    );
  });
});
