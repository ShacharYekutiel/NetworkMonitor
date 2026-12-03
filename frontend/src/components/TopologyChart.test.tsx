// [net-next] Loading and viewing the topology map never sends PUT /api/topology/layout; only a real
// drag (admin) saves. ECharts is replaced by a fake that records handlers and serves the node layout.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import { useState } from 'react';
import '../i18n';
import type { LayoutPosition, TopologyGraph } from '../api/types';

type Handler = (p: unknown) => void;
type Fake = {
  handlers: Record<string, Handler[]>;
  layout: [number, number][];
  /** set by a test: the position ECharts reports for node i after a drag */
  moved: Record<number, [number, number]>;
};
let fake: Fake;

vi.mock('../lib/echarts', async (orig) => {
  const real = await orig<typeof import('../lib/echarts')>();
  return {
    ...real,
    initChart: () => {
      let option: { series?: { zoom?: number; data?: { x?: number; y?: number }[] }[] } = {};
      return {
        on: (ev: string, fn: Handler) => (fake.handlers[ev] ??= []).push(fn),
        getZr: () => ({ on: () => undefined }),
        setOption: (o: typeof option) => {
          if (o.series) {
            option = o;
            fake.layout = (o.series[0].data ?? []).map((d) => [d.x ?? 0, d.y ?? 0]);
          }
        },
        getOption: () => ({ series: [{ zoom: option.series?.[0]?.zoom ?? 1 }] }),
        getWidth: () => 1000,
        getHeight: () => 700,
        resize: () => undefined,
        dispose: () => undefined,
        convertToPixel: (_: unknown, p: [number, number]) => p,
        getModel: () => ({
          getSeriesByIndex: () => ({
            getData: () => ({
              count: () => fake.layout.length,
              getItemLayout: (i: number) => fake.moved[i] ?? fake.layout[i],
            }),
          }),
        }),
      };
    },
  };
});

const { TopologyChart } = await import('./TopologyChart');

const dev = (id: number, x: number | null = null, y: number | null = null) => ({
  key: `d:${id}`,
  kind: 'device' as const,
  device_id: id,
  name: `sw-${id}`,
  host: `10.0.0.${id}`,
  group_id: 1,
  status: 'up' as const,
  in_maintenance: false,
  device_class: null,
  x,
  y,
  in_filter: true,
});
// one node already placed (stored), two never placed: the map gives them a default position
const graph = (): TopologyGraph => ({
  nodes: [dev(1, 100, 50), dev(2), dev(3)],
  links: [],
  last_refresh: null,
  refresh_running: false,
});

function Harness({
  g,
  canSave,
  onSave,
}: {
  g: TopologyGraph;
  canSave: boolean;
  onSave: (p: LayoutPosition[]) => void;
}) {
  const [positions, setPositions] = useState<Record<string, [number, number]>>({});
  return (
    <TopologyChart
      graph={g}
      dark={false}
      showTraffic={false}
      canSave={canSave}
      positions={positions}
      onPositions={setPositions}
      onSave={onSave}
      onNodeClick={() => undefined}
      onLinkClick={() => undefined}
      onBackgroundClick={() => undefined}
      resetToken={0}
    />
  );
}

const fire = (ev: string, p: unknown) => act(() => fake.handlers[ev]?.forEach((h) => h(p)));
const nodeEvent = (i: number, x: number, y: number) => ({
  dataType: 'node',
  dataIndex: i,
  event: { offsetX: x, offsetY: y },
});

beforeEach(() => {
  fake = { handlers: {}, layout: [], moved: {} };
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
    },
  );
});
afterEach(() => vi.unstubAllGlobals());

describe('TopologyChart: no layout save without a user change', () => {
  it('loading, live updates and re-renders never save (admin)', async () => {
    const onSave = vi.fn();
    const r = render(<Harness g={graph()} canSave onSave={onSave} />);
    // the default arrangement is shown: every node has a position
    expect(fake.layout).toHaveLength(3);
    expect(fake.layout.every(([x, y]) => Number.isFinite(x) && Number.isFinite(y))).toBe(true);
    // a live update (new graph object, same nodes) and a re-render
    r.rerender(<Harness g={graph()} canSave onSave={onSave} />);
    r.rerender(<Harness g={graph()} canSave onSave={onSave} />);
    await act(() => new Promise((res) => setTimeout(res, 20)));
    expect(onSave).not.toHaveBeenCalled();
  });

  it('a click on a node (no movement) does not save', () => {
    const onSave = vi.fn();
    render(<Harness g={graph()} canSave onSave={onSave} />);
    fire('mousedown', nodeEvent(1, 200, 200));
    fire('mouseup', nodeEvent(1, 201, 201));
    expect(onSave).not.toHaveBeenCalled();
  });

  it('a drag saves the dropped node and the default positions shown with it', () => {
    const onSave = vi.fn();
    render(<Harness g={graph()} canSave onSave={onSave} />);
    const shown = fake.layout.map((p) => [...p]);
    fire('mousedown', nodeEvent(1, 200, 200));
    fake.moved[1] = [shown[1][0] + 40, shown[1][1] + 60];
    fire('mouseup', nodeEvent(1, 240, 260));
    expect(onSave).toHaveBeenCalledTimes(1);
    const body = onSave.mock.calls[0][0] as LayoutPosition[];
    const byNode = Object.fromEntries(body.map((p) => [p.node, [p.x, p.y]]));
    // the dragged node at its drop position
    expect(byNode['d:2']).toEqual(fake.moved[1]);
    // d:3 was shown at a default position only: saved with it; d:1 was stored already: not resent
    expect(byNode['d:3']).toEqual(shown[2]);
    expect(byNode['d:1']).toBeUndefined();
  });

  it('a viewer drag moves the node but never saves', () => {
    const onSave = vi.fn();
    render(<Harness g={graph()} canSave={false} onSave={onSave} />);
    fire('mousedown', nodeEvent(0, 100, 50));
    fake.moved[0] = [160, 120];
    fire('mouseup', nodeEvent(0, 160, 120));
    expect(onSave).not.toHaveBeenCalled();
  });
});
