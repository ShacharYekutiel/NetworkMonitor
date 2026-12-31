// [dash-D1] `table` widget (selector): the chosen columns, sorting and cursor paging per widget
// (only this widget is fetched again), cards on a phone (name, status and the first two other
// chosen columns; architecture § IT.2.3 "Phone").
import { useTranslation } from 'react-i18next';
import type {
  DashWidget,
  TablePageRequest,
  TablePayload,
  TableRow,
  WidgetResult,
} from '../../../api/dashboards';
import type { ViewPage } from '../../../api/infra';
import { ForeignViewNotes, ViewPageRows } from '../../infra/server/ViewsTab';
import { useInfraT } from '../../../i18n/infra';
import { useLocalizeMessage } from '../../../hooks/localize';
import { Button, cx, td, th } from '../../ui';
import { useNow } from '../../home/blocks/shared';
import { valueText } from '../widgetUtil';
import { ItemLink, SelectorNote, Since, StatusDot } from './common';

const KNOWN = ['name', 'device', 'group', 'type', 'status', 'value', 'since', 'message', 'address'];

function Cell({ col, r, kiosk, now }: { col: string; r: TableRow; kiosk?: boolean; now: number }) {
  const { t } = useTranslation();
  const localize = useLocalizeMessage();
  switch (col) {
    case 'name':
      return (
        <ItemLink to={`/sensors/${r.id}`} kiosk={kiosk} className="font-medium">
          <bdi>{r.name}</bdi>
        </ItemLink>
      );
    case 'device':
      return r.device_id ? (
        <ItemLink to={`/devices/${r.device_id}`} kiosk={kiosk}>
          <bdi>{r.device_name}</bdi>
        </ItemLink>
      ) : null;
    case 'group':
      return <bdi>{r.group_name}</bdi>;
    case 'type':
      return <>{r.type ? t(`sensorType.${r.type}`, { defaultValue: r.type }) : ''}</>;
    case 'status':
      return (
        <span className="inline-flex items-center gap-1.5">
          <StatusDot status={r.status} />
          <span aria-hidden="true">{t(`status.${r.status}`)}</span>
        </span>
      );
    case 'value':
      return r.value ? (
        <bdi dir="ltr" className="num">
          {valueText(r.value.value, r.value.unit, null)}
        </bdi>
      ) : null;
    case 'since':
      return <Since iso={r.since} now={now} />;
    case 'message':
      return (
        <span dir="auto" className="text-ink-muted">
          {localize(r.message, null, r.message_code)}
        </span>
      );
    case 'address':
      return r.address ? (
        <bdi dir="ltr" className="num">
          {r.address}
        </bdi>
      ) : null;
    default:
      return null;
  }
}

export function TableWidget({
  widget,
  data,
  result,
  kiosk,
  phone,
  page,
  onPage,
}: {
  widget: DashWidget;
  data: TablePayload;
  result: WidgetResult;
  kiosk?: boolean;
  phone?: boolean;
  page?: TablePageRequest;
  onPage?: (p: TablePageRequest) => void;
}) {
  // [infra-F0] a table bound to a template view gets a ViewPage (api.md § [infra-F0], F0-06)
  if ('view' in (data as object) && 'title' in (data as object))
    return (
      <ViewTableWidget
        p={data as unknown as ViewPage}
        phone={!!phone}
        kiosk={kiosk}
        page={page}
        onPage={onPage}
      />
    );
  return (
    <SelectorTable
      widget={widget}
      data={data}
      result={result}
      kiosk={kiosk}
      phone={phone}
      page={page}
      onPage={onPage}
    />
  );
}

/** A view-bound table: the view's columns and rows, cursor paging, the row-cap mark. */
function ViewTableWidget({
  p,
  phone,
  kiosk,
  page,
  onPage,
}: {
  p: ViewPage;
  phone: boolean;
  kiosk?: boolean;
  page?: TablePageRequest;
  onPage?: (p: TablePageRequest) => void;
}) {
  const ti = useInfraT();
  return (
    <div data-testid="table-view">
      {p.rows.length ? (
        <ViewPageRows p={p} phone={phone} kiosk={kiosk} />
      ) : (
        <p className="m-0 text-sm text-ink-muted">{ti('f0.views.empty')}</p>
      )}
      {/* [infra-S7] a foreign view's notes: target feature OFF, rows the viewer may not see (a count only) */}
      <ForeignViewNotes p={p} />
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-ink-muted">
        <span>
          {ti('f0.views.rows', { count: p.total })}
          {p.capped && <span data-testid="view-capped"> · {ti('f0.views.capped')}</span>}
        </span>
        {!kiosk && (p.prev_cursor || p.next_cursor) && (
          <span className="flex gap-2">
            <Button
              size="sm"
              disabled={!p.prev_cursor}
              onClick={() => onPage?.({ ...page, cursor: p.prev_cursor })}
            >
              {ti('f0.views.prev')}
            </Button>
            <Button
              size="sm"
              disabled={!p.next_cursor}
              onClick={() => onPage?.({ ...page, cursor: p.next_cursor })}
            >
              {ti('f0.views.next')}
            </Button>
          </span>
        )}
      </div>
    </div>
  );
}

function SelectorTable({
  widget,
  data,
  result,
  kiosk,
  phone,
  page,
  onPage,
}: {
  widget: DashWidget;
  data: TablePayload;
  result: WidgetResult;
  kiosk?: boolean;
  phone?: boolean;
  page?: TablePageRequest;
  onPage?: (p: TablePageRequest) => void;
}) {
  const ti = useInfraT();
  const now = useNow(1000);
  const cols = data.columns.filter((c) => KNOWN.includes(c));
  const defSort = widget.options.sort as TablePageRequest['sort'] | undefined;
  const sort = page?.sort ?? defSort ?? null;
  const toggle = (col: string) =>
    onPage?.({
      ...page,
      cursor: null,
      sort: { col, dir: sort?.col === col && sort.dir === 'asc' ? 'desc' : 'asc' },
    });
  const pager = !kiosk && (data.prev_cursor || data.next_cursor) && (
    <div className="mt-2 flex items-center justify-between gap-2 text-[12.5px] text-ink-muted">
      <span>{ti('dash.w.page', { count: data.total })}</span>
      <span className="flex gap-2">
        <Button
          size="sm"
          disabled={!data.prev_cursor}
          onClick={() => onPage?.({ ...page, cursor: data.prev_cursor })}
        >
          {ti('dash.w.prev')}
        </Button>
        <Button
          size="sm"
          disabled={!data.next_cursor}
          onClick={() => onPage?.({ ...page, cursor: data.next_cursor })}
        >
          {ti('dash.w.next')}
        </Button>
      </span>
    </div>
  );
  if (!data.rows.length)
    return <p className="m-0 text-sm text-ink-muted">{ti('dash.w.nothing')}</p>;

  if (phone) {
    const extra = cols.filter((c) => c !== 'name' && c !== 'status').slice(0, 2);
    return (
      <div data-testid="table-cards">
        <ul className="m-0 grid list-none gap-2 p-0">
          {data.rows.map((r) => (
            <li key={r.id} data-testid="table-card" className="rounded-lg bg-chip px-3 py-2">
              <div className="flex items-center gap-2">
                <StatusDot status={r.status} />
                <Cell col="name" r={r} kiosk={kiosk} now={now} />
              </div>
              {extra.map((c) => (
                <div key={c} className="mt-0.5 flex gap-2 text-[13px]">
                  <span className="text-ink-subtle">{ti(`dash.w.col.${c}`)}</span>
                  <Cell col={c} r={r} kiosk={kiosk} now={now} />
                </div>
              ))}
            </li>
          ))}
        </ul>
        {pager}
        <SelectorNote result={result} shown={data.rows.length} total={data.total} />
      </div>
    );
  }
  return (
    <div data-testid="table-widget">
      <div className="overflow-x-auto">
        <table className="w-full text-[13.5px]">
          <thead>
            <tr>
              {cols.map((c) => (
                <th
                  key={c}
                  className={th}
                  aria-sort={
                    sort?.col === c ? (sort.dir === 'asc' ? 'ascending' : 'descending') : undefined
                  }
                >
                  {kiosk || !onPage ? (
                    ti(`dash.w.col.${c}`)
                  ) : (
                    <button
                      type="button"
                      onClick={() => toggle(c)}
                      className="font-[inherit] text-inherit"
                      aria-label={ti('dash.w.sortBy', { col: ti(`dash.w.col.${c}`) })}
                    >
                      {ti(`dash.w.col.${c}`)}
                      {sort?.col === c && (sort.dir === 'asc' ? ' ↑' : ' ↓')}
                    </button>
                  )}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.rows.map((r) => (
              <tr key={r.id} data-testid="table-row">
                {cols.map((c) => (
                  <td key={c} className={cx(td, 'max-w-[280px] truncate')}>
                    <Cell col={c} r={r} kiosk={kiosk} now={now} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {pager}
      <SelectorNote result={result} shown={data.rows.length} total={data.total} />
    </div>
  );
}
