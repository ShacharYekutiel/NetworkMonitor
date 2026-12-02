// [dash-D1] D1-F3: the pure grid library (architecture § IT.2.6).
import { describe, expect, it } from 'vitest';
import {
  bottom,
  cellFromPoint,
  clampBox,
  cleanMobile,
  colWidth,
  collapsedRows,
  compactUp,
  gridArea,
  keyStep,
  logicalDx,
  mobileHeight,
  mobileKeyStep,
  mobileOrder,
  mobileRows,
  moveInOrder,
  moveTo,
  normalize,
  overlaps,
  preset,
  resizeTo,
  sameLayout,
  spanFromPx,
  withoutRows,
  COLS,
  MAX_H,
  type ArrowKey,
  type Box,
  type MobileSource,
} from './dashGrid';

const b = (id: string, x: number, y: number, w: number, h: number): Box => ({ id, x, y, w, h });
/** Positions as a compact map for readable assertions. */
const pos = (l: readonly Box[]) =>
  Object.fromEntries(normalize(l).map((x) => [x.id, [x.x, x.y, x.w, x.h]]));

function noOverlap(l: readonly Box[]): boolean {
  for (const a of l) for (const c of l) if (overlaps(a, c)) return false;
  return true;
}
function inGrid(l: readonly Box[]): boolean {
  return l.every(
    (x) => x.x >= 0 && x.w >= 1 && x.x + x.w <= COLS && x.y >= 0 && x.h >= 1 && x.h <= MAX_H,
  );
}

describe('normalize / overlaps / clampBox / sameLayout / bottom', () => {
  it('sorts by row, then column, then id; never mutates', () => {
    const l = [b('c', 6, 0, 6, 1), b('a', 0, 1, 1, 1), b('b', 0, 0, 6, 1), b('d', 0, 1, 1, 1)];
    expect(normalize(l).map((x) => x.id)).toEqual(['b', 'c', 'a', 'd']);
    expect(normalize([b('z', 0, 0, 1, 1), b('y', 0, 0, 1, 1)]).map((x) => x.id)).toEqual([
      'y',
      'z',
    ]);
    expect(l[0].id).toBe('c');
  });

  it('detects intersection of half-open boxes; a box never overlaps itself', () => {
    expect(overlaps(b('a', 0, 0, 2, 2), b('b', 1, 1, 2, 2))).toBe(true);
    expect(overlaps(b('a', 0, 0, 2, 2), b('b', 2, 0, 2, 2))).toBe(false); // touching sides
    expect(overlaps(b('a', 0, 0, 2, 2), b('b', 0, 2, 2, 2))).toBe(false); // touching rows
    expect(overlaps(b('a', 3, 0, 2, 2), b('b', 0, 0, 2, 2))).toBe(false);
    expect(overlaps(b('a', 0, 3, 2, 2), b('b', 0, 0, 2, 2))).toBe(false);
    expect(overlaps(b('a', 0, 0, 2, 2), b('a', 0, 0, 2, 2))).toBe(false);
  });

  it('clamps into the grid', () => {
    expect(clampBox(b('a', 11, -3, 4, 60))).toEqual(b('a', 8, 0, 4, 48));
    expect(clampBox(b('a', -2, 2.4, 0, 0))).toEqual(b('a', 0, 2, 1, 1));
    expect(clampBox(b('a', 0, 20000, 13, 1))).toEqual(b('a', 0, 9999, 12, 1));
  });

  it('compares layouts by position', () => {
    expect(sameLayout([b('a', 0, 0, 1, 1)], [b('a', 0, 0, 1, 1)])).toBe(true);
    expect(sameLayout([b('a', 0, 0, 1, 1)], [b('a', 0, 1, 1, 1)])).toBe(false);
    expect(sameLayout([b('a', 0, 0, 1, 1)], [b('b', 0, 0, 1, 1)])).toBe(false);
    expect(sameLayout([b('a', 0, 0, 1, 1)], [])).toBe(false);
    expect(bottom([])).toBe(0);
    expect(bottom([b('a', 0, 2, 1, 3), b('b', 0, 0, 1, 1)])).toBe(5);
  });
});

describe('compactUp', () => {
  it('moves widgets up while nothing is in the way', () => {
    const l = [b('a', 0, 3, 6, 2), b('b', 6, 5, 6, 1), b('c', 0, 9, 12, 1)];
    expect(pos(compactUp(l))).toEqual({ a: [0, 0, 6, 2], b: [6, 0, 6, 1], c: [0, 2, 12, 1] });
  });

  it('resolves overlapping input by pushing the later widget below', () => {
    const out = compactUp([b('a', 0, 0, 4, 2), b('b', 2, 1, 4, 2)]);
    expect(pos(out)).toEqual({ a: [0, 0, 4, 2], b: [2, 2, 4, 2] });
    expect(noOverlap(out)).toBe(true);
  });
});

describe('moveTo', () => {
  const base = [b('a', 0, 0, 6, 2), b('b', 6, 0, 6, 2), b('c', 0, 2, 12, 2)];

  it('places the widget and pushes the overlapped ones down by the minimum rows', () => {
    const out = moveTo(base, 'c', 0, 0);
    expect(pos(out)).toEqual({ c: [0, 0, 12, 2], a: [0, 2, 6, 2], b: [6, 2, 6, 2] });
  });

  it('cascades the push', () => {
    const l = [b('a', 0, 0, 12, 1), b('b', 0, 1, 12, 1), b('c', 0, 2, 12, 1), b('d', 4, 3, 2, 1)];
    expect(pos(moveTo(l, 'd', 4, 0))).toEqual({
      d: [4, 0, 2, 1],
      a: [0, 1, 12, 1],
      b: [0, 2, 12, 1],
      c: [0, 3, 12, 1],
    });
  });

  it('swaps with the widget below once the target reaches its top', () => {
    const l = [b('a', 0, 0, 12, 2), b('b', 0, 2, 12, 2)];
    expect(pos(moveTo(l, 'a', 0, 1))).toEqual(pos(l)); // one row: compaction undoes it
    expect(pos(moveTo(l, 'a', 0, 2))).toEqual({ b: [0, 0, 12, 2], a: [0, 2, 12, 2] });
  });

  it('does not swap when there is no room above (pushed instead)', () => {
    const l = [b('top', 0, 0, 12, 1), b('a', 0, 1, 6, 1), b('b', 0, 2, 6, 3)];
    // a moves down onto b: above would be y = 2 − 3 < 0 → b pushed below a
    expect(pos(moveTo(l, 'a', 0, 2))).toEqual({
      top: [0, 0, 12, 1],
      a: [0, 1, 6, 1],
      b: [0, 2, 6, 3],
    });
    const l2 = [b('a', 0, 0, 6, 1), b('x', 0, 1, 12, 1), b('b', 0, 2, 6, 1)];
    // the room above b (row 1) is taken by x, which is placed first → pushed
    const out = moveTo(l2, 'a', 0, 2);
    expect(noOverlap(out)).toBe(true);
    expect(pos(out).a[1]).toBeLessThan(pos(out).b[1]);
  });

  it('moving sideways onto a neighbour pushes it below', () => {
    const out = moveTo([b('a', 0, 0, 4, 2), b('b', 4, 0, 4, 2)], 'a', 2, 0);
    expect(pos(out)).toEqual({ a: [2, 0, 4, 2], b: [4, 2, 4, 2] });
  });

  it('clamps the target into the grid and ignores an unknown id', () => {
    expect(pos(moveTo(base, 'a', 20, -5)).a).toEqual([6, 0, 6, 2]);
    const same = moveTo(base, 'nope', 0, 0);
    expect(same).toEqual(base);
    expect(same).not.toBe(base);
  });

  it('never mutates the input (the drag preview is not cumulative)', () => {
    const copy = JSON.parse(JSON.stringify(base));
    moveTo(base, 'c', 0, 0);
    moveTo(base, 'a', 6, 4);
    expect(base).toEqual(copy);
  });
});

describe('resizeTo / preset', () => {
  const base = [b('a', 0, 0, 6, 2), b('b', 6, 0, 6, 2), b('c', 0, 2, 12, 2)];

  it('clamps x + w ≤ 12 and 1 ≤ h ≤ 48, pushes and compacts', () => {
    expect(pos(resizeTo(base, 'a', 8, 3))).toEqual({
      a: [0, 0, 8, 3],
      b: [6, 3, 6, 2],
      c: [0, 5, 12, 2],
    });
    expect(pos(resizeTo(base, 'b', 99, 0)).b).toEqual([6, 0, 6, 1]);
    expect(pos(resizeTo(base, 'b', 0, 99)).b).toEqual([6, 0, 1, 48]);
    expect(resizeTo(base, 'nope', 1, 1)).toEqual(base);
  });

  it('shrinking lets the widgets below move up', () => {
    // c is still held down by b
    expect(pos(resizeTo(base, 'a', 6, 1))).toEqual({ ...pos(base), a: [0, 0, 6, 1] });
    const l = [b('a', 0, 0, 12, 4), b('c', 0, 4, 12, 1)];
    expect(pos(resizeTo(l, 'a', 12, 1)).c).toEqual([0, 1, 12, 1]);
  });

  it('presets set the width and move toward the start edge when needed', () => {
    expect(pos(preset(base, 'b', 'full'))).toEqual({
      // the resized widget keeps its row; the one it now covers moves down
      b: [0, 0, 12, 2],
      a: [0, 2, 6, 2],
      c: [0, 4, 12, 2],
    });
    expect(pos(preset(base, 'b', 'third')).b).toEqual([6, 0, 4, 2]);
    expect(pos(preset(base, 'b', 'quarter')).b).toEqual([6, 0, 3, 2]);
    expect(pos(preset(base, 'c', 'half')).c).toEqual([0, 2, 6, 2]);
    expect(preset(base, 'nope', 'half')).toEqual(base);
  });
});

describe('cellFromPoint / colWidth / spanFromPx', () => {
  // 12 columns of 64 px with 16 px gaps: width = 12·64 + 11·16 = 944; stride 80 px
  const rect = { left: 100, top: 50, width: 944 };

  it('LTR measures x from the left edge', () => {
    expect(colWidth(944)).toBe(64);
    expect(cellFromPoint(rect, { x: 101, y: 51 }, 'ltr')).toEqual({ x: 0, y: 0 });
    expect(cellFromPoint(rect, { x: 100 + 80 * 3 + 10, y: 50 + 64 * 2 + 5 }, 'ltr')).toEqual({
      x: 3,
      y: 2,
    });
  });

  it('RTL measures the logical x from the right edge (mirrored)', () => {
    expect(cellFromPoint(rect, { x: 100 + 944 - 1, y: 51 }, 'rtl')).toEqual({ x: 0, y: 0 });
    expect(cellFromPoint(rect, { x: 101, y: 51 }, 'rtl')).toEqual({ x: 11, y: 0 });
    const ltr = cellFromPoint(rect, { x: 100 + 80 * 3 + 10, y: 60 }, 'ltr');
    const rtl = cellFromPoint(rect, { x: 100 + 944 - (80 * 3 + 10), y: 60 }, 'rtl');
    expect(rtl).toEqual(ltr);
  });

  it('clamps points outside the grid', () => {
    expect(cellFromPoint(rect, { x: 0, y: 0 }, 'ltr')).toEqual({ x: 0, y: 0 });
    expect(cellFromPoint(rect, { x: 5000, y: 40 }, 'ltr')).toEqual({ x: 11, y: 0 });
    expect(cellFromPoint(rect, { x: 5000, y: 40 }, 'rtl')).toEqual({ x: 0, y: 0 });
  });

  it('converts a resize distance to cells (rounded)', () => {
    expect(spanFromPx(64, 'x', 944)).toBe(1);
    expect(spanFromPx(64 * 3 + 16 * 2, 'x', 944)).toBe(3);
    expect(spanFromPx(48, 'y', 944)).toBe(1);
    expect(spanFromPx(48 * 2 + 16 + 20, 'y', 944)).toBe(2);
    expect(spanFromPx(48 * 2 + 16 + 40, 'y', 944)).toBe(3);
  });
});

describe('keyboard steps', () => {
  const l = [b('a', 0, 0, 6, 2), b('b', 6, 0, 6, 2), b('c', 0, 2, 12, 2)];

  it('Left / Right follow the screen: in RTL ArrowLeft increases the logical x', () => {
    expect(logicalDx('ArrowRight', 'ltr')).toBe(1);
    expect(logicalDx('ArrowLeft', 'ltr')).toBe(-1);
    expect(logicalDx('ArrowLeft', 'rtl')).toBe(1);
    expect(logicalDx('ArrowRight', 'rtl')).toBe(-1);
    const s = [b('a', 2, 0, 2, 1)];
    expect(pos(keyStep(s, 'a', 'ArrowRight', false, 'ltr')).a).toEqual([3, 0, 2, 1]);
    expect(pos(keyStep(s, 'a', 'ArrowLeft', false, 'rtl')).a).toEqual([3, 0, 2, 1]);
    expect(pos(keyStep(s, 'a', 'ArrowLeft', false, 'ltr')).a).toEqual([1, 0, 2, 1]);
  });

  it('Shift + Left / Right resize toward the end / start edge on screen', () => {
    const s = [b('a', 2, 0, 2, 1)];
    expect(pos(keyStep(s, 'a', 'ArrowRight', true, 'ltr')).a).toEqual([2, 0, 3, 1]);
    expect(pos(keyStep(s, 'a', 'ArrowLeft', true, 'rtl')).a).toEqual([2, 0, 3, 1]);
    expect(pos(keyStep(s, 'a', 'ArrowLeft', true, 'ltr')).a).toEqual([2, 0, 1, 1]);
  });

  it('Shift + Up / Down change the height', () => {
    expect(pos(keyStep(l, 'a', 'ArrowDown', true, 'ltr')).a).toEqual([0, 0, 6, 3]);
    const out = keyStep(l, 'c', 'ArrowUp', true, 'ltr');
    expect(pos(out).c).toEqual([0, 2, 12, 1]);
  });

  it('Up moves up (swapping), Down moves to the next row where the layout changes', () => {
    expect(pos(keyStep(l, 'c', 'ArrowUp', false, 'ltr'))).toEqual({
      c: [0, 0, 12, 2],
      a: [0, 2, 6, 2],
      b: [6, 2, 6, 2],
    });
    expect(pos(keyStep(l, 'a', 'ArrowDown', false, 'ltr'))).toEqual({
      b: [6, 0, 6, 2],
      c: [0, 2, 12, 2],
      a: [0, 4, 6, 2],
    });
  });

  it('returns the same reference when the step is impossible', () => {
    const edge = [b('a', 0, 0, 12, 1)];
    expect(keyStep(edge, 'a', 'ArrowLeft', false, 'ltr')).toBe(edge);
    expect(keyStep(edge, 'a', 'ArrowUp', false, 'ltr')).toBe(edge);
    expect(keyStep(edge, 'a', 'ArrowDown', false, 'ltr')).toBe(edge); // nothing below
    expect(keyStep(edge, 'a', 'ArrowRight', true, 'ltr')).toBe(edge); // already 12 wide
    expect(keyStep(edge, 'a', 'ArrowUp', true, 'ltr')).toBe(edge); // already 1 high
    expect(keyStep(edge, 'nope', 'ArrowUp', false, 'ltr')).toBe(edge);
  });
});

describe('phone: mobile order, heights, rows', () => {
  const w = (id: string, type: string, x: number, y: number, h = 2) => ({
    id,
    type,
    x,
    y,
    w: 6,
    h,
  });
  const def = (order: string[] | null, heights: Record<string, number> = {}): MobileSource => ({
    widgets: [
      w('t', 'text', 0, 0),
      w('v1', 'value', 6, 0),
      w('v2', 'gauge', 0, 2),
      w('g', 'value', 6, 2),
      w('c', 'chart', 0, 4, 4),
    ],
    mobile: { order, heights },
  });

  it('null order = reading order', () => {
    expect(mobileOrder(def(null))).toEqual(['t', 'v1', 'v2', 'g', 'c']);
  });

  it('unknown ids and repeats are dropped; missing widgets are appended in reading order', () => {
    expect(mobileOrder(def(['c', 'zz', 'v2', 'c']))).toEqual(['c', 'v2', 't', 'v1', 'g']);
  });

  it('moveInOrder moves and clamps', () => {
    expect(moveInOrder(['a', 'b', 'c'], 'a', 2)).toEqual(['b', 'c', 'a']);
    expect(moveInOrder(['a', 'b', 'c'], 'c', 0)).toEqual(['c', 'a', 'b']);
    expect(moveInOrder(['a', 'b', 'c'], 'b', 99)).toEqual(['a', 'c', 'b']);
    expect(moveInOrder(['a', 'b', 'c'], 'b', -4)).toEqual(['b', 'a', 'c']);
    expect(moveInOrder(['a'], 'x', 0)).toEqual(['a']);
  });

  it('heights override h on the phone only', () => {
    expect(mobileHeight(def(null, { c: 9 }), 'c')).toBe(9);
    expect(mobileHeight(def(null), 'c')).toBe(4);
    expect(mobileHeight(def(null), 'missing')).toBe(1);
  });

  it('adjacent value / gauge widgets pair up two per row', () => {
    expect(mobileRows(def(null))).toEqual([['t'], ['v1', 'v2'], ['g'], ['c']]);
    expect(mobileRows(def(['v1', 'g', 'v2', 't', 'c']))).toEqual([
      ['v1', 'g'],
      ['v2'],
      ['t'],
      ['c'],
    ]);
  });

  it('cleanMobile drops heights and order entries of removed widgets', () => {
    expect(cleanMobile(def(['c', 'gone'], { c: 3, gone: 2, t: 0 }))).toEqual({
      order: ['c', 't', 'v1', 'v2', 'g'],
      heights: { c: 3 },
    });
    expect(cleanMobile(def(null, { t: 49 }))).toEqual({ order: null, heights: {} });
  });

  it('keyboard on the phone: arrows move in the order, Shift changes the height', () => {
    const d = def(null);
    expect(mobileKeyStep(d, 'v1', 'ArrowUp', false).order).toEqual(['v1', 't', 'v2', 'g', 'c']);
    expect(mobileKeyStep(d, 'v1', 'ArrowDown', false).order).toEqual(['t', 'v2', 'v1', 'g', 'c']);
    expect(mobileKeyStep(d, 't', 'ArrowUp', false)).toBe(d.mobile);
    expect(mobileKeyStep(d, 'c', 'ArrowDown', false)).toBe(d.mobile);
    expect(mobileKeyStep(d, 'c', 'ArrowDown', true).heights).toEqual({ c: 5 });
    expect(mobileKeyStep(def(null, { t: 1 }), 't', 'ArrowUp', true).heights).toEqual({ t: 1 });
    expect(mobileKeyStep(def(null, { t: 1 }), 't', 'ArrowUp', true)).toEqual({
      order: null,
      heights: { t: 1 },
    });
    const d1 = def(null, { t: 1 });
    expect(mobileKeyStep(d1, 't', 'ArrowUp', true)).toBe(d1.mobile);
    expect(mobileKeyStep(d, 'nope', 'ArrowUp', false)).toBe(d.mobile);
  });

  it('desktop editing never touches mobile, phone editing never touches x / y / w / h', () => {
    const d = def(null);
    const before = JSON.stringify(d.widgets);
    mobileKeyStep(d, 'v1', 'ArrowDown', false);
    mobileKeyStep(d, 'v1', 'ArrowDown', true);
    expect(JSON.stringify(d.widgets)).toBe(before);
    const moved = moveTo(d.widgets, 'c', 0, 0);
    expect(moved.every((x) => 'type' in x)).toBe(true);
    expect(d.mobile).toEqual({ order: null, heights: {} });
  });
});

describe('view mode: collapsed rows', () => {
  // the Overview's arrangement (data-model § Built-in blocks)
  const overview = [
    b('home_header', 0, 0, 12, 3),
    b('home_map', 0, 3, 12, 8),
    b('quick_actions', 0, 11, 12, 2),
    b('status_counts', 0, 13, 12, 2),
    b('maintenance_banner', 0, 15, 12, 1),
    b('ai_incidents', 0, 16, 12, 1),
    b('problems', 0, 17, 6, 6),
    b('acknowledged', 0, 23, 6, 3),
    b('unreachable', 0, 26, 6, 3),
    b('screens_nav', 6, 17, 6, 12),
    b('recent_events', 0, 29, 12, 6),
  ];

  it('rows covered only by hidden widgets collapse; rows shared with a visible one do not', () => {
    const hidden = new Set(['home_map', 'maintenance_banner', 'acknowledged']);
    expect(collapsedRows(overview, hidden)).toEqual([3, 4, 5, 6, 7, 8, 9, 10, 15]);
    expect(collapsedRows(overview, new Set())).toEqual([]);
    // a row nobody covers stays
    expect(collapsedRows([b('a', 0, 2, 1, 1)], new Set(['zz']))).toEqual([]);
  });

  it('removes the collapsed rows and moves the rows below up', () => {
    const hidden = new Set(['home_map', 'maintenance_banner']);
    const rows = collapsedRows(overview, hidden);
    const out = withoutRows(
      overview.filter((x) => !hidden.has(x.id)),
      rows,
    );
    expect(pos(out).quick_actions).toEqual([0, 3, 12, 2]);
    expect(pos(out).ai_incidents).toEqual([0, 7, 12, 1]);
    expect(pos(out).screens_nav).toEqual([6, 8, 6, 12]);
    // a hidden widget passed in anyway: fully collapsed → dropped; partly → shortened
    expect(withoutRows([b('a', 0, 0, 1, 2)], [0, 1])).toEqual([]);
    expect(withoutRows([b('a', 0, 0, 1, 3)], [1])).toEqual([b('a', 0, 0, 1, 2)]);
  });

  it('gridArea is logical (CSS grid mirrors it in RTL)', () => {
    expect(gridArea(b('a', 0, 3, 4, 2))).toEqual({
      gridColumn: '1 / span 4',
      gridRow: '4 / span 2',
    });
  });
});

describe('property: any sequence of operations keeps the layout valid', () => {
  // small deterministic PRNG (mulberry32)
  function rng(seed: number) {
    let a = seed;
    return () => {
      a |= 0;
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  const KEYS: ArrowKey[] = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'];

  it('no overlap and everything inside the grid after 1000 random sequences (fixed seeds)', () => {
    for (let seed = 1; seed <= 1000; seed++) {
      const r = rng(seed);
      const int = (n: number) => Math.floor(r() * n);
      // random (possibly overlapping) start, made valid by compactUp
      let l: Box[] = compactUp(
        Array.from({ length: 1 + int(10) }, (_, i) =>
          clampBox(b(`w${i}`, int(12), int(20), 1 + int(12), 1 + int(6))),
        ),
      );
      expect(noOverlap(l) && inGrid(l)).toBe(true);
      for (let step = 0; step < 25; step++) {
        const id = l[int(l.length)].id;
        const op = int(5);
        if (op === 0) l = moveTo(l, id, int(16) - 2, int(30) - 2);
        else if (op === 1) l = resizeTo(l, id, int(14), int(10));
        else if (op === 2)
          l = preset(l, id, (['full', 'half', 'third', 'quarter'] as const)[int(4)]);
        else if (op === 3)
          l = [...keyStep(l, id, KEYS[int(4)], r() < 0.5, r() < 0.5 ? 'rtl' : 'ltr')];
        else l = compactUp(l);
        if (!noOverlap(l) || !inGrid(l))
          throw new Error(`seed ${seed} step ${step}: ${JSON.stringify(l)}`);
      }
    }
  });

  it('moveTo / resizeTo keep every widget (none lost or duplicated)', () => {
    const r = rng(7);
    let l: Box[] = compactUp(
      Array.from({ length: 8 }, (_, i) => b(`w${i}`, (i * 3) % 12, i, 3, 2)),
    );
    for (let i = 0; i < 200; i++) {
      const id = `w${Math.floor(r() * 8)}`;
      l =
        r() < 0.5
          ? moveTo(l, id, Math.floor(r() * 12), Math.floor(r() * 20))
          : resizeTo(l, id, 1 + Math.floor(r() * 12), 1 + Math.floor(r() * 5));
      expect(l.map((x) => x.id).sort()).toEqual(
        Array.from({ length: 8 }, (_, k) => `w${k}`).sort(),
      );
    }
  });
});
