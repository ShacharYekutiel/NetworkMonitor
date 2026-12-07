// [dash-D1] Owner decision 2026-12-03: on the wall, a dashboard taller than the screen is scaled
// to fit or scrolled slowly (paged with reduced motion), the rotation stays on it for one pass;
// in the editor, a warning per wall screen that shows it (he + en).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../../i18n';
import type { KioskViewD1 } from '../../api/dashboards';
import { mkData, mkDefinition, mkWidget, ok, valuePayload } from '../../test/dashFixtures';
import {
  KIOSK_CHROME_PX,
  KIOSK_HEADER_WRAP_PX,
  SCROLL_PAUSE_S,
  SCROLL_PX_S,
} from '../../lib/kioskFit';
import { KioskFitFrame, KioskRotation, PREFETCH_S } from './KioskDashboard';
import { KioskTallWarnings } from './KioskTallWarning';

const wrap = (n: React.ReactNode) => (
  <QueryClientProvider client={new QueryClient()}>{n}</QueryClientProvider>
);

const FAKE: (
  | 'setTimeout'
  | 'clearTimeout'
  | 'setInterval'
  | 'clearInterval'
  | 'Date'
  | 'requestAnimationFrame'
  | 'cancelAnimationFrame'
)[] = [
  'setTimeout',
  'clearTimeout',
  'setInterval',
  'clearInterval',
  'Date',
  'requestAnimationFrame',
  'cancelAnimationFrame',
];

/** jsdom has no layout: the content is `content` px tall, the window `win` px. */
function layout(content: number, win: number) {
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(content);
  vi.stubGlobal('innerHeight', win);
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('[dash-D1] kiosk: fit to screen', () => {
  it('a dashboard that fits is left alone', () => {
    layout(500, 1080);
    render(<KioskFitFrame display="fit">x</KioskFitFrame>);
    const f = screen.getByTestId('kiosk-fit');
    expect(f.dataset.tall).toBeUndefined();
    expect(f.dataset.scale).toBeUndefined();
    expect((f.firstElementChild as HTMLElement).style.transform).toBe('');
  });

  it('taller: scaled to the space left (never clipped), wider in proportion, from the start edge', () => {
    layout(2000, 1000);
    render(<KioskFitFrame display="fit">x</KioskFitFrame>);
    const f = screen.getByTestId('kiosk-fit');
    expect(f.dataset.tall).toBe('true');
    expect(f.dataset.scale).toBe('0.500');
    const inner = f.firstElementChild as HTMLElement;
    expect(inner.style.transform).toBe('scale(0.5)');
    expect(inner.style.width).toBe('200%');
    expect(inner.style.transformOrigin).toBe('left top');
    expect(f.style.height).toBe('1000px'); // the whole scaled content: nothing cut off
  });
});

describe('[dash-D1] kiosk: slow scroll', () => {
  it('scrolls down at a calm pace after a pause; reports one pass as the minimum dwell', async () => {
    vi.useFakeTimers({ toFake: FAKE });
    layout(1600, 1000);
    const onMinDwell = vi.fn();
    render(
      <KioskFitFrame display="scroll" onMinDwell={onMinDwell}>
        x
      </KioskFitFrame>,
    );
    const f = screen.getByTestId('kiosk-fit');
    expect(f.style.height).toBe('1000px');
    expect(onMinDwell).toHaveBeenLastCalledWith(2 * SCROLL_PAUSE_S + 600 / SCROLL_PX_S);
    await act(async () => {
      await vi.advanceTimersByTimeAsync((SCROLL_PAUSE_S - 1) * 1000);
    });
    expect(f.dataset.offset).toBe('0');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(11_000);
    });
    expect(Number(f.dataset.offset)).toBeGreaterThan(250);
    expect(Number(f.dataset.offset)).toBeLessThan(350);
    expect((f.firstElementChild as HTMLElement).style.transform).toMatch(/^translateY\(-\d+px\)$/);
  });

  it('prefers-reduced-motion: pages instead of moving', async () => {
    vi.useFakeTimers({ toFake: FAKE });
    vi.stubGlobal('matchMedia', (q: string) => ({
      matches: q.includes('reduced-motion'),
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    layout(2000, 800);
    render(<KioskFitFrame display="scroll">x</KioskFitFrame>);
    const f = screen.getByTestId('kiosk-fit');
    const seen = new Set<string>();
    for (let i = 0; i < 25; i++) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      seen.add(f.dataset.offset!);
    }
    expect([...seen].map(Number).sort((a, b) => a - b)).toEqual([0, 736, 1200]);
  });
});

describe('[dash-D1] kiosk: the space above the frame changes while the wall runs', () => {
  // CI 2026-12-07 (i13, 1280×720): the header wrapped (the clock on a row of its own) after the frame
  // had measured its height; the frame kept it and the page itself grew by that row (785 px tall).
  it('re-measured when the header above wraps and unwraps, or a banner comes and goes', async () => {
    layout(2000, 800);
    let top = 200; // the frame's top in the window
    const rect = HTMLElement.prototype.getBoundingClientRect;
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      return this.dataset.testid === 'kiosk-fit'
        ? ({ top, bottom: top, left: 0, right: 0, width: 0, height: 0, x: 0, y: top } as DOMRect)
        : rect.call(this);
    });
    // jsdom has no ResizeObserver: one that the test triggers for an element
    const observers: { cb: ResizeObserverCallback; els: Set<Element> }[] = [];
    vi.stubGlobal(
      'ResizeObserver',
      class {
        els = new Set<Element>();
        constructor(public cb: ResizeObserverCallback) {
          observers.push(this);
        }
        observe(e: Element) {
          this.els.add(e);
        }
        unobserve(e: Element) {
          this.els.delete(e);
        }
        disconnect() {
          this.els.clear();
        }
      },
    );
    const resized = (el: Element) =>
      act(() => {
        for (const o of observers) if (o.els.has(el)) o.cb([], o as unknown as ResizeObserver);
      });
    render(
      <div data-testid="kiosk">
        <header data-testid="hdr">clock</header>
        <section>
          <h2>name</h2>
          <KioskFitFrame display="scroll">x</KioskFitFrame>
        </section>
      </div>,
    );
    const f = screen.getByTestId('kiosk-fit');
    expect(f.style.height).toBe('600px');
    top = 265; // the header wrapped
    resized(screen.getByTestId('hdr'));
    expect(f.style.height).toBe('535px');
    top = 200; // one row again
    resized(screen.getByTestId('hdr'));
    expect(f.style.height).toBe('600px');
    // a banner above the dashboard (the stale-data warning), then gone
    const banner = document.createElement('div');
    top = 280;
    await act(async () => {
      screen.getByTestId('kiosk').insertBefore(banner, f.parentElement);
      await Promise.resolve();
    });
    expect(f.style.height).toBe('520px');
    top = 200;
    await act(async () => {
      banner.remove();
      await Promise.resolve();
    });
    expect(f.style.height).toBe('600px');
  });
});

describe('[dash-D1] kiosk: the observers of the space above the frame', () => {
  /** A ResizeObserver the test can see (jsdom has none): what each one observes right now. */
  function trackResize() {
    const all: { cb: ResizeObserverCallback; els: Set<Element>; disconnects: number }[] = [];
    vi.stubGlobal(
      'ResizeObserver',
      class {
        els = new Set<Element>();
        disconnects = 0;
        constructor(public cb: ResizeObserverCallback) {
          all.push(this);
        }
        observe(e: Element) {
          this.els.add(e);
        }
        unobserve(e: Element) {
          this.els.delete(e);
        }
        disconnect() {
          this.disconnects++;
          this.els.clear();
        }
      },
    );
    const fire = (el: Element) =>
      act(() => {
        for (const o of all) if (o.els.has(el)) o.cb([], o as unknown as ResizeObserver);
      });
    return { all, fire, live: () => all.filter((o) => o.els.size > 0).length };
  }
  /** jsdom's MutationObserver, counting the ones not disconnected. */
  function trackMutation() {
    const live = new Set<MutationObserver>();
    const Real = MutationObserver;
    vi.stubGlobal(
      'MutationObserver',
      class extends Real {
        constructor(cb: MutationCallback) {
          super(cb);
          live.add(this);
        }
        disconnect() {
          live.delete(this);
          super.disconnect();
        }
      },
    );
    return live;
  }
  /** Counts the frame's measurements (each reads its top once). */
  function countMeasures(top = 200) {
    const rect = HTMLElement.prototype.getBoundingClientRect;
    let n = 0;
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      if (this.dataset.testid !== 'kiosk-fit') return rect.call(this);
      n++;
      return { top, bottom: top, left: 0, right: 0, width: 0, height: 0, x: 0, y: top } as DOMRect;
    });
    return () => n;
  }
  const Page = ({ frame = true }: { frame?: boolean }) => (
    <div data-testid="kiosk">
      <header data-testid="hdr">
        <span data-testid="clock">3:08:50 PM</span>
      </header>
      <section>
        <h2>name</h2>
        {frame && <KioskFitFrame display="scroll">x</KioskFitFrame>}
      </section>
    </div>
  );

  it('unmounted: every observer and the resize listener are gone, nothing measures any more', async () => {
    layout(2000, 800);
    const ro = trackResize();
    const mo = trackMutation();
    const measures = countMeasures();
    const { rerender } = render(<Page />);
    expect(ro.live()).toBe(1);
    expect(mo.size).toBe(1);
    const hdr = screen.getByTestId('hdr');
    rerender(<Page frame={false} />); // the page stays, the frame goes (a new rotation step)
    expect(screen.queryByTestId('kiosk-fit')).toBeNull();
    expect(ro.live()).toBe(0);
    expect(ro.all.every((o) => o.disconnects > 0)).toBe(true);
    expect(mo.size).toBe(0);
    const n = measures();
    ro.fire(hdr);
    window.dispatchEvent(new Event('resize'));
    await act(async () => {
      screen.getByTestId('kiosk').prepend(document.createElement('div'));
      await Promise.resolve();
    });
    expect(measures()).toBe(n);
    // mounted again and again: still one of each, not one more per mount
    for (let i = 0; i < 3; i++) {
      rerender(<Page />);
      rerender(<Page frame={false} />);
    }
    rerender(<Page />);
    expect(ro.live()).toBe(1);
    expect(mo.size).toBe(1);
  });

  it('nothing above changes: the frame keeps its height and pages as before, no extra measuring', async () => {
    vi.useFakeTimers({ toFake: FAKE });
    vi.stubGlobal('matchMedia', (q: string) => ({
      matches: q.includes('reduced-motion'),
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    layout(2000, 1000); // 1000 − 200 above = 800 px, as the paging test without a page around it
    const ro = trackResize();
    trackMutation();
    const measures = countMeasures(200);
    render(<Page />);
    const f = screen.getByTestId('kiosk-fit');
    expect(f.style.height).toBe('800px');
    const n = measures();
    // the clock ticks (text inside the header: not a change of the space above)
    await act(async () => {
      screen.getByTestId('clock').textContent = '3:08:51 PM';
      await Promise.resolve();
    });
    expect(measures()).toBe(n);
    // a resize notification with the same layout: measured, nothing changes
    ro.fire(screen.getByTestId('hdr'));
    expect(f.style.height).toBe('800px');
    const seen = new Set<string>();
    for (let i = 0; i < 25; i++) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      seen.add(f.dataset.offset!);
    }
    expect([...seen].map(Number).sort((a, b) => a - b)).toEqual([0, 736, 1200]);
    expect(f.style.height).toBe('800px');
  });
});

describe('[dash-D1] kiosk rotation and slow scroll', () => {
  const def = mkDefinition([mkWidget('v', 'value', 0, 0, 3, 2)]);
  const view = (n: number): KioskViewD1 & Record<string, unknown> => ({
    rotation: { count: 2, step: n, dwell_s: 10, next_step: (n + 1) % 2, display: 'scroll' },
    dashboard: {
      id: 10 + n,
      name: `Wall ${n}`,
      revision: 1,
      definition: def,
      data: mkData({ v: ok(valuePayload()) }),
    },
  });

  it('the dwell is at least one full pass of the scroll', async () => {
    vi.useFakeTimers({ toFake: FAKE });
    layout(1600, 1000); // a pass: 6 + (1600 - visible) / 30 + 6 s, well over the 10 s dwell
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (u: string) => {
        calls.push(String(u));
        const n = Number(/step=(\d+)/.exec(String(u))?.[1] ?? 0);
        return new Response(JSON.stringify(view(n)), { status: 200 });
      }),
    );
    render(wrap(<KioskRotation token="tok" view={view(0)} />));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(12_000); // past the 10 s dwell
    });
    expect(screen.getByText('Wall 0')).toBeInTheDocument(); // still scrolling its first pass
    expect(calls.filter((c) => c.includes('step=1'))).toEqual([]);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(screen.getByText('Wall 1')).toBeInTheDocument();
    expect(PREFETCH_S).toBe(5);
  });
});

describe('[dash-D1] editor: taller than a wall screen', () => {
  const tall = mkDefinition([mkWidget('a', 'value', 0, 0, 12, 16)]); // 1008 px
  const huge = mkDefinition([mkWidget('a', 'value', 0, 0, 12, 30)]);

  it('always warns per screen that shows it: fitted / scrolled / too tall to fit legibly', () => {
    const { rerender } = render(
      <KioskTallWarnings
        definition={tall}
        screens={[
          { id: 1, name: 'NOC left', display: 'fit', viewport: { w: 1920, h: 1080 } },
          { id: 2, name: 'NOC right', display: 'scroll', viewport: null },
          { id: 3, name: 'Portrait', display: 'fit', viewport: { w: 1080, h: 1920 } },
        ]}
      />,
    );
    const items = screen.getAllByTestId('kiosk-tall');
    expect(items.map((x) => [x.dataset.screenId, x.dataset.kind])).toEqual([
      ['1', 'fit'],
      ['2', 'scroll'],
    ]);
    const pct = Math.floor(((1080 - KIOSK_CHROME_PX) / 1008) * 100);
    expect(items[0]).toHaveTextContent('Taller than one screen of “NOC left”');
    expect(items[0]).toHaveTextContent(
      `1920×1080 the screen scales this dashboard down to ${pct}%`,
    );
    expect(items[1]).toHaveTextContent('scrolls slowly down and back up');
    expect(items[1]).toHaveTextContent('assumed: the screen has not reported its size yet');
    rerender(
      <KioskTallWarnings
        definition={huge}
        screens={[{ id: 1, name: 'NOC left', display: 'fit', viewport: { w: 1920, h: 1080 } }]}
      />,
    );
    const w = screen.getByTestId('kiosk-tall');
    expect(w.dataset.kind).toBe('illegible');
    expect(w).toHaveTextContent('Too tall to fit legibly on “NOC left”');
    expect(w).toHaveTextContent('below the 75% needed for legible text');
    expect(w).toHaveTextContent('slow scroll, or split the dashboard');
  });

  it("a long screen name wraps the wall's header: the estimate does not promise that row", () => {
    // 1280×1250: 1037 px for the grid with a one-row header (1008 px fit), 971 px with two
    const vp = { w: 1280, h: 1250 };
    render(
      <KioskTallWarnings
        definition={tall}
        screens={[
          { id: 1, name: 'NOC', display: 'fit', viewport: vp },
          { id: 2, name: 'qa-i13 reduced many-mxdemo7d312', display: 'fit', viewport: vp },
        ]}
      />,
    );
    const items = screen.getAllByTestId('kiosk-tall');
    expect(items.map((x) => x.dataset.screenId)).toEqual(['2']);
    const pct = Math.floor(((1250 - KIOSK_CHROME_PX - KIOSK_HEADER_WRAP_PX) / 1008) * 100);
    expect(items[0]).toHaveTextContent(
      `1280×1250 the screen scales this dashboard down to ${pct}%`,
    );
  });

  it('nothing when it fits or no wall screen shows it; Hebrew', async () => {
    const { container, rerender } = render(<KioskTallWarnings definition={tall} screens={[]} />);
    expect(container).toBeEmptyDOMElement();
    rerender(
      <KioskTallWarnings
        definition={mkDefinition([mkWidget('a', 'value', 0, 0, 12, 4)])}
        screens={[{ id: 1, name: 'NOC', display: 'fit', viewport: null }]}
      />,
    );
    expect(container).toBeEmptyDOMElement();
    await act(async () => {
      await i18n.changeLanguage('he');
    });
    rerender(
      <KioskTallWarnings
        definition={huge}
        screens={[{ id: 1, name: 'NOC', display: 'fit', viewport: null }]}
      />,
    );
    const w = within(screen.getByTestId('kiosk-tall'));
    expect(w.getByText('גבוה מדי כדי להיכנס בצורה קריאה ל„NOC”')).toBeInTheDocument();
    expect(screen.getByTestId('kiosk-tall')).toHaveTextContent('גלילה איטית');
  });
});
