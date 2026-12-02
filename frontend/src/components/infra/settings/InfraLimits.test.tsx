// [infra-F0] IT-X7: "Limits and tuning" (collapsed Advanced) and the corrected protection text.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { InfraFeatureSection } from './InfraFeatureSection';
import { LIMITS, limitErrors } from './InfraLimits';

function setup(lang: 'en' | 'he' = 'en') {
  return mockFetch(
    dashRoutes({ lang }, (m, url, body) => (m === 'PUT' && url === '/api/settings' ? { status: 200, body: body as object } : undefined)),
  );
}
const show = (s: object) => render(<DashWrap><InfraFeatureSection settings={s as Settings} /></DashWrap>);
const field = (key: string) => within(document.querySelector(`[data-limit="${key}"]`) as HTMLElement).getByRole('spinbutton') as HTMLInputElement;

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
    expect(sec.querySelectorAll('[data-limit]')).toHaveLength(LIMITS.length);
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
    expect(screen.getAllByTestId('limit-automatic').map((e) => e.textContent)).toEqual(['automatic (16)']);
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
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ infra_write_batch_max: null, infra_sessions_per_target: 2 });
  });

  it('a third automatic key is shown as automatic with no code change; no signal → plain numbers', () => {
    setup();
    const v = show({
      feature_infra_servers_enabled: true,
      ...AUTO,
      settings_automatic: { ...AUTO.settings_automatic, infra_future_knob: { value: 7, active: true } },
    });
    expect(document.querySelector('[data-limit="infra_future_knob"]')!.getAttribute('data-automatic')).toBe('true');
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
    expect(screen.getAllByTestId('limit-error').map((e) => e.textContent)).toEqual(['Must be from 1 to 8']);
    expect((screen.getByTestId('limits-save') as HTMLButtonElement).disabled).toBe(true);
    const base = Object.fromEntries(LIMITS.map((l) => [l.key, String(l.def ?? '')]));
    expect(limitErrors({ ...base, infra_lag_warning_s: '200', infra_lag_critical_s: '120' }, AUTO.settings_automatic)).toEqual({
      infra_lag_critical_s: 'order',
    });
    expect(limitErrors(base, null)).toEqual({ infra_collect_concurrency: 'required', infra_write_batch_max: 'required' });
  });

  it('Hebrew; the corrected text of "Unknown when collection fails" mentions alert grouping', async () => {
    setup('he');
    await i18n.changeLanguage('he');
    show({ feature_infra_servers_enabled: true });
    expect(screen.getByTestId('infra-limits').querySelector('summary')!.textContent).toBe('מתקדם — מגבלות וכוונון');
    expect(document.querySelector('[data-protection="infra_unknown_on_collection_failure"]')!.textContent).toContain('קיבוץ ההתראות');
    await i18n.changeLanguage('en');
  });
});
