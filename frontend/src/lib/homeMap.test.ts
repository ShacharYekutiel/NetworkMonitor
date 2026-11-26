import { describe, expect, it } from 'vitest';
import type { OverviewMapNode } from '../api/premium';
import {
  edgePath,
  elapsed,
  labelWidths,
  layoutMap,
  MAP_CAPTION_MAX,
  MAP_FIT_BELOW,
  MAP_LABEL,
  MAP_LABEL_GAP,
  MAP_LABEL_HALF,
  MAP_NAME_MAX,
  MAP_TILE,
  mapFit,
  mapIcon,
} from './homeMap';

const node = (
  id: string,
  parent: string | null,
  extra: Partial<OverviewMapNode> = {},
): OverviewMapNode => ({
  id,
  kind: 'group',
  role: 'group',
  name: id,
  subtitle: '',
  status: 'up',
  problem: null,
  counts: { devices: 0, sensors: 0, down: 0, warning: 0, unreachable: 0 },
  ref: null,
  parent_id: parent,
  ...extra,
});

describe('home map layout', () => {
  it('stacks a chain and spreads the leaves in one row under it', () => {
    const nodes = [
      node('internet', null, { kind: 'internet', role: 'internet' }),
      node('d1', 'internet', { kind: 'device', role: 'firewall' }),
      node('d2', 'd1', { kind: 'device', role: 'core' }),
      node('g1', 'd2'),
      node('g2', 'd2'),
      node('g3', 'd2'),
    ];
    const l = layoutMap(nodes, [{ from: 'd2', to: 'g2', status: 'down' }], { minWidth: 900 });
    const at = Object.fromEntries(l.nodes.map((p) => [p.node.id, p]));
    expect(at.internet.x).toBe(at.d1.x);
    expect(at.d1.x).toBe(at.d2.x);
    expect(at.d2.x).toBe(at.g2.x); // centred over its children
    expect(at.g1.y).toBe(at.g3.y);
    expect(at.g1.y).toBeGreaterThan(at.d2.y);
    expect(at.g1.x).toBeLessThan(at.g2.x);
    expect(l.width).toBe(900);
    expect(l.edges).toHaveLength(5);
    // the broken link is drawn first, the healthy ones over it
    expect(l.edges[0]).toMatchObject({ status: 'down' });
  });

  it('grows wider than the hero with many leaves, and survives cycles and orphans', () => {
    const leaves = Array.from({ length: 20 }, (_, i) => node(`g${i}`, 'root'));
    const l = layoutMap([node('root', null), ...leaves], [], { minWidth: 600, colWidth: 100 });
    expect(l.width).toBe(2000);
    const cyc = layoutMap([node('a', 'b'), node('b', 'a'), node('c', 'missing')], [], {
      minWidth: 300,
    });
    expect(cyc.nodes).toHaveLength(3);
  });

  it('draws straight lines for a chain and rounded buses otherwise', () => {
    expect(edgePath({ x: 10, y: 0 }, { x: 10, y: 200 })).toMatch(/^M10 \S+V\S+$/);
    expect(edgePath({ x: 10, y: 0 }, { x: 110, y: 200 })).toContain('Q');
  });

  it('starts a link below the whole label block of its parent (name + caption)', () => {
    const start = (d: string) => Number(/^M\S+ (\S+)V/.exec(d)![1]);
    for (const b of [
      { x: 10, y: 160 },
      { x: 140, y: 160 },
    ])
      expect(start(edgePath({ x: 10, y: 0 }, b))).toBeGreaterThan(MAP_TILE / 2 + MAP_LABEL);
    // the bus of a row of children still sits between the parent's caption and the child tiles
    const l = layoutMap([node('r', null), node('a', 'r'), node('b', 'r')], [], { minWidth: 400 });
    for (const e of l.edges) {
      const ys = [...e.d.matchAll(/[MVQ ]-?[\d.]+ (-?[\d.]+)/g)].map((m) => Number(m[1]));
      expect(Math.min(...ys)).toBeGreaterThan(e.from.y + MAP_TILE / 2 + MAP_LABEL);
    }
  });

  it('picks icons by role and by group name', () => {
    expect(mapIcon(node('internet', null, { kind: 'internet', role: 'internet' }))).toBe(
      'internet',
    );
    expect(mapIcon(node('d', null, { kind: 'device', role: 'firewall' }))).toBe('firewall');
    expect(mapIcon(node('g', null, { name: 'Wi-Fi' }))).toBe('wifi');
    expect(mapIcon(node('g', null, { name: 'סניפים' }))).toBe('branch');
    expect(mapIcon(node('g', null, { name: 'Default' }))).toBe('group');
  });

  it('formats the time in a state as a clock', () => {
    const now = Date.parse('2026-11-16T12:00:00Z');
    expect(elapsed('2026-11-16T11:55:58Z', now)).toEqual({ clock: '4:02' });
    expect(elapsed('2026-11-16T10:56:49Z', now)).toEqual({ clock: '1:03:11' });
    expect(elapsed('2026-11-10T12:00:00Z', now)).toEqual({ days: 6 });
    expect(elapsed(null, now)).toBeNull();
  });
});

describe('[1.6.0] home map fits a phone-width hero', () => {
  const chain = [
    node('internet', null, { kind: 'internet', role: 'internet' }),
    node('g1', 'internet'),
  ];
  const wide = [
    node('internet', null, { kind: 'internet', role: 'internet' }),
    ...['a', 'b', 'c', 'd', 'e'].map((id) => node(id, 'internet')),
  ];

  it('a single chain laid out at the hero width needs no scaling (264 / 294 px heroes)', () => {
    for (const w of [264, 294]) {
      const l = layoutMap(chain, [], { minWidth: w });
      expect(l.width).toBe(w);
      expect(mapFit(l, w).scale).toBe(1);
    }
  });

  it('a wider map is scaled so the layout and its outer labels fit exactly', () => {
    const w = 264;
    const l = layoutMap(wide, [], { minWidth: w });
    const { scale, span } = mapFit(l, w);
    expect(l.width).toBe(5 * 132);
    expect(span).toBe(l.width + 2 * (MAP_LABEL_HALF - 66)); // first leaf at 66: its label hangs out
    expect(scale).toBeCloseTo(w / span, 6);
    expect(span * scale).toBeLessThanOrEqual(w + 1e-9);
  });

  it('from MAP_FIT_BELOW up (desktop) and before the width is known: unchanged (scale 1)', () => {
    const l = layoutMap(wide, [], { minWidth: 320 });
    expect(mapFit(l, MAP_FIT_BELOW).scale).toBe(1);
    expect(mapFit(l, 1000).scale).toBe(1);
    expect(mapFit(l, 0).scale).toBe(1);
  });
});

describe('[1.6.0] label widths: adjacent labels never overlap', () => {
  const overlaps = (l: ReturnType<typeof layoutMap>, w: Map<string, number>) => {
    const bad: string[] = [];
    for (const a of l.nodes)
      for (const b of l.nodes) {
        if (a === b || a.y !== b.y) continue;
        const half = (p: typeof a) => w.get(p.node.id)! / 2;
        if (Math.abs(a.x - b.x) < half(a) + half(b) + MAP_LABEL_GAP - 0.01)
          bad.push(`${a.node.id}/${b.node.id}`);
      }
    return bad;
  };

  it('narrows the labels of a full row (132 px slots) and keeps them apart', () => {
    const leaves = Array.from({ length: 12 }, (_, i) => node(`g${i}`, 'root'));
    const l = layoutMap([node('root', null), ...leaves], [], { minWidth: 1040 });
    const w = labelWidths(l.nodes);
    expect(w.get('g0')).toBe(132 - MAP_LABEL_GAP);
    expect(Math.min(MAP_NAME_MAX, w.get('g0')!)).toBeLessThan(MAP_NAME_MAX);
    expect(overlaps(l, w)).toEqual([]);
    // a node alone in its row keeps the full width
    expect(w.get('root')).toBe(MAP_CAPTION_MAX);
  });

  it('keeps the full width where there is room, and on phones (scaled layouts) too', () => {
    const three = layoutMap([node('r', null), node('a', 'r'), node('b', 'r'), node('c', 'r')], [], {
      minWidth: 1040,
    });
    const w3 = labelWidths(three.nodes);
    expect(w3.get('a')).toBe(MAP_CAPTION_MAX);
    expect(overlaps(three, w3)).toEqual([]);
    const phone = layoutMap(
      Array.from({ length: 5 }, (_, i) => node(`p${i}`, null)),
      [],
      { minWidth: 300 },
    );
    const wp = labelWidths(phone.nodes);
    expect(overlaps(phone, wp)).toEqual([]);
    expect(Math.max(...wp.values())).toBeLessThanOrEqual(132);
  });

  it('separates rows: deeper rows and uneven trees are measured per row', () => {
    const nodes = [
      node('r', null),
      node('a', 'r'),
      node('b', 'r'),
      ...Array.from({ length: 6 }, (_, i) => node(`a${i}`, 'a')),
      node('b0', 'b'),
    ];
    const l = layoutMap(nodes, [], { minWidth: 600 });
    const w = labelWidths(l.nodes);
    expect(overlaps(l, w)).toEqual([]);
    expect(w.get('r')).toBe(MAP_CAPTION_MAX);
    for (const v of w.values()) expect(v).toBeGreaterThanOrEqual(MAP_TILE);
  });
});
