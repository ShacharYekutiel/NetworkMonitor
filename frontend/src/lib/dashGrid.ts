// [dash-D1] Pure layout functions of the dashboard grid (architecture § IT.2.6). No DOM, no React.
//
// Positions are logical: `x` counts columns from the START edge (right in Hebrew), so a CSS grid
// mirrors the layout with no code. Only `cellFromPoint` and the keyboard steps know the screen
// direction. Every function returns a new layout and never mutates its input, so a drag preview
// is always computed from the layout at pick-up (a cancelled drag leaves no trace).

export const COLS = 12;
export const MAX_H = 48;
export const MAX_Y = 9999;
/** One row unit and the gap, in px (the design tokens --dash-row / --dash-gap). */
export const ROW_PX = 48;
export const GAP_PX = 16;

export type Box = { id: string; x: number; y: number; w: number; h: number };
export type Dir = 'ltr' | 'rtl';
export type Preset = 'full' | 'half' | 'third' | 'quarter';
export const PRESET_W: Record<Preset, number> = { full: 12, half: 6, third: 4, quarter: 3 };

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
const byReading = (a: Box, b: Box) => a.y - b.y || a.x - b.x || (a.id < b.id ? -1 : 1);

/** Reading order: by row, then by column from the start edge. */
export function normalize<T extends Box>(layout: readonly T[]): T[] {
  return [...layout].sort(byReading);
}

/** `[x, x+w) × [y, y+h)` intersect (a box never overlaps itself). */
export function overlaps(a: Box, b: Box): boolean {
  if (a.id === b.id) return false;
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

/** Keeps a box inside the grid: 1 ≤ w ≤ 12, 0 ≤ x ≤ 12 − w, 1 ≤ h ≤ 48, y ≥ 0. */
export function clampBox<T extends Box>(b: T): T {
  const w = clamp(Math.round(b.w), 1, COLS);
  const h = clamp(Math.round(b.h), 1, MAX_H);
  return {
    ...b,
    w,
    h,
    x: clamp(Math.round(b.x), 0, COLS - w),
    y: clamp(Math.round(b.y), 0, MAX_Y),
  };
}

/** Pushes `b` down until it overlaps nothing in `placed` (by the minimum rows each time). */
function pushBelow<T extends Box>(b: T, placed: readonly Box[]): T {
  let cur = b;
  for (;;) {
    const hits = placed.filter((p) => overlaps(cur, p));
    if (!hits.length) return cur;
    cur = { ...cur, y: Math.max(...hits.map((p) => p.y + p.h)) };
  }
}

/**
 * Classic vertical compaction: in reading order, each widget moves up while it overlaps nothing.
 * Overlapping input is also resolved (a widget that overlaps an earlier one is pushed below it).
 */
export function compactUp<T extends Box>(layout: readonly T[]): T[] {
  const placed: T[] = [];
  for (const item of normalize(layout)) {
    let b = pushBelow(item, placed);
    while (b.y > 0 && !placed.some((p) => overlaps({ ...b, y: b.y - 1 }, p)))
      b = { ...b, y: b.y - 1 };
    placed.push(b);
  }
  return placed;
}

/**
 * Places `moving` (already at its target), then every other widget in reading order: one that
 * overlaps something already placed is pushed down by the minimum rows (cascading). When the
 * widget moves down onto another, that other one goes above it if there is room (the swap a
 * user expects when dragging a widget below its neighbour).
 */
function settle<T extends Box>(layout: readonly T[], moving: T, movingDown: boolean): T[] {
  const placed: T[] = [moving];
  for (const item of normalize(layout)) {
    if (item.id === moving.id) continue;
    if (movingDown && overlaps(item, moving)) {
      const above = { ...item, y: moving.y - item.h };
      if (above.y >= 0 && !placed.some((p) => overlaps(above, p))) {
        placed.push(above);
        continue;
      }
    }
    placed.push(pushBelow(item, placed));
  }
  return compactUp(placed);
}

/** Moves widget `id` to cell (x, y): overlapped widgets are pushed down, then the grid compacts. */
export function moveTo<T extends Box>(layout: readonly T[], id: string, x: number, y: number): T[] {
  const cur = layout.find((b) => b.id === id);
  if (!cur) return [...layout];
  const moving = clampBox({ ...cur, x, y });
  return settle(layout, moving, moving.y > cur.y);
}

/** Resizes widget `id` (x + w ≤ 12, 1 ≤ h ≤ 48): overlapped widgets are pushed down, then compact. */
export function resizeTo<T extends Box>(
  layout: readonly T[],
  id: string,
  w: number,
  h: number,
): T[] {
  const cur = layout.find((b) => b.id === id);
  if (!cur) return [...layout];
  const wc = clamp(Math.round(w), 1, COLS - cur.x);
  return settle(layout, clampBox({ ...cur, w: wc, h }), false);
}

/** Width presets of the widget menu; the widget moves toward the start edge when it must. */
export function preset<T extends Box>(layout: readonly T[], id: string, kind: Preset): T[] {
  const cur = layout.find((b) => b.id === id);
  if (!cur) return [...layout];
  const w = PRESET_W[kind];
  const moving = clampBox({ ...cur, w, x: Math.min(cur.x, COLS - w) });
  return settle(layout, moving, false);
}

/** True when two layouts place every widget identically (order-insensitive). */
export function sameLayout(a: readonly Box[], b: readonly Box[]): boolean {
  if (a.length !== b.length) return false;
  const m = new Map(a.map((x) => [x.id, x]));
  return b.every((x) => {
    const o = m.get(x.id);
    return !!o && o.x === x.x && o.y === x.y && o.w === x.w && o.h === x.h;
  });
}

export function bottom(layout: readonly Box[]): number {
  return layout.reduce((m, b) => Math.max(m, b.y + b.h), 0);
}

// ---------------------------------------------------------------------------------------------
// Pointer geometry
// ---------------------------------------------------------------------------------------------

export type GridRect = { left: number; top: number; width: number };
export type Geometry = { cols: number; rowPx: number; gapPx: number };
export const GEOMETRY: Geometry = { cols: COLS, rowPx: ROW_PX, gapPx: GAP_PX };

/** Width of one column in px. */
export function colWidth(width: number, g: Geometry = GEOMETRY): number {
  return (width - g.gapPx * (g.cols - 1)) / g.cols;
}

/**
 * The cell under a point (page coordinates of the same origin as `rect`). In RTL the logical x is
 * measured from the right edge. Clamped into the grid (x 0–11, y ≥ 0).
 */
export function cellFromPoint(
  rect: GridRect,
  point: { x: number; y: number },
  dir: Dir,
  g: Geometry = GEOMETRY,
): { x: number; y: number } {
  const stride = colWidth(rect.width, g) + g.gapPx;
  const px = dir === 'rtl' ? rect.left + rect.width - point.x : point.x - rect.left;
  return {
    x: clamp(Math.floor(px / stride), 0, g.cols - 1),
    y: clamp(Math.floor((point.y - rect.top) / (g.rowPx + g.gapPx)), 0, MAX_Y),
  };
}

/** Columns / rows covered by a distance in px (rounded to the nearest cell; for resize handles). */
export function spanFromPx(
  px: number,
  axis: 'x' | 'y',
  width: number,
  g: Geometry = GEOMETRY,
): number {
  const stride = axis === 'x' ? colWidth(width, g) + g.gapPx : g.rowPx + g.gapPx;
  return Math.round((px + g.gapPx) / stride);
}

// ---------------------------------------------------------------------------------------------
// Keyboard (desktop): arrows move one cell, Shift + arrows resize. Left / Right are SCREEN
// directions: in RTL ArrowLeft goes toward the end edge (logical x + 1).
// ---------------------------------------------------------------------------------------------

export type ArrowKey = 'ArrowLeft' | 'ArrowRight' | 'ArrowUp' | 'ArrowDown';
export const ARROWS: readonly ArrowKey[] = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'];

/** +1 toward the end edge, −1 toward the start edge, for a horizontal arrow on screen. */
export function logicalDx(key: 'ArrowLeft' | 'ArrowRight', dir: Dir): number {
  const towardRight = key === 'ArrowRight' ? 1 : -1;
  return dir === 'rtl' ? -towardRight : towardRight;
}

/**
 * One keyboard step on widget `id`. Moving down searches the next row where the layout actually
 * changes (compaction would otherwise undo a one-row step below a neighbour). Returns the input
 * layout itself (same reference) when the step is impossible.
 */
export function keyStep<T extends Box>(
  layout: readonly T[],
  id: string,
  key: ArrowKey,
  shift: boolean,
  dir: Dir,
): readonly T[] {
  const cur = layout.find((b) => b.id === id);
  if (!cur) return layout;
  let next: T[];
  if (key === 'ArrowLeft' || key === 'ArrowRight') {
    const dx = logicalDx(key, dir);
    next = shift ? resizeTo(layout, id, cur.w + dx, cur.h) : moveTo(layout, id, cur.x + dx, cur.y);
  } else if (shift) {
    next = resizeTo(layout, id, cur.w, cur.h + (key === 'ArrowDown' ? 1 : -1));
  } else if (key === 'ArrowUp') {
    next = moveTo(layout, id, cur.x, cur.y - 1);
  } else {
    const limit = bottom(layout);
    next = [...layout];
    for (let y = cur.y + 1; y <= limit && sameLayout(next, layout); y++)
      next = moveTo(layout, id, cur.x, y);
  }
  return sameLayout(next, layout) ? layout : next;
}

// ---------------------------------------------------------------------------------------------
// Phone (< 640 px): one column, `definition.mobile` only
// ---------------------------------------------------------------------------------------------

export type MobileDef = { order: string[] | null; heights: Record<string, number> };
export type MobileSource = { widgets: readonly (Box & { type: string })[]; mobile: MobileDef };

/** `mobile.order` (unknown ids and repeats dropped) + the widgets it misses, in reading order. */
export function mobileOrder(def: MobileSource): string[] {
  const ids = new Set(def.widgets.map((w) => w.id));
  const seen = new Set<string>();
  const out: string[] = [];
  for (const id of def.mobile.order ?? [])
    if (ids.has(id) && !seen.has(id)) {
      seen.add(id);
      out.push(id);
    }
  for (const w of normalize(def.widgets)) if (!seen.has(w.id)) out.push(w.id);
  return out;
}

/** Moves `id` to position `toIndex` (clamped) of the order. */
export function moveInOrder(order: readonly string[], id: string, toIndex: number): string[] {
  const from = order.indexOf(id);
  if (from < 0) return [...order];
  const rest = order.filter((x) => x !== id);
  rest.splice(clamp(toIndex, 0, rest.length), 0, id);
  return rest;
}

/** Height on the phone: `mobile.heights[id]` or the desktop `h`. */
export function mobileHeight(def: MobileSource, id: string): number {
  return def.mobile.heights[id] ?? def.widgets.find((w) => w.id === id)?.h ?? 1;
}

const PAIRED = new Set(['value', 'gauge']);

/** Rows of the phone layout: adjacent `value` / `gauge` widgets pair up two per row. */
export function mobileRows(def: MobileSource): string[][] {
  const type = new Map(def.widgets.map((w) => [w.id, w.type]));
  const rows: string[][] = [];
  for (const id of mobileOrder(def)) {
    const last = rows[rows.length - 1];
    if (last && last.length === 1 && PAIRED.has(type.get(last[0])!) && PAIRED.has(type.get(id)!))
      last.push(id);
    else rows.push([id]);
  }
  return rows;
}

/** `mobile` with heights of removed widgets dropped and an order of existing ids only. */
export function cleanMobile(def: MobileSource): MobileDef {
  const ids = new Set(def.widgets.map((w) => w.id));
  const heights = Object.fromEntries(
    Object.entries(def.mobile.heights).filter(([k, v]) => ids.has(k) && v >= 1 && v <= MAX_H),
  );
  return { order: def.mobile.order === null ? null : mobileOrder(def), heights };
}

/**
 * One keyboard step on the phone: ArrowUp / ArrowDown move in the order, Shift + ArrowUp / Down
 * change the height. Returns the input `mobile` (same reference) when nothing changes.
 */
export function mobileKeyStep(
  def: MobileSource,
  id: string,
  key: 'ArrowUp' | 'ArrowDown',
  shift: boolean,
): MobileDef {
  const order = mobileOrder(def);
  const i = order.indexOf(id);
  if (i < 0) return def.mobile;
  const d = key === 'ArrowDown' ? 1 : -1;
  if (shift) {
    const h = clamp(mobileHeight(def, id) + d, 1, MAX_H);
    if (h === mobileHeight(def, id)) return def.mobile;
    return { ...def.mobile, heights: { ...def.mobile.heights, [id]: h } };
  }
  if (i + d < 0 || i + d >= order.length) return def.mobile;
  return { ...def.mobile, order: moveInOrder(order, id, i + d) };
}

// ---------------------------------------------------------------------------------------------
// View mode: collapsible rows
// ---------------------------------------------------------------------------------------------

/**
 * Rows covered only by collapsed widgets (blocks that render nothing). A row no widget covers is
 * not collapsed (a gap the user left stays).
 */
export function collapsedRows(layout: readonly Box[], hidden: ReadonlySet<string>): number[] {
  const out: number[] = [];
  for (let r = 0; r < bottom(layout); r++) {
    const covering = layout.filter((b) => b.y <= r && r < b.y + b.h);
    if (covering.length && covering.every((b) => hidden.has(b.id))) out.push(r);
  }
  return out;
}

/**
 * The layout of the visible widgets with the collapsed rows taken out (a zero-height row would
 * still cost its grid gap, so the rows are removed and the rows below move up).
 */
export function withoutRows<T extends Box>(layout: readonly T[], rows: readonly number[]): T[] {
  const gone = new Set(rows);
  const shift = (r: number) => rows.filter((x) => x < r).length;
  return normalize(layout)
    .filter((b) => {
      for (let r = b.y; r < b.y + b.h; r++) if (!gone.has(r)) return true;
      return false;
    })
    .map((b) => {
      let h = 0;
      for (let r = b.y; r < b.y + b.h; r++) if (!gone.has(r)) h++;
      return { ...b, y: b.y - shift(b.y), h };
    });
}

/** CSS grid placement of a box (`grid-column` / `grid-row`; logical, so it mirrors in RTL). */
export function gridArea(b: Box): { gridColumn: string; gridRow: string } {
  return { gridColumn: `${b.x + 1} / span ${b.w}`, gridRow: `${b.y + 1} / span ${b.h}` };
}
