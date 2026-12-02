// [dash-D1] D1-F5b: the topology map of the NOC wall screen, shared by the kiosk (KioskPage, unchanged
// look: dark tokens) and the `topology_map` home block on dashboards (api.md § Built-in block
// payloads: `data.map` = KioskView.map for the devices of the scope).
import { useMemo } from 'react';
import type { KioskView } from '../../../api/types3';
import { useDarkOrTrue } from '../../dash/safeHooks';
import { chartTokens, DARK_TOKENS, statusColor, type ChartTokens } from '../../../lib/chartTokens';
import { normalizePositions } from '../../../lib/kiosk';

export type TopologyMap = NonNullable<KioskView['map']>;

/** The map (moved unchanged from KioskPage's `MapPanel`). */
export function TopologyMapView({
  map,
  tk = DARK_TOKENS,
}: {
  map: TopologyMap;
  /** the wall screen is always dark; a dashboard passes the tokens of the page's theme */
  tk?: ChartTokens;
}) {
  const pos = useMemo(() => normalizePositions(map.nodes), [map.nodes]);
  const W = 1000;
  const H = 560;
  const pad = 40;
  const at = (id: number) => {
    const p = pos.get(id) ?? { x: 0.5, y: 0.5 };
    return { x: pad + p.x * (W - 2 * pad), y: pad + p.y * (H - 2 * pad) };
  };
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" data-testid="kiosk-map">
      {map.links.map((l, i) => {
        const a = at(l.a);
        const b = at(l.b);
        return (
          <line
            key={i}
            x1={a.x}
            y1={a.y}
            x2={b.x}
            y2={b.y}
            stroke={
              l.status === 'down'
                ? tk.status.down
                : l.status === 'up'
                  ? tk.status.up
                  : tk.borderStrong
            }
            strokeWidth={l.status === 'down' ? 4 : 2}
            strokeDasharray={
              l.status === 'down' ? '10 6' : l.status === 'unknown' ? '6 6' : undefined
            }
          />
        );
      })}
      {map.nodes.map((n) => {
        const p = at(n.id);
        return (
          <g key={n.id}>
            <rect
              x={p.x - 13}
              y={p.y - 13}
              width={26}
              height={26}
              rx={3}
              fill={tk.surface}
              stroke={statusColor(tk, n.status)}
              strokeWidth={3}
            />
            <circle cx={p.x} cy={p.y} r={5} fill={statusColor(tk, n.status)} />
            <text
              x={p.x}
              y={p.y + 34}
              textAnchor="middle"
              fontSize={16}
              fontWeight={600}
              fontFamily={tk.fontMono}
              fill={tk.ink}
            >
              {n.name}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

/** The `topology_map` block on a dashboard: the payload's map in the page's theme. */
export function TopologyMapBlock({ data }: { data: { map?: TopologyMap | null } | null }) {
  const dark = useDarkOrTrue();
  if (!data?.map) return null;
  return (
    <div data-testid="topology-map-block" dir="ltr">
      <TopologyMapView map={data.map} tk={chartTokens(dark)} />
    </div>
  );
}
