// [infra-S1] The VM list's rows: a windowed table (fixed row height, sticky header, movable /
// resizable columns kept in `table.infra-vms`) and, at phone width, windowed cards with name,
// power, host, worst condition and Promote (architecture § IT.6.10). Only the rows in view are in
// the DOM; the next page is fetched when the window nears the end of what is loaded.
import { useEffect, type ReactNode } from 'react';
import type { InfraObject } from '../../../api/infraVsphere';
import { useWindowedRows } from '../../../hooks/useWindowedRows';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime } from '../../../lib/format';
import { tableMinWidth } from '../../../lib/tableLayout';
import { ChevronIcon } from '../../icons';
import { ColumnHeader, type ColumnLayout, type ColumnSpec } from '../../kitTable';
import { StatusBadge } from '../../Status';
import { Button, Spinner, TR_SELECTED, cx } from '../../ui';
import {
  AutoText,
  ConditionBadges,
  CpuCell,
  DeviceLink,
  HostCell,
  ListCell,
  MemCell,
  NameCell,
  PowerCell,
  SnapshotsCell,
  ToolsCell,
} from './VmCells';
import { COLUMN_SORT, promotable, vmRemoved, vmText, type VmColumn, type VmSort } from './vmView';

/** Fixed heights (px) the windowing relies on. */
export const VM_ROW_HEIGHT = 48;
export const VM_HEAD_HEIGHT = 42;
export const VM_CARD_HEIGHT = 140;
export const VM_CARD_GAP = 10;
/** Fetch the next page when the window is this many rows from the end of what is loaded. */
const PREFETCH_ROWS = 30;

export type VmColumnSpec = ColumnSpec & { id: VmColumn | 'select' | 'device' };

/** Default widths of the columns (px); `name` takes what is left. */
export const VM_COLUMN_SPECS: Record<VmColumn | 'select' | 'device', VmColumnSpec> = {
  select: { id: 'select', width: 44, fixed: true, pin: 'start' },
  status: { id: 'status', width: 112, minWidth: 90 },
  name: { id: 'name', width: 260, minWidth: 160 },
  power: { id: 'power', width: 112 },
  conditions: { id: 'conditions', width: 230, minWidth: 120 },
  host: { id: 'host', width: 160 },
  cluster: { id: 'cluster', width: 140 },
  source: { id: 'source', width: 150 },
  guest_os: { id: 'guest_os', width: 190 },
  ip: { id: 'ip', width: 130 },
  cpu: { id: 'cpu', width: 150 },
  mem: { id: 'mem', width: 150 },
  tools: { id: 'tools', width: 200 },
  snapshots: { id: 'snapshots', width: 110 },
  datastores: { id: 'datastores', width: 160 },
  folder: { id: 'folder', width: 180 },
  tags: { id: 'tags', width: 160 },
  first_seen: { id: 'first_seen', width: 150 },
  deleted_at: { id: 'deleted_at', width: 150 },
  device: { id: 'device', width: 150, fixed: true, pin: 'end' },
};

type Common = {
  rows: InfraObject[];
  hasMore: boolean;
  loadingMore: boolean;
  fetchMore: () => void;
  /** admins: the selection column and Promote */
  admin: boolean;
  selected: Set<number>;
  onSelect: (o: InfraObject, on: boolean) => void;
  onPromote: (o: InfraObject) => void;
  height: number | undefined;
  /** changes when the filters / sort change: back to the first row */
  resetKey: string;
};

function useWindowAndPrefetch(
  p: Common,
  rowHeight: number,
  offset: number,
): ReturnType<typeof useWindowedRows<HTMLDivElement>> {
  const w = useWindowedRows<HTMLDivElement>({ count: p.rows.length, rowHeight, offset });
  const { hasMore, loadingMore, fetchMore } = p;
  const nearEnd = w.end >= p.rows.length - PREFETCH_ROWS;
  useEffect(() => {
    if (nearEnd && hasMore && !loadingMore) fetchMore();
  }, [nearEnd, hasMore, loadingMore, fetchMore]);
  const { scrollToTop } = w;
  useEffect(() => scrollToTop(), [p.resetKey, scrollToTop]);
  return w;
}

function MoreRow({ loading }: { loading: boolean }) {
  const ti = useInfraT();
  if (!loading) return null;
  return (
    <div
      className="flex items-center justify-center gap-2 py-3 text-sm text-ink-muted"
      data-testid="vm-loading-more"
    >
      <Spinner className="h-3.5 w-3.5" />
      {ti('s1.vms.loadingMore')}
    </div>
  );
}

function PromoteButton({ o, onPromote }: { o: InfraObject; onPromote: (o: InfraObject) => void }) {
  const ti = useInfraT();
  return (
    <Button
      size="sm"
      data-testid="vm-promote"
      title={ti('s1.promoteTitle', { name: o.name })}
      aria-label={ti('s1.promoteTitle', { name: o.name })}
      onClick={() => onPromote(o)}
    >
      {ti('s1.promote')}
    </Button>
  );
}

/** Device link, Promote (admins, promotable rows), else nothing. */
function DeviceOrPromote({ o, p }: { o: InfraObject; p: Common }) {
  if (o.device) return <DeviceLink o={o} />;
  if (p.admin && promotable(o)) return <PromoteButton o={o} onPromote={p.onPromote} />;
  return <span className="text-ink-subtle">—</span>;
}

function SelectBox({ o, p }: { o: InfraObject; p: Common }) {
  const ti = useInfraT();
  if (!promotable(o)) return null;
  return (
    <input
      type="checkbox"
      data-testid="vm-select"
      aria-label={ti('s1.selectRow', { name: o.name })}
      checked={p.selected.has(o.id)}
      onChange={(e) => p.onSelect(o, e.target.checked)}
      className="h-[18px] w-[18px] cursor-pointer accent-[var(--accent)]"
    />
  );
}

function cellOf(id: VmColumn, o: InfraObject): ReactNode {
  switch (id) {
    case 'status':
      return <StatusBadge status={o.status} />;
    case 'name':
      return <NameCell o={o} />;
    case 'power':
      return <PowerCell o={o} />;
    case 'conditions':
      return <ConditionBadges o={o} max={2} />;
    case 'host':
      return <HostCell o={o} />;
    case 'cluster':
      return <AutoText text={o.cluster?.name} />;
    case 'source':
      return <AutoText text={o.source_name} />;
    case 'guest_os':
      return <AutoText text={vmText.guestOs(o)} />;
    case 'ip':
      return <AutoText text={vmText.ip(o)} ltr />;
    case 'cpu':
      return <CpuCell o={o} />;
    case 'mem':
      return <MemCell o={o} />;
    case 'tools':
      return <ToolsCell o={o} />;
    case 'snapshots':
      return <SnapshotsCell o={o} />;
    case 'datastores':
      return <ListCell items={vmText.datastores(o)} />;
    case 'folder':
      return <AutoText text={vmText.folder(o)} />;
    case 'tags':
      return <ListCell items={vmText.tags(o)} />;
    case 'first_seen':
      return <span className="num whitespace-nowrap">{formatDateTime(o.first_seen)}</span>;
    case 'deleted_at':
      return <span className="num whitespace-nowrap">{formatDateTime(o.deleted_at)}</span>;
  }
}

const TH =
  'h-[42px] whitespace-nowrap border-b border-line bg-surface px-3 text-start align-middle text-[12.5px] font-medium text-ink-muted first:ps-5 last:pe-5';
const TD = 'h-[48px] border-b border-line px-3 align-middle first:ps-5 last:pe-5';
const PINNED_END = 'sticky end-0 z-[1] bg-surface text-end';

export function VmTable(
  p: Common & {
    layout: ColumnLayout;
    /** the visible data columns in the user's order */
    columns: VmColumn[];
    labelOf: (id: string) => string;
    sort: VmSort;
    onSort: (c: VmColumn) => void;
    /** header checkbox: select every promotable loaded row / clear */
    onSelectAll: (on: boolean) => void;
    allSelected: boolean;
  },
) {
  const ti = useInfraT();
  const w = useWindowAndPrefetch(p, VM_ROW_HEIGHT, VM_HEAD_HEIGHT);
  const specs: VmColumnSpec[] = [
    ...(p.admin ? [VM_COLUMN_SPECS.select] : []),
    ...p.columns.map((c) => VM_COLUMN_SPECS[c]),
    VM_COLUMN_SPECS.device,
  ];
  const widths: Record<string, number> = {};
  for (const c of specs) {
    const x = p.layout.widthOf(c.id);
    if (x !== undefined) widths[c.id] = x;
  }
  const visible = p.rows.slice(w.start, w.end);
  const span = specs.length;
  return (
    <div
      ref={w.ref}
      onScroll={w.onScroll}
      data-testid="vm-table-scroll"
      className="overflow-auto"
      style={{ height: p.height }}
    >
      <table
        data-testid="vm-table"
        data-table={p.layout.tableId}
        aria-rowcount={p.rows.length + 1}
        className="w-full table-fixed border-separate border-spacing-0 text-sm [&_tbody>tr:hover>td]:bg-surface-hover"
        style={{ minWidth: tableMinWidth(specs, widths) }}
      >
        <colgroup>
          {specs.map((c) => (
            <col
              key={c.id}
              data-col={c.id}
              style={widths[c.id] !== undefined ? { width: widths[c.id] } : undefined}
            />
          ))}
        </colgroup>
        <thead className="sticky top-0 z-[2]">
          <tr>
            {specs.map((c) => {
              if (c.id === 'select')
                return (
                  <th key={c.id} className={TH} scope="col" aria-label={ti('s1.col.select')}>
                    <input
                      type="checkbox"
                      data-testid="vm-select-all"
                      aria-label={ti('s1.selectLoaded')}
                      title={ti('s1.selectLoaded')}
                      checked={p.allSelected}
                      onChange={(e) => p.onSelectAll(e.target.checked)}
                      className="h-[18px] w-[18px] cursor-pointer accent-[var(--accent)]"
                    />
                  </th>
                );
              if (c.id === 'device')
                return (
                  <th key={c.id} className={cx(TH, PINNED_END, 'z-[3]')} scope="col">
                    {ti('s1.col.device')}
                  </th>
                );
              const id = c.id as VmColumn;
              const field = COLUMN_SORT[id];
              const label = p.labelOf(id);
              const on = field && p.sort.field === field;
              return (
                <ColumnHeader
                  key={id}
                  layout={p.layout}
                  col={c}
                  label={label}
                  className={TH}
                  ariaSort={
                    field
                      ? on
                        ? p.sort.dir === 'asc'
                          ? 'ascending'
                          : 'descending'
                        : 'none'
                      : undefined
                  }
                >
                  {field ? (
                    <button
                      type="button"
                      data-testid={`vm-sort-${id}`}
                      onClick={() => p.onSort(id)}
                      className={cx(
                        'inline-flex max-w-full items-center gap-1 truncate hover:text-ink',
                        on && 'text-ink',
                      )}
                      title={ti('s1.sortBy', { name: label })}
                    >
                      <span className="truncate">{label}</span>
                      {on && (
                        <ChevronIcon
                          size={12}
                          className={p.sort.dir === 'asc' ? '-rotate-90' : 'rotate-90'}
                        />
                      )}
                    </button>
                  ) : (
                    label
                  )}
                </ColumnHeader>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {w.padStart > 0 && (
            <tr aria-hidden style={{ height: w.padStart }}>
              <td colSpan={span} />
            </tr>
          )}
          {visible.map((o, i) => (
            <tr
              key={o.id}
              data-testid="vm-row"
              data-id={o.id}
              data-removed={vmRemoved(o) || undefined}
              aria-rowindex={w.start + i + 2}
              className={cx(
                vmRemoved(o) && '[&>td]:text-ink-muted [&_bdi]:opacity-70',
                p.selected.has(o.id) && TR_SELECTED,
              )}
            >
              {specs.map((c) => {
                if (c.id === 'select')
                  return (
                    <td key={c.id} className={TD}>
                      <SelectBox o={o} p={p} />
                    </td>
                  );
                if (c.id === 'device')
                  return (
                    <td key={c.id} className={cx(TD, PINNED_END, 'overflow-hidden')}>
                      <DeviceOrPromote o={o} p={p} />
                    </td>
                  );
                return (
                  <td key={c.id} data-col={c.id} className={cx(TD, 'overflow-hidden')}>
                    {cellOf(c.id as VmColumn, o)}
                  </td>
                );
              })}
            </tr>
          ))}
          {w.padEnd > 0 && (
            <tr aria-hidden style={{ height: w.padEnd }}>
              <td colSpan={span} />
            </tr>
          )}
        </tbody>
      </table>
      <MoreRow loading={p.loadingMore} />
    </div>
  );
}

/** Phone: one card per VM (name, power, host, worst condition, Promote), windowed as the table. */
export function VmCards(p: Common) {
  const ti = useInfraT();
  const step = VM_CARD_HEIGHT + VM_CARD_GAP;
  const w = useWindowAndPrefetch(p, step, 0);
  const visible = p.rows.slice(w.start, w.end);
  return (
    <div
      ref={w.ref}
      onScroll={w.onScroll}
      data-testid="vm-cards"
      className="overflow-y-auto overflow-x-hidden"
      style={{ height: p.height }}
    >
      <div style={{ height: w.padStart }} aria-hidden />
      <ul className="m-0 grid list-none p-0" style={{ gap: VM_CARD_GAP }}>
        {visible.map((o) => (
          <li
            key={o.id}
            data-testid="vm-card"
            data-id={o.id}
            data-removed={vmRemoved(o) || undefined}
            style={{ height: VM_CARD_HEIGHT }}
            className={cx(
              'grid min-w-0 grid-rows-[auto_auto_auto_1fr] gap-1.5 overflow-hidden rounded-xl bg-surface px-4 py-3 shadow-card',
              vmRemoved(o) && 'text-ink-muted',
              p.selected.has(o.id) && 'ring-2 ring-accent',
            )}
          >
            <div className="flex min-w-0 items-center gap-2">
              {p.admin && <SelectBox o={o} p={p} />}
              <span className="min-w-0 flex-1">
                <NameCell o={o} />
              </span>
              <StatusBadge status={o.status} />
            </div>
            <div className="flex min-w-0 items-center gap-2 text-sm">
              <PowerCell o={o} />
              {o.host && (
                <>
                  <span className="text-ink-subtle">·</span>
                  <span className="min-w-0 flex-1 truncate">
                    <span className="text-ink-muted">{ti('s1.col.host')}: </span>
                    <bdi dir="auto">{o.host.name}</bdi>
                  </span>
                </>
              )}
            </div>
            <div className="min-w-0 overflow-hidden">
              <ConditionBadges o={o} max={1} />
            </div>
            <div className="flex items-end justify-end">
              <DeviceOrPromote o={o} p={p} />
            </div>
          </li>
        ))}
      </ul>
      <div style={{ height: w.padEnd }} aria-hidden />
      <MoreRow loading={p.loadingMore} />
    </div>
  );
}
