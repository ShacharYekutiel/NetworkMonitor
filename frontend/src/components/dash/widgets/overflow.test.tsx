// [dash-D1] A fixed-size widget never hides content silently ("+N more" to scroll in a session,
// "not shown" on a kiosk), and the gauge arc at small / zero / above-max values.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../../i18n';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { gaugePayload, mkWidget, ok } from '../../../test/dashFixtures';
import type { StatusGridPayload, WidgetResult } from '../../../api/dashboards';
import type { WidgetCtx } from '../WidgetFrame';
import { DashWidgetView } from '.';

const ctx = (over: Partial<WidgetCtx> = {}): WidgetCtx => ({
  canEdit: false,
  variables: [],
  ...over,
});
const show = (node: React.ReactNode) => render(<DashWrap>{node}</DashWrap>);
const tile = (id: number) => ({
  id,
  name: `dev${id}`,
  status: 'up' as const,
  counts: null,
  device_id: null,
  device_name: null,
  group_name: null,
  acknowledged: false,
});
const grid: StatusGridPayload = {
  of: 'devices',
  items: [1, 2, 3, 4, 5].map(tile),
  groups: null,
  total: 5,
  shown: 5,
};
const deps = { sensor_ids: [], device_ids: [], binding_ids: [] };
const res = (data: WidgetResult['data']): WidgetResult => ({
  state: 'ok',
  reason: null,
  reason_detail: null,
  data,
  deps,
  truncated: false,
  outside_scope: 0,
});

/** jsdom has no layout: a 100 px box whose tiles sit 40 px apart (tiles 3–5 below the box). */
function fakeLayout() {
  const proto = HTMLElement.prototype;
  const orig = {
    sh: Object.getOwnPropertyDescriptor(proto, 'scrollHeight'),
    ch: Object.getOwnPropertyDescriptor(proto, 'clientHeight'),
    rect: proto.getBoundingClientRect,
  };
  Object.defineProperty(proto, 'scrollHeight', {
    configurable: true,
    get() {
      return this.querySelector('[data-testid="grid-tile"]') ? 200 : 0;
    },
  });
  Object.defineProperty(proto, 'clientHeight', {
    configurable: true,
    get() {
      return 100;
    },
  });
  proto.getBoundingClientRect = function (this: HTMLElement) {
    if (this.getAttribute('data-testid') === 'grid-tile') {
      const i = [...this.parentElement!.children].indexOf(this);
      return { top: i * 40, bottom: i * 40 + 30 } as DOMRect;
    }
    return { top: 0, bottom: 100 } as DOMRect;
  };
  return () => {
    if (orig.sh) Object.defineProperty(proto, 'scrollHeight', orig.sh);
    else delete (proto as unknown as Record<string, unknown>).scrollHeight;
    if (orig.ch) Object.defineProperty(proto, 'clientHeight', orig.ch);
    else delete (proto as unknown as Record<string, unknown>).clientHeight;
    proto.getBoundingClientRect = orig.rect;
  };
}

let restore: (() => void) | null = null;
beforeEach(async () => {
  await i18n.changeLanguage('en');
  mockFetch(dashRoutes({ dashboards: true }));
});
afterEach(() => {
  restore?.();
  restore = null;
  vi.unstubAllGlobals();
});

describe('[dash-D1] content taller than a fixed box', () => {
  it('session: "+N more — scroll" and the box scrolls', async () => {
    restore = fakeLayout();
    show(
      <DashWidgetView
        widget={mkWidget('g', 'status_grid', 0, 0, 6, 2)}
        result={res(grid)}
        ctx={ctx()}
      />,
    );
    const more = await screen.findByTestId('widget-more');
    expect(more.textContent).toBe('+3 more — scroll to see them');
    expect(more.previousElementSibling!.className).toContain('overflow-auto');
  });

  it('kiosk: says what is not shown (it cannot scroll)', async () => {
    restore = fakeLayout();
    mockFetch(dashRoutes({ dashboards: true, lang: 'he' }));
    await i18n.changeLanguage('he');
    show(
      <DashWidgetView
        widget={mkWidget('g', 'status_grid', 0, 0, 6, 2)}
        result={res(grid)}
        ctx={ctx({ kiosk: true })}
      />,
    );
    expect((await screen.findByTestId('widget-more')).textContent).toBe(
      'עוד 3 לא מוצגים — יש להגדיל את הרכיב',
    );
  });

  it('content that fits: no note', async () => {
    show(
      <DashWidgetView
        widget={mkWidget('g', 'status_grid', 0, 0, 6, 4)}
        result={res(grid)}
        ctx={ctx()}
      />,
    );
    await screen.findAllByTestId('grid-tile');
    expect(screen.queryByTestId('widget-more')).toBeNull();
  });
});

describe('[dash-D1] gauge arc', () => {
  const g = (value: number) => {
    const p = gaugePayload();
    return ok({ ...p, channel: { ...p.channel, value } });
  };
  it('a small value is a thin segment (butt caps), zero draws nothing, above max is clamped', async () => {
    const w = mkWidget('g1', 'gauge', 0, 0, 3, 3);
    const v = show(<DashWidgetView widget={w} result={g(3)} ctx={ctx()} />);
    const arc = await screen.findByTestId('gauge-value-arc');
    expect(arc.getAttribute('stroke-linecap')).toBeNull();
    v.unmount();
    const z = show(<DashWidgetView widget={w} result={g(0)} ctx={ctx()} />);
    await screen.findByTestId('gauge');
    expect(screen.queryByTestId('gauge-value-arc')).toBeNull();
    z.unmount();
    show(<DashWidgetView widget={w} result={g(250)} ctx={ctx()} />);
    expect((await screen.findByTestId('gauge-value-arc')).getAttribute('d')).toMatch(
      / 90\.00 50\.00$/,
    );
    expect(screen.getByTestId('value-text').textContent).toBe('250%');
  });
});
