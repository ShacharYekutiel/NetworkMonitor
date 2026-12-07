// [dash-D1] Owner decision 2026-12-03: a kiosk dashboard taller than the screen. A wall is not
// scrolled by anyone, so each screen either scales the dashboard to fit ("fit", the default —
// never clipped) or scrolls it slowly down and back ("scroll"). Pure: the editor's estimate and
// warning, and the kiosk's scale and scroll timeline (api.md § [dash-D1] Kiosk screens).
import type { DashboardDefinition, KioskDisplay, KioskViewport } from '../api/dashboards';
import { bottom, GAP_PX, mobileHeight, mobileRows, ROW_PX } from './dashGrid';

/**
 * The smallest scale "fit" may use and still be called legible. The widgets' body text is
 * 14.5 px and their secondary text (messages, times, notes) 12–13 px; at 0.75 that secondary
 * text is about 9–10 px, the smallest size that stays readable on a 1080p wall a few metres away
 * (and the usual browser minimum font size). Below it the editor says the dashboard is too tall
 * to fit legibly — the kiosk still fits it (never clipped), but the admin is told to choose slow
 * scroll or split the dashboard across the rotation.
 */
export const FIT_FLOOR = 0.75;
/** Slow scroll: a calm reading pace (px per second, both directions). */
export const SCROLL_PX_S = 30;
/** Slow scroll: the pause at the top and at the bottom (seconds). */
export const SCROLL_PAUSE_S = 6;
/** Reduced motion: each page is shown this long (seconds), then the next one replaces it. */
export const PAGE_S = 10;
/** Reduced motion: consecutive pages overlap by one grid row, so no line is lost between them. */
export const PAGE_OVERLAP_PX = ROW_PX + GAP_PX;
/** The size assumed for a screen that has not reported one yet (a 1080p wall). */
export const ASSUMED_VIEWPORT: KioskViewport = { w: 1920, h: 1080 };
/**
 * The kiosk page around the dashboard grid at ≥ 640 px (pages/KioskPage.tsx and KioskDashboard):
 * 34 px padding, the 64 px clock row and its 26 px margin, the dashboard name (26 px text, 39 px
 * line) and its 16 px margin, 34 px padding at the bottom.
 */
export const KIOSK_CHROME_PX = 34 + 64 + 26 + 39 + 16 + 34;
/**
 * The kiosk header is one flex row that wraps (pages/KioskPage.tsx): the 32 px logo, the screen
 * name (34 px semibold), a spacer, "updated <time>" and the 64 px clock (40 px below 640 px), 16 px
 * apart. When they do not fit the width the clock goes to a row of its own: one more line of the
 * name's row (34 px text, 49.3 px line, rounded up) and the 16 px row gap. Measured on a 1280 px
 * wall (CI 2026-12-07): the page grew by 65.3 px.
 */
export const KIOSK_HEADER_WRAP_PX = 50 + 16;

/** East Asian wide characters (and astral ones, e.g. emoji): about 1 em each. */
const WIDE =
  /[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe4f\uff00-\uff60\uffe0-\uffe6]/u;

/**
 * The header's extra height on a screen `w` px wide showing `name` (0: one row). An estimate on
 * the safe side: the name at 0.62 em a character (Inter semibold measures about 0.57 em; wide
 * East Asian characters 1 em), "updated <time>" 180 px (151–155 px measured), the clock 380 px at
 * 64 px ("12:59:59 PM"; 339 px measured for "3:45:06 PM"). A name wider than the row wraps itself:
 * one name line per row of width it needs.
 */
export function kioskHeaderExtraPx(name: string | undefined, w: number): number {
  const phone = w < 640;
  if (name === undefined && !phone) return 0; // the name is not known: one row, as before
  const row = w - (phone ? 2 * 20 : 2 * 44); // the page's side padding (p-5 / px-11)
  const clock = phone ? 240 : 380;
  const updated = 180;
  const logoAndGaps = 32 + 4 * 16;
  let em = 0;
  for (const ch of name ?? '') em += WIDE.test(ch) || ch.codePointAt(0)! > 0xffff ? 1 : 0.62;
  const nameW = em * 34;
  if (logoAndGaps + nameW + updated + clock <= row) return 0;
  const nameLines = Math.max(1, Math.ceil(nameW / Math.max(1, row - 32 - 16)));
  return nameLines * (KIOSK_HEADER_WRAP_PX - 16) + 16;
}

const rowsPx = (h: number) => (h > 0 ? h * ROW_PX + (h - 1) * GAP_PX : 0);

/**
 * The height of the dashboard grid on a kiosk of width `w` (px), from the layout: the boxes'
 * rows (desktop) or the phone column. Auto-height widgets (lists, tables, text) can grow past
 * their box, so this is the least height; the kiosk itself measures the real one.
 */
export function gridHeight(def: DashboardDefinition, w: number): number {
  if (w >= 640) return rowsPx(bottom(def.widgets));
  const rows = mobileRows(def);
  const heights = rows.map((r) => rowsPx(Math.max(...r.map((id) => mobileHeight(def, id)))));
  return heights.reduce((a, b) => a + b, 0) + Math.max(0, rows.length - 1) * GAP_PX;
}

export type KioskFit = {
  /** the grid's (least) height and the height the screen has for it, px */
  height: number;
  available: number;
  /** taller than one screen */
  tall: boolean;
  /** the scale "fit" uses (≤ 1) */
  scale: number;
  /** "fit" would go below FIT_FLOOR */
  illegible: boolean;
  /** "scroll": seconds of one pass (top pause, down, bottom pause) */
  pass_s: number;
};

/**
 * The editor's view of one kiosk screen showing `def`; `screenName`: the name in its header (a long
 * one wraps the header, see kioskHeaderExtraPx).
 */
export function kioskFit(
  def: DashboardDefinition,
  viewport: KioskViewport,
  reducedMotion = false,
  screenName?: string,
): KioskFit {
  const height = gridHeight(def, viewport.w);
  const available = Math.max(
    1,
    viewport.h - KIOSK_CHROME_PX - kioskHeaderExtraPx(screenName, viewport.w),
  );
  const tall = height > available;
  const scale = tall ? available / height : 1;
  return {
    height,
    available,
    tall,
    scale,
    illegible: tall && scale < FIT_FLOOR,
    pass_s: tall ? scrollPlan(height, available, reducedMotion).pass_s : 0,
  };
}

/** The "fit" scale for content `height` in `available` px (1 when it fits). */
export function fitScale(height: number, available: number): number {
  if (height <= 0 || available <= 0 || height <= available) return 1;
  return available / height;
}

export type ScrollPlan = {
  /** the furthest offset (content height − visible height), 0 when it fits */
  max: number;
  /** seconds of one pass: the screen stays on the dashboard at least this long */
  pass_s: number;
  /** seconds of one full cycle (down and back up / every page) */
  cycle_s: number;
  /** the offset (px from the top) `t` seconds after the dashboard appeared */
  at: (t: number) => number;
};

/**
 * Slow scroll: pause at the top, scroll down at SCROLL_PX_S, pause at the bottom, scroll back up,
 * and again. With `reducedMotion` it pages instead of moving: pages of the visible height (less
 * one row of overlap), each shown PAGE_S, then back to the first.
 */
export function scrollPlan(height: number, visible: number, reducedMotion: boolean): ScrollPlan {
  const max = Math.max(0, Math.round(height - visible));
  if (max === 0) return { max, pass_s: 0, cycle_s: 0, at: () => 0 };
  if (reducedMotion) {
    const step = Math.max(1, visible - PAGE_OVERLAP_PX);
    const pages = Math.ceil(max / step) + 1;
    const cycle = pages * PAGE_S;
    return {
      max,
      pass_s: cycle,
      cycle_s: cycle,
      at: (t) => {
        const page = Math.floor((((t % cycle) + cycle) % cycle) / PAGE_S);
        return Math.min(max, page * step);
      },
    };
  }
  const move = max / SCROLL_PX_S;
  const cycle = 2 * SCROLL_PAUSE_S + 2 * move;
  return {
    max,
    pass_s: Math.ceil(2 * SCROLL_PAUSE_S + move),
    cycle_s: cycle,
    at: (t) => {
      const x = ((t % cycle) + cycle) % cycle;
      if (x < SCROLL_PAUSE_S) return 0;
      if (x < SCROLL_PAUSE_S + move) return (x - SCROLL_PAUSE_S) * SCROLL_PX_S;
      if (x < 2 * SCROLL_PAUSE_S + move) return max;
      return Math.max(0, max - (x - 2 * SCROLL_PAUSE_S - move) * SCROLL_PX_S);
    },
  };
}

/** "1920x1080" — the `viewport` the kiosk reports. */
export function viewportParam(w: number, h: number): string {
  return `${Math.round(w)}x${Math.round(h)}`;
}

/** The display a screen uses (absent: "fit", the default). */
export function displayOf(d: KioskDisplay | null | undefined): KioskDisplay {
  return d === 'scroll' ? 'scroll' : 'fit';
}
