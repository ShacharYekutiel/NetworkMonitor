// [dash-D1] Owner decision 2026-12-03: a kiosk dashboard taller than the screen — the editor's
// estimate, the "fit" scale and its legibility floor, the slow-scroll / paging timeline.
import { describe, expect, it } from 'vitest';
import { mkDefinition, mkWidget } from '../test/dashFixtures';
import {
  FIT_FLOOR,
  KIOSK_CHROME_PX,
  KIOSK_HEADER_WRAP_PX,
  PAGE_S,
  SCROLL_PAUSE_S,
  SCROLL_PX_S,
  fitScale,
  gridHeight,
  kioskFit,
  scrollPlan,
  viewportParam,
} from './kioskFit';

const rows = (n: number) => mkDefinition([mkWidget('a', 'value', 0, 0, 12, n)]);

describe('[dash-D1] kiosk fit: the editor estimate', () => {
  it('grid height from the boxes (48 px rows, 16 px gaps); phone: the one-column order', () => {
    expect(gridHeight(rows(1), 1920)).toBe(48);
    expect(gridHeight(rows(10), 1920)).toBe(10 * 48 + 9 * 16);
    const two = mkDefinition([
      mkWidget('a', 'text', 0, 0, 6, 2),
      mkWidget('b', 'text', 6, 0, 6, 3),
    ]);
    expect(gridHeight(two, 1920)).toBe(3 * 48 + 2 * 16); // side by side
    expect(gridHeight(two, 390)).toBe(2 * 48 + 16 + 16 + 3 * 48 + 2 * 16); // stacked
  });

  it('fits / taller than one screen / too tall to fit legibly', () => {
    const vp = { w: 1920, h: 1080 };
    const avail = 1080 - KIOSK_CHROME_PX;
    const fits = kioskFit(rows(13), vp); // 13 rows = 816 px
    expect(fits).toMatchObject({ tall: false, scale: 1, illegible: false, pass_s: 0 });
    expect(fits.available).toBe(avail);
    const tall = kioskFit(rows(16), vp); // 1008 px
    expect(tall.tall).toBe(true);
    expect(tall.scale).toBeCloseTo(avail / 1008, 5);
    expect(tall.scale).toBeGreaterThanOrEqual(FIT_FLOOR);
    expect(tall.illegible).toBe(false);
    expect(tall.pass_s).toBe(Math.ceil(2 * SCROLL_PAUSE_S + (1008 - avail) / SCROLL_PX_S));
    const huge = kioskFit(rows(30), vp);
    expect(huge.illegible).toBe(true);
    expect(huge.scale).toBeLessThan(FIT_FLOOR);
    // the same dashboard on a taller screen fits
    expect(kioskFit(rows(16), { w: 1080, h: 1920 }).tall).toBe(false);
  });

  // The kiosk header (logo, screen name, "updated <time>", the clock) is one flex row that wraps when
  // they do not fit the width: the clock goes to a row of its own (CI 2026-12-07, 1280 px, measured
  // +65.3 px). The estimate must not promise that space: a long name reserves the second row.
  it('a short screen name: the header is one row (the space as before)', () => {
    for (const vp of [
      { w: 1920, h: 1080 },
      { w: 1280, h: 720 },
    ]) {
      expect(kioskFit(rows(16), vp, false, 'NOC left').available).toBe(vp.h - KIOSK_CHROME_PX);
      expect(kioskFit(rows(16), vp, false, 'qa-i13 resize-mxdejiri812').available).toBe(
        vp.h - KIOSK_CHROME_PX,
      );
      // no name known: one row (as before)
      expect(kioskFit(rows(16), vp).available).toBe(vp.h - KIOSK_CHROME_PX);
    }
  });

  it('a long screen name: two header rows reserved, at least the space the wall really lost', () => {
    const ci = 'qa-i13 reduced many-mxdemo7d312'; // wrapped on the CI wall at 1280 px
    const vp = { w: 1280, h: 720 };
    const a = kioskFit(rows(28), vp, false, ci).available;
    expect(a).toBe(720 - KIOSK_CHROME_PX - KIOSK_HEADER_WRAP_PX);
    // the wall with the wrapped header had 720 − 213 − 65.3 = 441.7 px: the estimate is not more
    expect(a).toBeLessThanOrEqual(441);
    // the same name on a 1920 px wall stays on one row
    expect(kioskFit(rows(28), { w: 1920, h: 1080 }, false, ci).available).toBe(
      1080 - KIOSK_CHROME_PX,
    );
    // a name longer than the row wraps itself: one more name line per row of width it needs
    const huge = 'Network operations centre, building B, floor 3 — core and edge switches';
    expect(kioskFit(rows(28), vp, false, huge).available).toBeLessThan(a);
    // wide (CJK) characters count wider than Latin ones
    expect(kioskFit(rows(28), vp, false, '網路監控中心大廳主牆面左側螢幕第一號').available).toBe(a);
    // a phone: the name and the clock never share the row (and the name may take two lines)
    expect(
      kioskFit(rows(28), { w: 390, h: 844 }, false, 'qa-i13 ed phone-mx1').available,
    ).toBeLessThanOrEqual(844 - KIOSK_CHROME_PX - KIOSK_HEADER_WRAP_PX);
    expect(kioskFit(rows(28), { w: 390, h: 844 }, false, 'NOC').available).toBe(
      844 - KIOSK_CHROME_PX - KIOSK_HEADER_WRAP_PX,
    );
  });

  it('fitScale never enlarges and never divides by nothing', () => {
    expect(fitScale(500, 800)).toBe(1);
    expect(fitScale(1600, 800)).toBe(0.5);
    expect(fitScale(0, 800)).toBe(1);
    expect(viewportParam(1920.4, 1079.6)).toBe('1920x1080');
  });
});

describe('[dash-D1] kiosk slow scroll', () => {
  it('pauses at the top, scrolls down at a calm pace, pauses at the bottom, comes back', () => {
    const p = scrollPlan(1600, 1000, false); // 600 px to travel = 20 s at 30 px/s
    const move = 600 / SCROLL_PX_S;
    expect(p.max).toBe(600);
    expect(p.pass_s).toBe(2 * SCROLL_PAUSE_S + move);
    expect(p.cycle_s).toBe(2 * SCROLL_PAUSE_S + 2 * move);
    expect(p.at(0)).toBe(0);
    expect(p.at(SCROLL_PAUSE_S - 0.1)).toBe(0);
    expect(p.at(SCROLL_PAUSE_S + 10)).toBe(300);
    expect(p.at(SCROLL_PAUSE_S + move + 1)).toBe(600); // the bottom pause
    expect(p.at(2 * SCROLL_PAUSE_S + move + 10)).toBe(300); // on the way back
    expect(p.at(p.cycle_s + 1)).toBe(0); // and again
  });

  it('reduced motion: pages (one row of overlap), each shown PAGE_S, then the first again', () => {
    const p = scrollPlan(2000, 800, true); // max 1200, page step 736
    expect(p.max).toBe(1200);
    expect(p.at(0)).toBe(0);
    expect(p.at(PAGE_S - 0.1)).toBe(0);
    expect(p.at(PAGE_S)).toBe(736);
    expect(p.at(2 * PAGE_S)).toBe(1200); // the last page ends at the bottom
    expect(p.pass_s).toBe(3 * PAGE_S);
    expect(p.at(3 * PAGE_S)).toBe(0);
    // every value is a page offset: no animation in between
    const seen = new Set(Array.from({ length: 60 }, (_, i) => p.at(i / 2)));
    expect([...seen].sort((a, b) => a - b)).toEqual([0, 736, 1200]);
  });

  it('content that fits does not move', () => {
    const p = scrollPlan(700, 800, false);
    expect(p).toMatchObject({ max: 0, pass_s: 0 });
    expect(p.at(42)).toBe(0);
  });
});
