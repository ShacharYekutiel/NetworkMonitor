// Owner defect (release-infra bef8545): Settings › Features › "Infrastructure and dashboards" — with one
// infra area ON, turning a second one ON (e.g. virtualization after servers) blanked the whole page until a
// reload: "TypeError: Cannot read properties of undefined (reading 'trim')" in InfraLimits, whose field
// values were seeded once from the first settings answer, so the rows a newly enabled area adds had no
// value. The settings come from the query cache as on SettingsPage; the server answers are the real
// fresh-install GET /api/settings (infra keys) and PUT merges into it, as the backend does.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useQuery } from '@tanstack/react-query';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import { endpoints, qk } from '../../../api/endpoints';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { InfraFeatureSection } from './InfraFeatureSection';
import fresh from './__fixtures__/freshInstallSettings.json';

const AREAS = [
  'infra_servers',
  'infra_virtualization',
  'infra_storage',
  'infra_hardware',
  'infra_applications',
] as const;

/** A row each area adds to "Limits and tuning" (none for hardware). */
const AREA_ROW: Partial<Record<(typeof AREAS)[number], string>> = {
  infra_servers: 'infra_collect_threads_winrm',
  infra_virtualization: 'infra_vsphere_update_interval_s',
  infra_storage: 'infra_rest_page_size',
  infra_applications: 'infra_sql_statement_timeout_s',
};

function server(lang: 'en' | 'he') {
  const state: Record<string, unknown> = structuredClone(fresh);
  const calls = mockFetch(
    dashRoutes({ lang }, (m, url, body) => {
      if (url !== '/api/settings') return undefined;
      if (m === 'PUT') Object.assign(state, body as object);
      return { status: 200, body: structuredClone(state) };
    }),
  );
  return { state, calls };
}

function Page() {
  const q = useQuery({ queryKey: qk.settings, queryFn: endpoints.settings });
  return q.data ? <InfraFeatureSection settings={q.data as Settings} /> : null;
}

async function turnOn(name: string) {
  const sw = document.querySelector(
    `[data-feature="${name}"] [role="switch"]`,
  ) as HTMLButtonElement;
  expect(sw, name).toBeTruthy();
  fireEvent.click(sw);
  await waitFor(() =>
    expect(
      document
        .querySelector(`[data-feature="${name}"] [role="switch"]`)
        ?.getAttribute('aria-checked'),
    ).toBe('true'),
  );
}

let errors: unknown[] = [];
beforeEach(async () => {
  errors = [];
  const orig = console.error;
  vi.spyOn(console, 'error').mockImplementation((...a: unknown[]) => {
    errors.push(a[0]);
    orig(...a);
  });
});
afterEach(async () => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const PAIRS: [string, string][] = [
  ...AREAS.flatMap((a) => AREAS.filter((b) => b !== a).map((b) => [a, b] as [string, string])),
  ['dashboards', 'infra_virtualization'],
  ['user_teams', 'infra_servers'],
];

describe.each(['en', 'he'] as const)('two infra switches in a row, no reload (%s)', (lang) => {
  it.each(PAIRS)('%s then %s: the section stays rendered and the new rows appear', async (a, b) => {
    const { state } = server(lang);
    await i18n.changeLanguage(lang);
    render(
      <DashWrap>
        <Page />
      </DashWrap>,
    );
    await screen.findByTestId('infra-features');
    await turnOn(a);
    await turnOn(b);
    expect(state[`feature_${a}_enabled`]).toBe(true);
    expect(state[`feature_${b}_enabled`]).toBe(true);
    expect(screen.getByTestId('infra-features')).toBeTruthy();
    expect(screen.getByTestId('infra-limits')).toBeTruthy();
    // the section boundary must not be what keeps the page up: no contained error either
    expect(screen.queryByTestId('section-error')).toBeNull();
    for (const n of [a, b]) {
      const row = AREA_ROW[n as (typeof AREAS)[number]];
      if (row) expect(document.querySelector(`[data-limit="${row}"]`), row).toBeTruthy();
    }
    expect(errors.filter((e) => String(e).match(/trim|uncaught|above error/i))).toEqual([]);
  });
});

describe('Limits and tuning keeps an unsaved edit when another area adds rows', () => {
  it('servers ON, edit a value, virtualization ON → the edit stays, the S1 rows show their values, save sends only the edit', async () => {
    const { calls } = server('en');
    render(
      <DashWrap>
        <Page />
      </DashWrap>,
    );
    await screen.findByTestId('infra-features');
    await turnOn('infra_servers');
    const input = (k: string) =>
      document.querySelector(`[data-limit="${k}"] input`) as HTMLInputElement;
    fireEvent.change(input('infra_sessions_per_target'), { target: { value: '2' } });
    await turnOn('infra_virtualization');
    await waitFor(() => expect(input('infra_vsphere_update_interval_s')).toBeTruthy());
    expect(input('infra_sessions_per_target').value).toBe('2');
    expect(input('infra_vsphere_update_interval_s').value).toBe(
      String(fresh.infra_vsphere_update_interval_s),
    );
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() =>
      expect(calls.filter((c) => c.method === 'PUT').map((c) => c.body)).toContainEqual({
        infra_sessions_per_target: 2,
      }),
    );
  });
});
