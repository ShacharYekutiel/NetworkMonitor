// [dash-D1] D1-F4: the value / gauge / text / builtin widgets and every widget state.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import { mkSensor, mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { gaugePayload, mkWidget, ok, state, valuePayload } from '../../../test/dashFixtures';
import type { WidgetCtx } from '../WidgetFrame';
import { DashWidgetView } from '.';
import { scopedDashboard } from './Builtin';
import { arcPath, l10n, sparkPath, valueText, widgetTitle } from '../widgetUtil';

const ctx = (over: Partial<WidgetCtx> = {}): WidgetCtx => ({
  canEdit: true,
  variables: [
    { key: 'dev', type: 'device', label: { en: 'Device', he: 'התקן' }, default: null, filter: {} },
  ],
  onEdit: vi.fn(),
  onRemove: vi.fn(),
  onRetry: vi.fn(),
  ...over,
});

beforeEach(async () => {
  await i18n.changeLanguage('en');
  mockFetch(dashRoutes({ dashboards: true }));
});
afterEach(() => vi.unstubAllGlobals());

function show(node: React.ReactNode) {
  return render(<DashWrap>{node}</DashWrap>);
}

describe('[dash-D1] widget helpers', () => {
  it('titles: written, l10n, automatic', () => {
    const w = mkWidget('w1', 'value', 0, 0, 3, 2);
    expect(widgetTitle(w, ok(valuePayload()), 'en')).toBe('Latency');
    expect(widgetTitle({ ...w, title: 'Core' }, undefined, 'en')).toBe('Core');
    expect(widgetTitle({ ...w, title: { en: 'Core', he: 'ליבה' } }, undefined, 'he')).toBe('ליבה');
    expect(l10n({ en: 'Core', he: '' }, 'he')).toBe('Core');
    expect(widgetTitle(mkWidget('t', 'text', 0, 0, 3, 2), undefined, 'en')).toBe('');
    expect(l10n(null, 'en')).toBe('');
  });

  it('value text with decimals and units', () => {
    expect(valueText(42.3456, 'ms', 1)).toBe('42.3 ms');
    expect(valueText(42.3456, '%', 0)).toBe('42%');
    expect(valueText(7, '', 2)).toBe('7');
    expect(valueText(null, 'ms', null)).toBe('—');
    expect(valueText('OK', '', null)).toBe('OK');
    expect(valueText(1500, 'bit/s', null)).toBe('1.5 kbit/s');
  });

  it('sparkline path breaks at gaps; gauge arcs', () => {
    expect(sparkPath([['a', 1]])).toBe('');
    const d = sparkPath([
      ['a', 0],
      ['b', null],
      ['c', 10],
      ['d', 5],
    ]);
    expect(d.match(/M/g)).toHaveLength(2);
    expect(arcPath(0, 1)).toBe('M10.00 50.00 A40 40 0 0 1 90.00 50.00');
  });
});

describe('[dash-D1] value / gauge / text', () => {
  it('value: the number in its status colour, the status line, the sparkline, links', async () => {
    const w = mkWidget('w1', 'value', 0, 0, 3, 2, { options: { sparkline: true, decimals: 1 } });
    show(<DashWidgetView widget={w} result={ok(valuePayload())} ctx={ctx()} />);
    const v = await screen.findByTestId('value-text');
    expect(v.textContent).toBe('42.3 ms');
    expect(v.getAttribute('dir')).toBe('ltr');
    expect(v.className).toContain('text-status-warning');
    expect(v.closest('a')?.getAttribute('href')).toBe('/sensors/812');
    expect(screen.getByText('Warning')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /core-sw1/ }).getAttribute('href')).toBe('/devices/7');
    expect(screen.getByTestId('value-sparkline')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Latency' })).toBeInTheDocument();
  });

  it('value: no sparkline when off; "No value yet"; kiosk has no links', async () => {
    const w = mkWidget('w1', 'value', 0, 0, 3, 2, { options: { sparkline: false } });
    show(
      <DashWidgetView
        widget={w}
        result={ok(valuePayload({ value: null, status: 'unknown' }))}
        ctx={ctx({ kiosk: true })}
      />,
    );
    const v = await screen.findByTestId('value-text');
    expect(v.textContent).toBe('No value yet');
    // no status colour for a missing value
    expect(v.className).toContain('text-ink-subtle');
    expect(screen.queryByTestId('value-sparkline')).toBeNull();
    expect(screen.queryAllByRole('link')).toHaveLength(0);
  });

  it('value: a status channel (no number, a status) shows the status, localised (he / en)', async () => {
    const w = mkWidget('w1', 'value', 0, 0, 3, 2, { options: { sparkline: false } });
    const payload = ok(
      valuePayload({ key: 'state', name: 'State', unit: '', value: null, status: 'up' }),
    );
    const { unmount } = show(<DashWidgetView widget={w} result={payload} ctx={ctx()} />);
    const s = await screen.findByTestId('value-status');
    expect(s.textContent).toBe('Up');
    expect(s.className).toContain('text-status-up');
    expect(s.querySelector('svg')).not.toBeNull();
    expect(screen.queryByTestId('value-text')).toBeNull();
    expect(screen.queryByText('No value yet')).toBeNull();
    unmount();
    await i18n.changeLanguage('he');
    show(
      <DashWidgetView
        widget={w}
        result={ok(valuePayload({ value: null, status: 'down' }))}
        ctx={ctx()}
      />,
    );
    expect((await screen.findByTestId('value-status')).textContent).toBe(i18n.t('status.down'));
    await i18n.changeLanguage('en');
  });

  it('gauge: bands, the value, left to right in Hebrew too', async () => {
    await i18n.changeLanguage('he');
    const w = mkWidget('g1', 'gauge', 0, 0, 3, 3);
    show(<DashWidgetView widget={w} result={ok(gaugePayload())} ctx={ctx()} />);
    const g = await screen.findByTestId('gauge');
    expect(within(g.parentElement!).getByTestId('value-text').textContent).toBe('72%');
    expect(g.parentElement!.getAttribute('dir')).toBe('ltr');
    expect(screen.getAllByTestId('gauge-band').map((b) => b.getAttribute('data-status'))).toEqual([
      'warning',
      'down',
    ]);
  });

  it('text: Markdown as text only; plain text on a kiosk', async () => {
    const w = mkWidget('t1', 'text', 0, 0, 6, 2, {
      options: { markdown: '**Hi** <b>x</b> [a](javascript:alert(1)) [b](https://x.io)' },
    });
    const { unmount } = show(<DashWidgetView widget={w} result={ok(null)} ctx={ctx()} />);
    const el = await screen.findByTestId('text-widget');
    expect(el.querySelector('strong')?.textContent).toBe('Hi');
    expect(el.querySelector('b')).toBeNull();
    const links = el.querySelectorAll('a');
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute('rel')).toBe('noopener noreferrer');
    unmount();
    show(<DashWidgetView widget={w} result={ok(null)} ctx={ctx({ kiosk: true })} />);
    const plain = await screen.findByTestId('text-widget');
    expect(plain.querySelectorAll('a, strong')).toHaveLength(0);
    expect(plain.textContent).toContain('Hi');
  });
});

describe('[dash-D1] widget states', () => {
  const w = mkWidget('w1', 'value', 0, 0, 3, 2);

  it('not_found: "Not found — edit or remove" with both buttons for editors', async () => {
    const c = ctx();
    show(<DashWidgetView widget={w} result={state('not_found')} ctx={c} />);
    const box = await screen.findByTestId('widget-not-found');
    expect(box.textContent).toContain('Not found — edit or remove');
    fireEvent.click(within(box).getByRole('button', { name: 'Edit' }));
    fireEvent.click(within(box).getByRole('button', { name: 'Remove' }));
    expect(c.onEdit).toHaveBeenCalledWith('w1');
    expect(c.onRemove).toHaveBeenCalledWith('w1');
  });

  it('not_found: viewers see "Not found" and no buttons; Hebrew wording', async () => {
    await i18n.changeLanguage('he');
    vi.unstubAllGlobals();
    mockFetch(dashRoutes({ dashboards: true, lang: 'he' }));
    show(<DashWidgetView widget={w} result={state('not_found')} ctx={ctx({ canEdit: false })} />);
    const box = await screen.findByTestId('widget-not-found');
    await waitFor(() => expect(box.textContent).toBe('לא נמצא'));
    expect(within(box).queryAllByRole('button')).toHaveLength(0);
  });

  it('misconfigured: the reason (variable_unset names the variable) and Edit', async () => {
    show(
      <DashWidgetView
        widget={w}
        result={state('misconfigured', 'variable_unset', 'dev')}
        ctx={ctx()}
      />,
    );
    const box = await screen.findByTestId('widget-misconfigured');
    expect(box.textContent).toContain('Choose Device above to show this widget.');
    expect(within(box).getByRole('button', { name: 'Edit' })).toBeInTheDocument();
  });

  it.each([
    ['channel_not_found', 'The channel of this widget no longer exists.'],
    ['gauge_needs_max', 'Set a maximum for the gauge'],
    ['something_new', 'This widget is not set up correctly.'],
  ])('misconfigured %s', async (reason, text) => {
    show(
      <DashWidgetView
        widget={w}
        result={state('misconfigured', reason)}
        ctx={ctx({ canEdit: false })}
      />,
    );
    const box = await screen.findByTestId('widget-misconfigured');
    expect(box.textContent).toContain(text);
    expect(within(box).queryByRole('button')).toBeNull();
  });

  it('pending: a skeleton (reduced motion: no pulse)', async () => {
    show(<DashWidgetView widget={w} result={state('pending', 'budget')} ctx={ctx()} />);
    const s = await screen.findByTestId('widget-pending');
    expect(s.className).toContain('motion-reduce:animate-none');
    show(
      <DashWidgetView
        widget={mkWidget('w2', 'value', 0, 0, 3, 2)}
        result={undefined}
        ctx={ctx()}
      />,
    );
    expect(screen.getAllByTestId('widget-pending')).toHaveLength(2);
  });

  it('unavailable: "Needs the feature X" with the settings link for admins', async () => {
    show(
      <DashWidgetView
        widget={w}
        result={state('unavailable', 'feature_off', 'flows')}
        ctx={ctx()}
      />,
    );
    const box = await screen.findByTestId('widget-unavailable');
    await waitFor(() =>
      expect(box.querySelector('a')?.getAttribute('href')).toBe('/settings?tab=features'),
    );
    expect(box.textContent).toContain('Needs the feature “');
    show(<DashWidgetView widget={w} result={state('unavailable', 'needs_infra')} ctx={ctx()} />);
    expect(screen.getAllByTestId('widget-unavailable')[1].textContent).toContain(
      'Needs the infrastructure views — not available in this build yet',
    );
  });

  it('error: too_large and internal (with Retry)', async () => {
    const c = ctx();
    show(<DashWidgetView widget={w} result={state('error', 'too_large')} ctx={c} />);
    expect((await screen.findByTestId('widget-too-large')).textContent).toContain(
      'Too much data — narrow the selection',
    );
    show(<DashWidgetView widget={w} result={state('error', 'internal')} ctx={c} />);
    fireEvent.click(
      within(screen.getByTestId('widget-error')).getByRole('button', { name: 'Retry' }),
    );
    expect(c.onRetry).toHaveBeenCalledWith('w1');
  });

  it('builtin widgets show the state bare (no frame)', async () => {
    show(
      <DashWidgetView
        widget={mkWidget('problems', 'builtin', 0, 0, 6, 6)}
        result={state('not_found')}
        ctx={ctx()}
      />,
    );
    const box = await screen.findByTestId('widget-not-found');
    expect(box.closest('section')).toBeNull();
  });
});

describe('[dash-D1] builtin widget', () => {
  it('client_source: today’s block from GET /api/dashboard', async () => {
    vi.unstubAllGlobals();
    mockFetch(
      dashRoutes({ dashboards: true }, (_m, url) =>
        url.startsWith('/api/dashboard')
          ? {
              status: 200,
              body: scopedDashboard({ problem_sensors: [mkSensor(7, 'Ping', { status: 'down' })] }),
            }
          : undefined,
      ),
    );
    show(
      <DashWidgetView
        widget={mkWidget('problems', 'builtin', 0, 0, 6, 6)}
        result={ok({ client_source: 'dashboard' })}
        ctx={ctx()}
      />,
    );
    expect(await screen.findByTestId('problem-row')).toHaveTextContent('Ping');
    expect(document.getElementById('nm-problems')).not.toBeNull();
  });

  it('scoped: the batch payload instead of GET /api/dashboard', async () => {
    vi.unstubAllGlobals();
    const calls = mockFetch(dashRoutes({ dashboards: true }));
    const w = mkWidget('problems', 'builtin', 0, 0, 6, 6, {
      bind: { builtin: { block: 'problems', scope: { group_id: 4 } } },
    });
    show(
      <DashWidgetView
        widget={w}
        result={ok({ problem_sensors: [mkSensor(9, 'Disk', { status: 'warning' })] })}
        ctx={ctx()}
      />,
    );
    expect(await screen.findByTestId('problem-row')).toHaveTextContent('Disk');
    expect(calls.some((c) => c.url === '/api/dashboard')).toBe(false);
  });

  it('a block that renders nothing reports it (its rows collapse)', async () => {
    const onEmpty = vi.fn();
    show(
      <DashWidgetView
        widget={mkWidget('maintenance_banner', 'builtin', 0, 0, 12, 1)}
        result={ok({})}
        ctx={ctx()}
        onEmpty={onEmpty}
      />,
    );
    await waitFor(() => expect(onEmpty).toHaveBeenCalledWith('maintenance_banner', true));
  });

  it('group_tiles and topology_map render their payload (the kiosk renderers)', async () => {
    const counts = { up: 3, warning: 1, down: 1, paused: 0, unknown: 0, unreachable: 1, total: 6 };
    show(
      <DashWidgetView
        widget={mkWidget('group_tiles', 'builtin', 0, 0, 12, 4)}
        result={ok({ group_tiles: [{ id: 2, name: 'North', status: 'down', counts }] })}
        ctx={ctx()}
      />,
    );
    const tiles = await screen.findByTestId('group-tiles');
    expect(tiles.textContent).toContain('North');
    expect(tiles.textContent).toContain('Down');
    expect(tiles.textContent).toContain('2'); // down + unreachable
    show(
      <DashWidgetView
        widget={mkWidget('topology_map', 'builtin', 0, 4, 12, 6)}
        result={ok({
          map: {
            nodes: [
              { id: 1, name: 'core', status: 'up', x: 0.2, y: 0.5, kind: 'switch' },
              { id: 2, name: 'edge', status: 'down', x: 0.8, y: 0.5, kind: 'router' },
            ],
            links: [{ a: 1, b: 2, status: 'down' }],
          },
        })}
        ctx={ctx()}
      />,
    );
    const map = await screen.findByTestId('topology-map-block');
    expect(map.querySelectorAll('line')).toHaveLength(1);
    expect(map.textContent).toContain('edge');
    // an empty payload renders nothing (the block collapses)
    show(
      <DashWidgetView
        widget={mkWidget('topology_map', 'builtin', 0, 4, 12, 6)}
        result={ok({ map: null })}
        ctx={ctx()}
      />,
    );
    expect(screen.getAllByTestId('dash-widget').at(-1)!.innerHTML).toBe('');
  });
});
