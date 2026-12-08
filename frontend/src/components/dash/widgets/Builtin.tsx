// [dash-D1] `builtin` widget: one block of today's home page. Unscoped blocks in a session
// (`client_source: "dashboard"`) render today's component from today's queries (parity by
// construction); a block with a `group_id` scope renders the batch payload (the same shapes as
// the parts of GET /api/dashboard); `group_tiles` / `topology_map` always render their payload
// (api.md § Built-in block payloads). The block reports when it renders nothing, so its rows
// collapse (architecture § IT.2.6).
import { useLayoutEffect, useRef } from 'react';
import type { BuiltinBlock, DashWidget, WidgetResult } from '../../../api/dashboards';
import type { Dashboard } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { HOME_BLOCKS } from '../../home/blocks';
import { HomeDataOverride } from '../../home/blocks/shared';
import { GroupTilesBlock, type GroupTile } from '../../home/blocks/GroupTiles';
import { TopologyMapBlock, type TopologyMap } from '../../home/blocks/TopologyMapBlock';
import { KioskBlock } from './KioskBlocks';

const EMPTY_COUNTS = {
  up: 0,
  warning: 0,
  down: 0,
  paused: 0,
  unknown: 0,
  unreachable: 0,
  total: 0,
};

/** A scoped block's payload over an empty GET /api/dashboard answer. */
export function scopedDashboard(payload: Record<string, unknown>): Dashboard {
  return {
    sensor_counts: EMPTY_COUNTS,
    device_counts: EMPTY_COUNTS,
    group_count: 0,
    recent_events: [],
    problem_sensors: [],
    acknowledged_sensors: [],
    acknowledged_count: 0,
    unreachable_devices: [],
    maintenance: { active_window_ids: [], device_count: 0 },
    severity_counts: null,
    severity_counts_unacknowledged: null,
    ...(payload as Partial<Dashboard>),
  };
}

export function BuiltinWidget({
  widget,
  result,
  onEmpty,
  kiosk,
}: {
  widget: DashWidget;
  result: WidgetResult;
  /** the NOC wall screen: the payload only, no controls, no session request (D1-F11) */
  kiosk?: boolean;
  /** called with true when the block renders nothing (and false when it renders again) */
  onEmpty?: (id: string, empty: boolean) => void;
}) {
  const ti = useInfraT();
  const ref = useRef<HTMLDivElement>(null);
  const bind = widget.bind && 'builtin' in widget.bind ? widget.bind.builtin : null;
  const Block = bind ? HOME_BLOCKS[bind.block as BuiltinBlock] : undefined;
  const payload = (result.data ?? {}) as Record<string, unknown>;
  const client = payload.client_source === 'dashboard';

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || !onEmpty) return;
    const check = () => onEmpty(widget.id, el.childElementCount === 0 && !el.textContent);
    check();
    const mo = new MutationObserver(check);
    mo.observe(el, { childList: true, subtree: true, characterData: true });
    return () => mo.disconnect();
  }, [onEmpty, widget.id]);

  let body;
  // D1-F5b: these two always render the batch payload (today's GET /api/dashboard has no such parts)
  if (bind?.block === 'group_tiles')
    body = <GroupTilesBlock data={payload as { group_tiles?: GroupTile[] | null }} />;
  else if (bind?.block === 'topology_map')
    body = <TopologyMapBlock data={payload as { map?: TopologyMap | null }} />;
  else if (kiosk && bind)
    body = (
      <KioskBlock
        block={bind.block}
        payload={(result.data as Record<string, unknown> | null) ?? null}
      />
    );
  else if (!Block)
    body = <p className="m-0 text-sm text-ink-muted">{ti('dash.w.blockUnavailable')}</p>;
  else if (client) body = <Block />;
  else
    body = (
      <HomeDataOverride.Provider value={scopedDashboard(payload)}>
        <Block />
      </HomeDataOverride.Provider>
    );
  return (
    <div
      ref={ref}
      data-testid="dash-widget"
      data-widget-id={widget.id}
      data-widget-type="builtin"
      data-block={bind?.block}
      data-state={result.state}
      className="min-w-0"
    >
      {body}
    </div>
  );
}
