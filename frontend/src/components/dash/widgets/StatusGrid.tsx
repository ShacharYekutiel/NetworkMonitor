// [dash-D1] `status_grid` widget: one tile per sensor / device / group in its status colour,
// flowing from the start edge, optionally grouped (api.md § Batch data `status_grid`).
import type {
  DashWidget,
  StatusGridItem,
  StatusGridPayload,
  WidgetResult,
} from '../../../api/dashboards';
import { useInfraT } from '../../../i18n/infra';
import { STATUS_SOFT, statusClass } from '../../../lib/status';
import { cx } from '../../ui';
import { ItemLink, SelectorNote, itemHref } from './common';
import { useTranslation } from 'react-i18next';

function Tile({
  item,
  of,
  showCounts,
  kiosk,
}: {
  item: StatusGridItem;
  of: StatusGridPayload['of'];
  showCounts: boolean;
  kiosk?: boolean;
}) {
  const { t } = useTranslation();
  const problems = item.counts
    ? item.counts.down + item.counts.warning + item.counts.unreachable
    : 0;
  return (
    <li data-testid="grid-tile" data-status={item.status} className="min-w-0">
      <ItemLink
        to={itemHref(of, item.id)}
        kiosk={kiosk}
        className={cx(
          'grid h-full min-h-[52px] content-center gap-0.5 rounded-lg px-3 py-2 !no-underline',
          statusClass(item.status, STATUS_SOFT),
        )}
      >
        <span className="truncate text-[13.5px] font-semibold text-ink" dir="auto">
          {item.name}
        </span>
        <span className="truncate text-[12px]">
          {t(`status.${item.status}`)}
          {item.acknowledged && ` · ${t('dashboard.acknowledged')}`}
          {showCounts && item.counts && (
            <>
              {' · '}
              <bdi className="num">
                {problems}/{item.counts.total}
              </bdi>
            </>
          )}
          {of === 'sensors' && item.device_name && (
            <>
              {' · '}
              <bdi>{item.device_name}</bdi>
            </>
          )}
        </span>
      </ItemLink>
    </li>
  );
}

export function StatusGridWidget({
  widget,
  data,
  result,
  kiosk,
}: {
  widget: DashWidget;
  data: StatusGridPayload;
  result: WidgetResult;
  kiosk?: boolean;
}) {
  const ti = useInfraT();
  const showCounts = widget.options.show_counts !== false;
  const byId = new Map(data.items.map((i) => [i.id, i]));
  const list = (items: StatusGridItem[]) => (
    <ul className="m-0 grid list-none grid-cols-[repeat(auto-fill,minmax(130px,1fr))] gap-2 p-0">
      {items.map((i) => (
        <Tile key={i.id} item={i} of={data.of} showCounts={showCounts} kiosk={kiosk} />
      ))}
    </ul>
  );
  if (!data.items.length)
    return <p className="m-0 text-sm text-ink-muted">{ti('dash.w.nothing')}</p>;
  return (
    <div data-testid="status-grid">
      {data.groups ? (
        <div className="grid gap-3">
          {data.groups.map((g) => (
            <section key={g.key} aria-label={g.name}>
              <h3 className="m-0 mb-1.5 text-[13px] font-semibold text-ink-muted" dir="auto">
                {g.name}
              </h3>
              {list(g.item_ids.map((id) => byId.get(id)).filter((x): x is StatusGridItem => !!x))}
            </section>
          ))}
        </div>
      ) : (
        list(data.items)
      )}
      <SelectorNote result={result} shown={data.shown} total={data.total} />
    </div>
  );
}
