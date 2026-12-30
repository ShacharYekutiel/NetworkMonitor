// [infra-F0] Until F0-06: a dashboard copied from a template opens; its view / template_sensor widgets
// say "Needs the infrastructure views — not available in this build yet"; Edit / Duplicate disabled.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../i18n';
import { DashWrap, dashRoutes, mockFetchHeaders } from '../../test/dash';
import {
  mkDashboard,
  mkData,
  mkDefinition,
  mkWidget,
  ok,
  valuePayload,
} from '../../test/dashFixtures';
import { DashboardViewPage, infraLocked } from './DashboardView';

const DEF = mkDefinition([mkWidget('v', 'value', 0, 0, 3, 2), mkWidget('t', 'table', 0, 2, 12, 4)]);
const deps = { sensor_ids: [], device_ids: [], binding_ids: [] };

function setup(locked: boolean) {
  mockFetchHeaders(
    dashRoutes({ dashboards: true }, (m, url) => {
      const d = mkDashboard(5, DEF);
      if (m === 'GET' && url === '/api/dashboards/5') return { status: 200, body: d };
      if (m === 'POST' && url === '/api/dashboards/5/data')
        return {
          status: 200,
          body: mkData({
            v: ok(valuePayload(), { sensor_ids: [812] }),
            t: locked
              ? {
                  state: 'unavailable',
                  reason: 'needs_infra',
                  reason_detail: null,
                  data: null,
                  deps,
                  truncated: false,
                  outside_scope: 0,
                }
              : ok(
                  {
                    columns: [],
                    rows: [],
                    total: 0,
                    page_size: 25,
                    next_cursor: null,
                    prev_cursor: null,
                  },
                  deps,
                ),
          }),
        };
      if (url.startsWith('/api/dashboards')) return { status: 200, body: { items: [] } };
      return undefined;
    }),
  );
  render(
    <DashWrap path="/dashboards/5" pattern="/dashboards/:id">
      <DashboardViewPage />
    </DashWrap>,
  );
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[infra-F0] template dashboards before the infrastructure views', () => {
  it('the widget says why; Edit and Duplicate are disabled with the reason', async () => {
    setup(true);
    expect(
      await screen.findByText('Needs the infrastructure views — not available in this build yet'),
    ).toBeTruthy();
    await screen.findByTestId('dash-infra-locked');
    const edit = screen.getByTestId('dash-edit') as HTMLButtonElement;
    expect([edit.tagName, edit.disabled]).toEqual(['BUTTON', true]);
    expect((screen.getByTestId('dash-duplicate') as HTMLButtonElement).disabled).toBe(true);
    expect(edit.title).toContain('not available in this build yet');
  });

  it('an ordinary dashboard is unchanged', async () => {
    setup(false);
    await screen.findByTestId('value-text');
    expect(screen.getByTestId('dash-edit').tagName).toBe('A');
    expect(screen.queryByTestId('dash-infra-locked')).toBeNull();
    expect(infraLocked(undefined)).toBe(false);
  });
});
