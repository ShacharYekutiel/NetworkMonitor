// [dash-D1] D1-F5b: the group tiles of the NOC wall screen, shared by the kiosk (KioskPage, unchanged
// look) and the `group_tiles` home block on dashboards (api.md § Built-in block payloads:
// `data.group_tiles` = KioskView.group_tiles items of the direct child groups of the scope).
import { useTranslation } from 'react-i18next';
import type { KioskView } from '../../../api/types3';
import { STATUS_SOFT, statusClass } from '../../../lib/status';
import { StatusGlyph } from '../../Status';
import { cx } from '../../ui';

/** Status word + glyph at wall-screen size (status is never colour alone). */
export function WallBadge({ status }: { status: string }) {
  const { t } = useTranslation();
  return (
    <span
      className={cx(
        'inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-3 text-base font-semibold',
        statusClass(status, STATUS_SOFT),
      )}
    >
      <StatusGlyph status={status} size={15} />
      {t(`status.${status}`)}
    </span>
  );
}

export type GroupTile = NonNullable<KioskView['group_tiles']>[number];

/** The tiles (moved unchanged from KioskPage's `group_tiles` widget). */
export function GroupTilesView({ tiles }: { tiles: GroupTile[] }) {
  const { t } = useTranslation();
  return (
    <div className="grid grid-cols-2 gap-4 md:grid-cols-4 xl:grid-cols-6">
      {tiles.map((g) => (
        <div key={g.id} className="rounded-[22px] bg-surface p-5">
          <div className="flex items-center gap-2">
            <span className="truncate text-xl font-semibold">{g.name}</span>
          </div>
          <div className="mt-2">
            <WallBadge status={g.status} />
          </div>
          <div className="num mt-3 flex gap-4 text-[28px] font-medium leading-none tabular-nums">
            <span className="text-status-up" title={t('status.up')}>
              {g.counts.up}
            </span>
            <span className="text-status-warning" title={t('status.warning')}>
              {g.counts.warning}
            </span>
            <span className="text-status-down" title={t('status.down')}>
              {g.counts.down + g.counts.unreachable}
            </span>
          </div>
        </div>
      ))}
    </div>
  );
}

/** The `group_tiles` block on a dashboard: the payload's tiles. */
export function GroupTilesBlock({ data }: { data: { group_tiles?: GroupTile[] | null } | null }) {
  return (
    <div data-testid="group-tiles">
      <GroupTilesView tiles={data?.group_tiles ?? []} />
    </div>
  );
}
