// [infra-F0] F0-F1: the Views tab — every view of every binding of the device as a table (cards on
// a phone), with search and cursor paging; address columns stay left-to-right.
// [infra-S7] S7-F3: a foreign view's `hidden_rows` (rows of devices the reader may not see) is said
// under the rows as a count, never names; its `cell_bounds` colours arrive as `cell_status` (IT-X14 marks).
import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  infraApi,
  qkInfra,
  type Binding,
  type CellForecast,
  type CellStatus,
  type ServiceTemplateDetail,
  type ViewColumn,
  type ViewPage,
} from '../../../api/infra';
import { useMinWidth } from '../../../hooks/media';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber, formatValue } from '../../../lib/format';
import { STATUS_SOFT, statusClass } from '../../../lib/status';
import { StatusBadge, StatusGlyph } from '../../Status';
import { Since, StatusDot } from '../../dash/widgets/common';
import { l10n } from '../../dash/widgetUtil';
import { useNow } from '../../home/blocks/shared';
import { Button, Card, cx, Empty, ErrorBox, Input, Loading, td, th } from '../../ui';
import { useBindings } from './ServerStrips';

const ROW_STATUSES = new Set(['up', 'warning', 'down', 'unreachable', 'unknown', 'paused']);

/**
 * The declared units of a view's `channel.<k>` columns: the channel's `unit` in the template's
 * definition (the view's set's sensor, else a template sensor or rollup with that channel key).
 * Fallback for a server before d0cbf51, whose `ViewColumn` carries no `unit`: the normalised
 * template (`GET /api/device-templates/{id}`, viewer) is then the source.
 */
export function viewUnits(
  t: ServiceTemplateDetail | undefined,
  view: string,
): Record<string, string> {
  const out: Record<string, string> = {};
  if (!t) return out;
  const v = t.views?.find((x) => x.id === view);
  const setSensor = t.instance_sets?.find((x) => x.id === v?.set)?.sensor;
  const others = [...(t.sensors ?? []), ...(t.rollups ?? [])];
  for (const chs of [setSensor?.channels, ...others.map((x) => x.channels)]) {
    for (const c of chs ?? []) {
      const field = `channel.${c.key}`;
      if (!(field in out) && typeof c.unit === 'string') out[field] = c.unit;
    }
  }
  return out;
}

/**
 * Units of a view's columns: `ViewColumn.unit` from the server (d0cbf51; kiosks too). Only for a
 * server that sends no `unit` key is the template read (never on a kiosk: it has no session for it).
 */
export function useViewUnits(p: ViewPage, kiosk: boolean): Record<string, string> {
  const older = p.columns.some((c) => !('unit' in c));
  const q = useQuery({
    queryKey: ['infra', 'template', p.template],
    queryFn: () => infraApi.template(p.template),
    enabled: older && !kiosk && !!p.template,
    staleTime: 5 * 60_000,
    retry: false,
  });
  return useMemo(() => {
    const fallback = viewUnits(q.data, p.view);
    const out: Record<string, string> = {};
    for (const c of p.columns) {
      const u = 'unit' in c ? c.unit : fallback[c.field];
      if (typeof u === 'string') out[c.field] = u;
    }
    return out;
  }, [q.data, p.view, p.columns]);
}

/** 3f1b0b2: a row whose instance no longer exists (kept by the set's missing policy) — icon and words. */
function GoneMark() {
  const ti = useInfraT();
  return (
    <span
      data-testid="view-row-gone"
      className="inline-flex items-center gap-1 rounded-md bg-chip px-1.5 py-0.5 text-[12px] font-normal text-ink-muted"
    >
      <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" className="shrink-0">
        <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeWidth="1.6" />
        <path d="M3.8 12.2 12.2 3.8" stroke="currentColor" strokeWidth="1.6" />
      </svg>
      {ti('f0.views.gone')}
    </span>
  );
}

const FORECAST_STATES = new Set(['not_enough_data', 'not_growing', 'too_noisy', 'no_capacity']);

/**
 * ontap-views: an empty forecast cell (`days_to_full`) says why in muted text — "Not enough history
 * yet" while fewer than `min_days` daily points exist (the tooltip says how many so far) — instead
 * of "—". An unknown state (a newer server) keeps "—".
 */
function ForecastHint({ f }: { f: CellForecast }) {
  const ti = useInfraT();
  if (!FORECAST_STATES.has(f.state)) return <span className="text-ink-subtle">—</span>;
  const detail =
    f.state === 'not_enough_data'
      ? ti('f0.views.forecast.not_enough_data_detail', {
          min: formatNumber(f.min_days, 0),
          days: formatNumber(f.days_of_data, 0),
        })
      : undefined;
  return (
    <span
      data-testid="view-forecast-hint"
      data-state={f.state}
      title={detail}
      className="text-[12px] text-ink-subtle"
    >
      {ti(`f0.views.forecast.${f.state}`)}
    </span>
  );
}

/**
 * [cluster-views] The raw value's key in a column `map`: as the server prints JSON scalars
 * (true / false, integers without separators).
 */
function mapKey(v: string | number | boolean): string {
  return typeof v === 'boolean' ? (v ? 'true' : 'false') : String(v);
}

/** [cluster-views] `packed_version`: an integer `major << 16 | minor` as "major.minor", else null. */
export function packedVersion(v: string | number | boolean | null | undefined): string | null {
  const n = typeof v === 'number' ? v : typeof v === 'string' && /^\d+$/.test(v) ? Number(v) : NaN;
  if (!Number.isSafeInteger(n) || n < 0 || n > 0xffffffff) return null;
  return `${Math.floor(n / 65536)}.${n % 65536}`;
}

/**
 * [cluster-views] A column's display of a raw value (`ViewColumn.map` / `format`), or null when the
 * column declares neither. A value the map does not name is shown as it is (no thousands separator),
 * so an unknown enumeration value stays readable as its number.
 */
export function displayText(
  col: Pick<ViewColumn, 'map' | 'format'>,
  v: string | number | boolean | null | undefined,
  lang: string,
): string | null {
  if (v === null || v === undefined) return null;
  if (col.map) {
    const hit = col.map[mapKey(v)];
    return hit ? l10n(hit, lang) || mapKey(v) : mapKey(v);
  }
  if (col.format === 'packed_version') return packedVersion(v) ?? mapKey(v);
  return null;
}

function Cell({
  field,
  v,
  address,
  unit,
  now,
  forecast,
  col,
}: {
  field: string;
  v: string | number | boolean | null;
  address: boolean;
  unit: string | undefined;
  now: number;
  forecast?: CellForecast;
  col?: Pick<ViewColumn, 'map' | 'format'>;
}) {
  const { i18n } = useTranslation();
  if ((v === null || v === undefined) && forecast) return <ForecastHint f={forecast} />;
  if (v === null || v === undefined) return <span className="text-ink-subtle">—</span>;
  const shown = col ? displayText(col, v, i18n.language) : null;
  if (shown !== null)
    return (
      <bdi dir="auto" data-raw={mapKey(v)} title={shown === mapKey(v) ? undefined : mapKey(v)}>
        {shown}
      </bdi>
    );
  // the row's sensor status as the product's badge (glyph + localised word), never the raw word
  if (field === 'status' && typeof v === 'string' && ROW_STATUSES.has(v))
    return <StatusBadge status={v} />;
  if (field === 'since' && typeof v === 'string') return <Since iso={v} now={now} />;
  if (typeof v === 'number')
    return (
      <bdi dir="ltr" className="num">
        {unit !== undefined ? formatValue(v, unit) : formatNumber(v)}
      </bdi>
    );
  const text = typeof v === 'boolean' ? (v ? '✓' : '✗') : String(v);
  return address ? (
    <bdi dir="ltr" className="num">
      {text}
    </bdi>
  ) : (
    <bdi dir="auto">{text}</bdi>
  );
}

/**
 * S2-15: the row's backing (`backed_by.*` cells) matched more than one object (a datastore whose
 * NFS export / LUN matches several storage volumes); the cells show the first one.
 */
function AmbiguousMark() {
  const ti = useInfraT();
  return (
    <span
      data-testid="view-backed-ambiguous"
      className="inline-flex items-center gap-1 rounded-md bg-chip px-1.5 py-0.5 text-[12px] font-normal text-ink-muted"
    >
      <StatusGlyph status="warning" size={12} />
      {ti('f0.views.backedByAmbiguous')}
    </span>
  );
}

/** The first `backed_by.*` column: where a row's ambiguous backing is said. */
export function backedByColumn(p: ViewPage): string | null {
  return p.columns.find((c) => c.field.startsWith('backed_by.'))?.field ?? null;
}

/**
 * IT-X14: a cell's own status (`cell_status`, IT-X12) as colour **and** glyph, with the words for
 * screen readers ("Used: Down"). `up` is the normal case and carries no mark; no key (or an older
 * server without the map) = no mark.
 */
function CellMark({
  status,
  title,
  children,
}: {
  status: CellStatus | undefined;
  title: string;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  if (!status || status === 'up') return <>{children}</>;
  const word = t(`status.${status}`);
  return (
    <span
      data-cell-status={status}
      title={`${title}: ${word}`}
      className={cx(
        'inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 font-medium',
        statusClass(status, STATUS_SOFT),
      )}
    >
      <StatusGlyph status={status} />
      {children}
      <span className="sr-only">
        {' '}
        ({title}: {word})
      </span>
    </span>
  );
}

/** The rows of a ViewPage: a table, or cards on a phone (also the dashboard `table` widget over a view). */
export function ViewPageRows({
  p,
  phone,
  kiosk,
}: {
  p: ViewPage;
  phone: boolean;
  kiosk?: boolean;
}) {
  const { i18n } = useTranslation();
  const units = useViewUnits(p, !!kiosk);
  const now = useNow(1000);
  const backed = backedByColumn(p);
  return phone ? (
    <ul className="m-0 grid list-none gap-2 p-0">
      {p.rows.map((r) => (
        <li key={r.instance_id} className="rounded-lg bg-chip px-3 py-2" data-testid="view-card">
          {p.columns.map((c, i) => (
            <div
              key={c.field}
              className={i === 0 ? 'flex items-center gap-2 font-medium' : 'flex gap-2 text-[13px]'}
            >
              {i === 0 && r.status && <StatusDot status={r.status} />}
              {i > 0 && <span className="text-ink-subtle">{l10n(c.title, i18n.language)}</span>}
              <CellMark status={r.cell_status?.[c.field]} title={l10n(c.title, i18n.language)}>
                <Cell
                  field={c.field}
                  v={r.cells[c.field]}
                  address={c.address}
                  unit={units[c.field]}
                  now={now}
                  forecast={r.cell_forecast?.[c.field]}
                  col={c}
                />
              </CellMark>
              {i === 0 && r.present === false && <GoneMark />}
              {c.field === backed && r.backed_by_ambiguous && <AmbiguousMark />}
            </div>
          ))}
        </li>
      ))}
    </ul>
  ) : (
    <div className="overflow-x-auto">
      <table className="w-full text-[13.5px]">
        <thead>
          <tr>
            <th className={th} />
            {p.columns.map((c) => (
              <th key={c.field} className={th}>
                {l10n(c.title, i18n.language)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {p.rows.map((r) => (
            <tr key={r.instance_id} data-testid="view-row">
              <td className={td}>{r.status && <StatusDot status={r.status} />}</td>
              {p.columns.map((c, i) => (
                <td key={c.field} className={td}>
                  <CellMark status={r.cell_status?.[c.field]} title={l10n(c.title, i18n.language)}>
                    <Cell
                      field={c.field}
                      v={r.cells[c.field]}
                      address={c.address}
                      unit={units[c.field]}
                      now={now}
                      forecast={r.cell_forecast?.[c.field]}
                      col={c}
                    />
                  </CellMark>
                  {i === 0 && r.present === false && (
                    <>
                      {' '}
                      <GoneMark />
                    </>
                  )}
                  {c.field === backed && r.backed_by_ambiguous && (
                    <>
                      {' '}
                      <AmbiguousMark />
                    </>
                  )}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/**
 * [infra-S7] A foreign view's notes: the target's feature OFF (no rows, said with the feature's
 * name), and the rows the reader may not see (a count only). Absent / null / 0 → nothing.
 */
export function ForeignViewNotes({ p }: { p: ViewPage }) {
  const ti = useInfraT();
  const n = p.hidden_rows;
  const off = p.feature_off;
  return (
    <>
      {off && (
        <p
          className="m-0 flex items-start gap-1.5 text-[12.5px] text-ink-muted"
          data-testid="view-feature-off"
          data-feature={off}
        >
          <span className="mt-0.5 shrink-0">
            <StatusGlyph status="paused" size={13} />
          </span>
          {ti('s7.views.featureOff', {
            feature: ti(`features.name.${off}`, { defaultValue: off }),
          })}
        </p>
      )}
      {typeof n === 'number' && n > 0 && <HiddenCount n={n} />}
    </>
  );
}

function HiddenCount({ n }: { n: number }) {
  const ti = useInfraT();
  return (
    <p
      className="m-0 flex items-start gap-1.5 text-[12.5px] text-ink-muted"
      data-testid="view-hidden-rows"
      data-n={n}
    >
      <span className="mt-0.5 shrink-0">
        <StatusGlyph status="unknown" size={13} />
      </span>
      {ti('s7.views.hidden', { count: n, n: formatNumber(n, 0) })}
    </p>
  );
}

/** [infra-S2] The in-page anchor of a view's table (links from a card: `?tab=views#<anchor>`). */
export const viewAnchor = (bindingId: number, view: string) => `infra-view-${bindingId}-${view}`;

export function ViewTable({ binding, view }: { binding: Binding; view: string }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const phone = !useMinWidth(640);
  const [cursor, setCursor] = useState<string | null>(null);
  const [q, setQ] = useState('');
  const params = { cursor, limit: 25, q: q.trim() || undefined };
  const page = useQuery({
    queryKey: qkInfra.view(binding.id, view, params),
    queryFn: () => infraApi.view(binding.id, view, params),
    placeholderData: keepPreviousData,
  });
  const p: ViewPage | undefined = page.data;
  const title = p ? l10n(p.title, i18n.language) : view;
  const anchor = viewAnchor(binding.id, view);
  const loaded = !!p;
  // a link to this table (`#<anchor>`) scrolls to it once it has rendered
  useEffect(() => {
    if (loaded && window.location.hash === `#${anchor}`)
      document.getElementById(anchor)?.scrollIntoView?.({ block: 'start' });
  }, [loaded, anchor]);
  return (
    <Card title={<span dir="auto">{title}</span>} bodyClassName="p-0">
      <div
        id={anchor}
        data-testid="view-table"
        data-view={view}
        className="grid scroll-mt-24 gap-2 p-3"
      >
        <Input
          aria-label={ti('f0.views.search')}
          placeholder={ti('f0.views.search')}
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setCursor(null);
          }}
          className="max-w-xs"
        />
        {page.isLoading ? (
          <Loading />
        ) : page.error ? (
          <ErrorBox error={page.error} />
        ) : !p?.rows.length ? (
          <p className="m-0 text-sm text-ink-muted">{ti('f0.views.empty')}</p>
        ) : (
          <ViewPageRows p={p} phone={phone} />
        )}
        {p && <ForeignViewNotes p={p} />}
        {p && (
          <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-ink-muted">
            <span>
              {ti('f0.views.rows', { count: p.total })}
              {p.capped && ` · ${ti('f0.views.capped')}`}
            </span>
            {(p.prev_cursor || p.next_cursor) && (
              <span className="flex gap-2">
                <Button
                  size="sm"
                  disabled={!p.prev_cursor}
                  onClick={() => setCursor(p.prev_cursor)}
                >
                  {ti('f0.views.prev')}
                </Button>
                <Button
                  size="sm"
                  disabled={!p.next_cursor}
                  onClick={() => setCursor(p.next_cursor)}
                >
                  {ti('f0.views.next')}
                </Button>
              </span>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}

export function ViewsTab({ deviceId }: { deviceId: number }) {
  const ti = useInfraT();
  const b = useBindings(deviceId);
  if (b.isLoading) return <Loading />;
  if (b.error) return <ErrorBox error={b.error} />;
  const items = (b.data?.items ?? []).filter((x) => x.view_ids.length);
  if (!items.length) return <Empty>{ti('f0.views.none')}</Empty>;
  return (
    <div className="grid gap-4" data-testid="views-tab">
      {items.flatMap((x) =>
        x.view_ids.map((v) => <ViewTable key={`${x.id}/${v}`} binding={x} view={v} />),
      )}
    </div>
  );
}
