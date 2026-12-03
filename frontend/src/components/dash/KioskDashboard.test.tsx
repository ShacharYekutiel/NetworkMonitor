// [dash-D1] D1-F11: the kiosk renders the dashboard of the rotation step (timer and prefetch),
// widgets without controls, and the rotation editor of the screen form.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../../i18n';
import type { KioskViewD1 } from '../../api/dashboards';
import { mkDefinition, mkData, mkWidget, ok, valuePayload } from '../../test/dashFixtures';
import { mockFetch } from '../../test/v13';
import { DashWrap, dashRoutes, mockFetchHeaders } from '../../test/dash';
import { KioskRotation, PREFETCH_S } from './KioskDashboard';
import { NocTab } from '../features/NocSettings';
import { KioskPage } from '../../pages/KioskPage';

const DEF = mkDefinition([
  mkWidget('v', 'value', 0, 0, 3, 2),
  mkWidget('t', 'text', 3, 0, 6, 2, { options: { markdown: 'See [wiki](https://x.io) **now**' } }),
  mkWidget('qa', 'builtin', 0, 2, 12, 2, {
    bind: { builtin: { block: 'quick_actions', scope: null } },
  }),
  mkWidget('hh', 'builtin', 0, 4, 12, 2, {
    bind: { builtin: { block: 'home_header', scope: null } },
  }),
  mkWidget('un', 'builtin', 0, 6, 12, 2, {
    bind: { builtin: { block: 'unreachable', scope: null } },
  }),
]);
const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
function step(n: number, count = 2): KioskViewD1 & Record<string, unknown> {
  return {
    rotation: { count, step: n, dwell_s: 10, next_step: (n + 1) % count },
    dashboard: {
      id: 10 + n,
      name: `Wall ${n}`,
      revision: 1,
      definition: DEF,
      data: mkData({
        v: ok(valuePayload()),
        t: ok(null),
        qa: ok(null),
        hh: ok({
          sensor_counts: { ...zero, total: 9 },
          device_counts: { ...zero, total: 3 },
          problem_sensors: [],
        }),
        un: ok({
          unreachable_devices: [
            { id: 1, name: 'ap-1', host: null, parent_device_id: null, parent_device_name: null },
          ],
        }),
      }),
    },
  };
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const wrap = (n: React.ReactNode) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    {n}
  </QueryClientProvider>
);

describe('[dash-D1] kiosk rotation', () => {
  it('shows step 0, fetches the next step before the dwell ends, switches at its end', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (u: string, init: RequestInit) => {
        calls.push(String(u));
        expect((init.headers as Record<string, string>)['X-Netmon-Kiosk']).toBe('tok');
        const n = Number(/step=(\d+)/.exec(String(u))?.[1] ?? 0);
        return new Response(JSON.stringify(step(n)), { status: 200 });
      }),
    );
    render(wrap(<KioskRotation token="tok" view={step(0)} />));
    expect(screen.getByText('Wall 0')).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync((10 - PREFETCH_S) * 1000 - 100);
    });
    // [dash-D1] 2026-12-03: the screen reports its size once shown (for the editor's warning)
    expect(calls).toEqual(['/api/kiosk/view?step=0&viewport=1024x768']);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200);
    });
    expect(calls.slice(1)).toEqual(['/api/kiosk/view?step=1&viewport=1024x768']);
    expect(screen.getByText('Wall 0')).toBeInTheDocument(); // prefetched, not shown yet
    await act(async () => {
      await vi.advanceTimersByTimeAsync(PREFETCH_S * 1000);
    });
    expect(screen.getByText('Wall 1')).toBeInTheDocument();
  });

  it('widgets without controls: plain text, no links, quick actions render nothing, headline only', () => {
    render(wrap(<KioskRotation token="tok" view={step(0, 1)} />));
    const k = screen.getByTestId('kiosk-dashboard');
    expect(within(k).getByTestId('text-widget').textContent).toBe('See wiki now');
    expect(k.querySelectorAll('a')).toHaveLength(0);
    expect(k.querySelector('[data-widget-id="qa"]')!.textContent).toBe('');
    expect(within(k).getByTestId('kiosk-headline')).toHaveTextContent('All good');
    expect(within(k).queryByRole('combobox')).toBeNull(); // no site picker
    // no address unless the screen shows addresses
    expect(within(k).getAllByTestId('kiosk-row')[0].textContent).toContain('ap-1');
  });

  it('the kiosk page renders the rotation when the view carries a dashboard; fixed widgets otherwise', async () => {
    const token = `nmk_${'k'.repeat(43)}`;
    window.history.pushState(null, '', `/noc#${token}`);
    vi.stubGlobal(
      'WebSocket',
      class {
        send() {}
        close() {}
      },
    );
    const fixed = {
      screen: { name: 'NOC', language: 'en', widgets: ['summary'], refresh_s: 30 },
      generated_at: '',
      timezone: 'UTC',
      summary: null,
      down_devices: null,
      problems: null,
      recent_alerts: null,
      group_tiles: null,
      map: null,
    };
    mockFetch((_m, url) =>
      url.startsWith('/api/kiosk/view')
        ? { status: 200, body: { ...fixed, ...step(0, 1) } }
        : undefined,
    );
    render(wrap(<KioskPage />));
    expect(await screen.findByTestId('kiosk-dashboard')).toHaveTextContent('Wall 0');
  });
});

describe('[dash-D1] kiosk screen form: rotation', () => {
  const screenRow = {
    id: 3,
    name: 'NOC left',
    enabled: true,
    token_prefix: 'nmk_ab',
    allowed_sources: ['10.0.0.5'],
    scope_group_id: null,
    scope_group_name: null,
    widgets: ['summary'],
    language: 'en',
    show_addresses: false,
    refresh_s: 30,
    last_seen_at: null,
    last_seen_ip: null,
    created_at: '',
    updated_at: '',
    dashboards: [{ dashboard_id: 5, name: 'Core', dwell_s: null, exists: true }],
    rotation_s: 30,
    display: 'fit',
    viewport: { w: 1920, h: 1080 },
  };
  function setup(on: boolean) {
    return mockFetchHeaders((m, url, body) => {
      const r = dashRoutes({ dashboards: on })(m, url, body);
      if (url.startsWith('/api/settings/public'))
        return {
          status: 200,
          body: { default_language: 'en', features: { noc: true, dashboards: on } },
        };
      if (r) return r;
      if (url === '/api/kiosk-screens') return { status: 200, body: { items: [screenRow] } };
      if (url === '/api/dashboards')
        return {
          status: 200,
          body: {
            items: [
              { id: 5, name: 'Core', owner: { kind: 'personal', user_id: 1 } },
              { id: 6, name: 'Edge', owner: { kind: 'personal', user_id: 1 } },
            ],
          },
        };
      if (m === 'PATCH' && url === '/api/kiosk-screens/3') return { status: 200, body: screenRow };
      return undefined;
    });
  }
  const openForm = async () => {
    render(
      <DashWrap>
        <NocTab settings={{ feature_noc_enabled: true } as never} />
      </DashWrap>,
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
    return screen.findByRole('dialog');
  };

  it('ON: the rotation is edited and sent with rotation_s', async () => {
    const calls = setup(true);
    await openForm().catch(() => undefined);
    const editBtn = screen
      .queryAllByRole('button')
      .find((b) => /edit/i.test(b.getAttribute('aria-label') ?? b.textContent ?? ''));
    if (!screen.queryByRole('dialog') && editBtn) fireEvent.click(editBtn);
    const dlg = await screen.findByRole('dialog');
    const rot = await within(dlg).findByTestId('kiosk-rotation');
    await waitFor(() =>
      expect(within(rot).getAllByTestId('rotation-row')[0]).toHaveTextContent('Core'),
    );
    const add = within(rot).getByTestId('rotation-add') as HTMLSelectElement;
    await waitFor(() => expect(add.options.length).toBe(3));
    fireEvent.change(add, { target: { value: '6' } });
    fireEvent.change(within(rot).getByTestId('rotation-seconds'), { target: { value: '45' } });
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    const body = calls.find((c) => c.method === 'PATCH')!.body as Record<string, unknown>;
    expect(body.dashboards).toEqual([
      { dashboard_id: 5, dwell_s: null },
      { dashboard_id: 6, dwell_s: null },
    ]);
    expect(body.rotation_s).toBe(45);
    expect(body.display).toBe('fit'); // [dash-D1] 2026-12-03: the default
  });

  it('ON: a tall dashboard is fitted or scrolled — the choice is sent; the reported size shown', async () => {
    const calls = setup(true);
    await openForm().catch(() => undefined);
    const editBtn = screen
      .queryAllByRole('button')
      .find((b) => /edit/i.test(b.getAttribute('aria-label') ?? b.textContent ?? ''));
    if (!screen.queryByRole('dialog') && editBtn) fireEvent.click(editBtn);
    const dlg = await screen.findByRole('dialog');
    const fs = await within(dlg).findByTestId('kiosk-display');
    expect((within(fs).getByTestId('kiosk-display-fit') as HTMLInputElement).checked).toBe(true);
    expect(within(fs).getByTestId('kiosk-viewport')).toHaveTextContent('1920×1080');
    fireEvent.click(within(fs).getByLabelText(/Slow scroll/));
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    const body = calls.find((c) => c.method === 'PATCH')!.body as Record<string, unknown>;
    expect(body.display).toBe('scroll');
  });

  it('OFF: no rotation editor and the keys are never sent', async () => {
    const calls = setup(false);
    await openForm().catch(() => undefined);
    const editBtn = screen
      .queryAllByRole('button')
      .find((b) => /edit/i.test(b.getAttribute('aria-label') ?? b.textContent ?? ''));
    if (!screen.queryByRole('dialog') && editBtn) fireEvent.click(editBtn);
    const dlg = await screen.findByRole('dialog');
    expect(within(dlg).queryByTestId('kiosk-rotation')).toBeNull();
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    const body = calls.find((c) => c.method === 'PATCH')!.body as Record<string, unknown>;
    expect('dashboards' in body || 'rotation_s' in body || 'display' in body).toBe(false);
    expect(within(dlg).queryByTestId('kiosk-display')).toBeNull();
  });
});
