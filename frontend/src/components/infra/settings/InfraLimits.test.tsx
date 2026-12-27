// [infra-F0] IT-X7: "Limits and tuning" (collapsed Advanced) and the corrected protection text.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { InfraFeatureSection } from './InfraFeatureSection';
import { LIMITS, limitErrors } from './InfraLimits';

const UNBIND = {
  infra_unbind_max_rounds: 3,
  infra_unbind_max_restarts: 3,
  infra_unbind_backoff_ms: 50,
};
const UNBIND_KEYS = Object.keys(UNBIND);
const SOON = { infra_soon_queue_max: 1000 };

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
const field = (key: string) =>
  within(document.querySelector(`[data-limit="${key}"]`) as HTMLElement).getByRole(
    'spinbutton',
  ) as HTMLInputElement;

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[infra-F0] IT-X7 limits and tuning', () => {
  it('collapsed under the infra section while an area is ON; every Limits key with its reason', () => {
    setup();
    show({ feature_infra_servers_enabled: true });
    const sec = screen.getByTestId('infra-limits') as HTMLDetailsElement;
    expect(sec.open).toBe(false);
    expect(sec.querySelector('summary')!.textContent).toBe('Advanced — limits and tuning');
    // a server before IT-X27 / IT.3.14 / 4fdaade (no first-collection, unbind or run-soon keys in its answer): those rows are not offered
    expect(sec.querySelectorAll('[data-limit]')).toHaveLength(
      LIMITS.length - 2 - UNBIND_KEYS.length - 1,
    );
    expect(sec.querySelector('[data-limit="infra_soon_queue_max"]')).toBeNull();
    const conc = sec.querySelector('[data-limit="infra_sessions_per_target"]')!;
    expect(conc.textContent).toContain('protects the monitored system');
    expect(conc.textContent).toContain('1–8');
  });

  const AUTO = {
    settings_automatic: {
      infra_collect_concurrency: { value: 16, active: true },
      infra_write_batch_max: { value: 500, active: false },
    },
    infra_collect_concurrency: 16,
    infra_write_batch_max: 100,
  };

  it('IT-X10: active → empty field and "automatic (N)"; an admin value → "automatic: N" + Use automatic', () => {
    setup();
    show({ feature_infra_servers_enabled: true, ...AUTO });
    expect(field('infra_query_max_rows').value).toBe('5000');
    expect(field('infra_collect_concurrency').value).toBe('');
    expect(field('infra_collect_concurrency').placeholder).toBe('automatic (16)');
    expect(screen.getAllByTestId('limit-automatic').map((e) => e.textContent)).toEqual([
      'automatic (16)',
    ]);
    expect(field('infra_write_batch_max').value).toBe('100');
    expect(screen.getByTestId('limit-pinned').textContent).toContain('automatic: 500');
  });

  it('"Use automatic" → PUT null; an untouched automatic field is not sent', async () => {
    const calls = setup();
    show({ feature_infra_servers_enabled: true, ...AUTO });
    fireEvent.click(screen.getByTestId('limit-use-automatic'));
    fireEvent.change(field('infra_sessions_per_target'), { target: { value: '2' } });
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      infra_write_batch_max: null,
      infra_sessions_per_target: 2,
    });
  });

  it('a third automatic key is shown as automatic with no code change; no signal → plain numbers', () => {
    setup();
    const v = show({
      feature_infra_servers_enabled: true,
      ...AUTO,
      settings_automatic: {
        ...AUTO.settings_automatic,
        infra_future_knob: { value: 7, active: true },
      },
    });
    expect(
      document.querySelector('[data-limit="infra_future_knob"]')!.getAttribute('data-automatic'),
    ).toBe('true');
    expect(field('infra_future_knob').placeholder).toBe('automatic (7)');
    v.unmount();
    show({ feature_infra_servers_enabled: true, infra_collect_concurrency: 16 });
    expect(field('infra_collect_concurrency').value).toBe('16');
    expect(screen.queryByTestId('limit-automatic')).toBeNull();
    expect(screen.queryByTestId('limit-use-automatic')).toBeNull();
  });

  it('ranges and the lag order; empty without the signal is required', async () => {
    setup();
    show({ feature_infra_servers_enabled: true, ...AUTO });
    fireEvent.change(field('infra_sessions_per_target'), { target: { value: '9' } });
    expect(screen.getAllByTestId('limit-error').map((e) => e.textContent)).toEqual([
      'Must be from 1 to 8',
    ]);
    expect((screen.getByTestId('limits-save') as HTMLButtonElement).disabled).toBe(true);
    const base = Object.fromEntries(LIMITS.map((l) => [l.key, String(l.def ?? '')]));
    expect(
      limitErrors(
        { ...base, infra_lag_warning_s: '200', infra_lag_critical_s: '120' },
        AUTO.settings_automatic,
      ),
    ).toEqual({
      infra_lag_critical_s: 'order',
    });
    expect(limitErrors(base, null)).toEqual({
      infra_collect_concurrency: 'required',
      infra_write_batch_max: 'required',
    });
  });

  it('Hebrew; the corrected text of "Unknown when collection fails" mentions alert grouping', async () => {
    setup('he');
    await i18n.changeLanguage('he');
    show({ feature_infra_servers_enabled: true });
    expect(screen.getByTestId('infra-limits').querySelector('summary')!.textContent).toBe(
      'מתקדם — מגבלות וכוונון',
    );
    // [1.11 stage D] the protection rows come from GET /api/infra/protections (InfraProtections.test.tsx)
    expect(i18n.t('infra.protect.desc.infra_unknown_on_collection_failure')).toContain(
      'קיבוץ ההתראות',
    );
    await i18n.changeLanguage('en');
  });

  const X27 = { infra_first_collection_spread_s: 60, infra_first_collection_burst: 10 };

  it('IT-X27: the two first-collection rows with their reasons, ranges and units; 0 allowed for the spread', async () => {
    const calls = setup();
    show({ feature_infra_servers_enabled: true, ...AUTO, ...X27 });
    const sec = screen.getByTestId('infra-limits');
    expect(sec.querySelectorAll('[data-limit]')).toHaveLength(
      LIMITS.length - UNBIND_KEYS.length - 1,
    );
    const spread = sec.querySelector('[data-limit="infra_first_collection_spread_s"]')!;
    expect(spread.textContent).toContain('First collections spread over');
    expect(spread.textContent).toContain('0 = all at once');
    expect(spread.textContent).toContain('0–600');
    expect(spread.textContent).toContain('default 60');
    expect(spread.textContent).toContain('s');
    const burst = sec.querySelector('[data-limit="infra_first_collection_burst"]')!;
    expect(burst.textContent).toContain('A single bind stays immediate');
    expect(burst.textContent).toContain('1–10,000');
    fireEvent.change(field('infra_first_collection_spread_s'), { target: { value: '0' } });
    fireEvent.change(field('infra_first_collection_burst'), { target: { value: '0' } });
    expect(screen.getAllByTestId('limit-error').map((e) => e.textContent)).toEqual([
      'Must be from 1 to 10,000',
    ]);
    fireEvent.change(field('infra_first_collection_burst'), { target: { value: '25' } });
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      infra_first_collection_spread_s: 0,
      infra_first_collection_burst: 25,
    });
  });

  it('IT-X27 in Hebrew', async () => {
    setup('he');
    await i18n.changeLanguage('he');
    show({ feature_infra_servers_enabled: true, ...AUTO, ...X27 });
    const spread = document.querySelector('[data-limit="infra_first_collection_spread_s"]')!;
    expect(spread.textContent).toContain('פיזור האיסופים הראשונים על פני');
    expect(
      document.querySelector('[data-limit="infra_first_collection_burst"]')!.textContent,
    ).toContain('שיוך בודד מתבצע מיד');
    await i18n.changeLanguage('en');
  });
  it('IT.3.14: the three unbind-loop rows with their reasons, ranges, defaults and units', async () => {
    const calls = setup();
    show({ feature_infra_servers_enabled: true, ...AUTO, ...X27, ...UNBIND });
    const sec = screen.getByTestId('infra-limits');
    expect(sec.querySelectorAll('[data-limit]')).toHaveLength(LIMITS.length - 1);
    const rounds = sec.querySelector('[data-limit="infra_unbind_max_rounds"]')!;
    expect(rounds.textContent).toContain('Unbind locking rounds');
    expect(rounds.textContent).toContain('keeps growing');
    expect(rounds.textContent).toContain('1–20');
    expect(rounds.textContent).toContain('default 3');
    const restarts = sec.querySelector('[data-limit="infra_unbind_max_restarts"]')!;
    expect(restarts.textContent).toContain('Unbind restarts');
    expect(restarts.textContent).toContain('“try again” (409)');
    expect(restarts.textContent).toContain('0–5');
    expect(restarts.textContent).toContain('default 3');
    const backoff = sec.querySelector('[data-limit="infra_unbind_backoff_ms"]')!;
    expect(backoff.textContent).toContain('Wait before an unbind restart');
    expect(backoff.textContent).toContain('0 = at once');
    expect(backoff.textContent).toContain('(2^restarts − 1), so at most 31 s');
    expect(backoff.textContent).toContain('0–1,000');
    expect(backoff.textContent).toContain('default 50');
    expect(backoff.textContent).toContain('milliseconds');
    fireEvent.change(field('infra_unbind_max_rounds'), { target: { value: '21' } });
    fireEvent.change(field('infra_unbind_max_restarts'), { target: { value: '6' } });
    fireEvent.change(field('infra_unbind_backoff_ms'), { target: { value: '1001' } });
    expect(screen.getAllByTestId('limit-error').map((e) => e.textContent)).toEqual([
      'Must be from 1 to 20',
      'Must be from 0 to 5',
      'Must be from 0 to 1,000',
    ]);
    expect((screen.getByTestId('limits-save') as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(field('infra_unbind_max_rounds'), { target: { value: '20' } });
    fireEvent.change(field('infra_unbind_max_restarts'), { target: { value: '0' } });
    fireEvent.change(field('infra_unbind_backoff_ms'), { target: { value: '1000' } });
    expect(screen.queryByTestId('limit-error')).toBeNull();
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      infra_unbind_max_rounds: 20,
      infra_unbind_max_restarts: 0,
      infra_unbind_backoff_ms: 1000,
    });
  });

  it('IT.3.14 in Hebrew', async () => {
    setup('he');
    await i18n.changeLanguage('he');
    show({ feature_infra_servers_enabled: true, ...AUTO, ...UNBIND });
    const row = (k: string) => document.querySelector(`[data-limit="${k}"]`)!.textContent!;
    expect(row('infra_unbind_max_rounds')).toContain('סבבי נעילה בביטול שיוך');
    expect(row('infra_unbind_max_rounds')).toContain('1–20');
    expect(row('infra_unbind_max_restarts')).toContain('„נסו שוב” (409)');
    expect(row('infra_unbind_max_restarts')).toContain('0–5');
    expect(row('infra_unbind_backoff_ms')).toContain('31 שניות לכל היותר');
    expect(row('infra_unbind_backoff_ms')).toContain('0–1,000');
    await i18n.changeLanguage('en');
  });

  it('4fdaade: the run-soon queue row (1–100,000, default 1000), shown with any area when the server has it', async () => {
    const calls = setup();
    show({ feature_infra_storage_enabled: true, ...AUTO, ...X27, ...UNBIND, ...SOON });
    const sec = screen.getByTestId('infra-limits');
    expect(sec.querySelectorAll('[data-limit]').length).toBeGreaterThan(0);
    const soon = sec.querySelector('[data-limit="infra_soon_queue_max"]')!;
    expect(soon.textContent).toContain('Immediate collections kept during start-up');
    expect(soon.textContent).toContain('normal start-up spread');
    expect(soon.textContent).toContain('1–100,000');
    expect(soon.textContent).toContain('default 1,000');
    expect(field('infra_soon_queue_max').value).toBe('1000');
    expect(field('infra_soon_queue_max').min).toBe('1');
    expect(field('infra_soon_queue_max').max).toBe('100000');
    expect(limitErrors({ infra_soon_queue_max: '0' }).infra_soon_queue_max).toBe('range');
    expect(limitErrors({ infra_soon_queue_max: '100001' }).infra_soon_queue_max).toBe('range');
    expect(limitErrors({ infra_soon_queue_max: '1' }).infra_soon_queue_max).toBeUndefined();
    expect(limitErrors({ infra_soon_queue_max: '100000' }).infra_soon_queue_max).toBeUndefined();
    fireEvent.change(field('infra_soon_queue_max'), { target: { value: '0' } });
    expect(screen.getAllByTestId('limit-error').map((e) => e.textContent)).toEqual([
      'Must be from 1 to 100,000',
    ]);
    fireEvent.change(field('infra_soon_queue_max'), { target: { value: '5000' } });
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ infra_soon_queue_max: 5000 });
  });

  it('every row with every key the server has', () => {
    setup();
    show({ feature_infra_servers_enabled: true, ...AUTO, ...X27, ...UNBIND, ...SOON });
    expect(screen.getByTestId('infra-limits').querySelectorAll('[data-limit]')).toHaveLength(
      LIMITS.length,
    );
  });

  it('the run-soon queue row in Hebrew', async () => {
    setup('he');
    await i18n.changeLanguage('he');
    show({ feature_infra_servers_enabled: true, ...SOON });
    const row = document.querySelector('[data-limit="infra_soon_queue_max"]')!.textContent!;
    expect(row).toContain('איסופים מיידיים שנשמרים בזמן ההפעלה');
    expect(row).toContain('הפיזור הרגיל של ההפעלה');
    expect(row).toContain('1–100,000');
    await i18n.changeLanguage('en');
  });

  // Owner defect (release-infra bef8545, kept from the removed area-switch sequence test): the settings
  // answer gains rows while the page is open (in 1.11: a refetch after infrastructure came into use).
  // The new rows must have their values, the page must stay rendered, an unsaved edit must stay.
  it('rows that appear in a later settings answer get their values; an unsaved edit stays', async () => {
    const calls = setup();
    const first = { feature_infra_servers_enabled: true, ...AUTO, infra_query_max_rows: 5000 };
    const v = render(
      <DashWrap>
        <InfraFeatureSection settings={first as unknown as Settings} />
      </DashWrap>,
    );
    fireEvent.change(field('infra_query_max_rows'), { target: { value: '4000' } });
    expect(document.querySelector('[data-limit="infra_vsphere_update_interval_s"]')).toBeNull();
    v.rerender(
      <DashWrap>
        <InfraFeatureSection
          settings={{ ...first, infra_vsphere_update_interval_s: 15 } as unknown as Settings}
        />
      </DashWrap>,
    );
    expect(field('infra_vsphere_update_interval_s').value).toBe('15');
    expect(field('infra_query_max_rows').value).toBe('4000');
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ infra_query_max_rows: 4000 });
  });
});
