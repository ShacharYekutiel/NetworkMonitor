// [infra-S1] The VM list (`/infra/vms`; design § 6.2, architecture § IT.6.10): the virtual
// machines of every visible vCenter from `GET /api/infra/objects`, filtered, sorted and paged by
// the server, windowed rows, per-row condition states, "no longer exists" rows, Promote (admins).
// Filters / sort / hidden columns follow the account (`infra.vms.view`), column order and widths
// too (`table.infra-vms`). While `infra_virtualization` is OFF the page says so and loads nothing.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import {
  keepPreviousData,
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';
import { isApiError } from '../../api/client';
import {
  PROMOTE_MAX,
  qkVsphere,
  vsphereApi,
  type InfraObject,
  type ObjectPage,
} from '../../api/infraVsphere';
import type { WsMessage } from '../../api/types';
import { Banner, EmptyState } from '../../components/kit';
import { ColumnsMenu, useColumnLayout } from '../../components/kitTable';
import { ServerStackIcon } from '../../components/icons';
import { Button, Card, ErrorBox, Loading, PageHeader, buttonClass } from '../../components/ui';
import { promoteTarget, type PromoteTarget } from '../../components/infra/vsphere/PromoteEntry';
import { PromoteDialog } from '../../components/infra/vsphere/PromoteDialog';
import { VmFilterBar } from '../../components/infra/vsphere/VmFilters';
import { VM_COLUMN_SPECS, VmCards, VmTable } from '../../components/infra/vsphere/VmList';
import {
  DEFAULT_HIDDEN,
  DEFAULT_VIEW,
  EMPTY_FILTERS,
  REQUIRED_COLUMNS,
  VMS_TABLE_ID,
  VMS_VIEW_PREF,
  VM_COLUMNS,
  buildObjectQuery,
  COLUMN_SORT,
  filtersFromSearch,
  hasFilters,
  nextSort,
  normalizeView,
  promotable,
  storedView,
  type VmColumn,
  type VmFilters,
  type VmView,
} from '../../components/infra/vsphere/vmView';
import { useAuth } from '../../hooks/auth';
import { useFillHeight } from '../../hooks/fillHeight';
import { useInfraFeature } from '../../hooks/infraFeatures';
import { useLiveMessages } from '../../hooks/live';
import { useMinWidth } from '../../hooks/media';
import { useAccountPref } from '../../hooks/prefs';
import { useInfraT } from '../../i18n/infra';
import { formatNumber } from '../../lib/format';
import { INFRA_FEATURES_ANCHOR } from '../../lib/infraFeatures';

/** Phone layout (owner rule 6): cards at ≤ 640 px. */
export const VM_CARDS_MAX_WIDTH = 640;
const INVENTORY_FRAME = `infra.inventory` as WsMessage['type']; // template literal: not an i18n key
/** Inventory frames are debounced by the server (≥ 5 s per binding); a short local one merges bursts. */
const LIVE_REFETCH_MS = 1000;

export function VmFeatureOff() {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  return (
    <div data-testid="vms-feature-off">
      <EmptyState
        icon={ServerStackIcon}
        title={ti('s1.vms.off')}
        actions={
          isAdmin ? (
            <Link
              to={`/settings?tab=features#${INFRA_FEATURES_ANCHOR}`}
              className={buttonClass('primary')}
            >
              {ti('s1.vms.offAdmin')}
            </Link>
          ) : undefined
        }
      >
        {ti('s1.vms.offBody')}
        {!isAdmin && (
          <>
            {' '}
            <span className="text-ink-subtle">{ti('s1.vms.offViewer')}</span>
          </>
        )}
      </EmptyState>
    </div>
  );
}

const featureOff = (e: unknown) => isApiError(e) && e.code === 'feature_disabled';

/** The route: the page while `infra_virtualization` is ON, the feature-off page otherwise. */
export function VmListRoute() {
  const { on, loaded } = useInfraFeature('infra_virtualization');
  if (!loaded) return <Loading />;
  return on ? <VmListPage /> : <VmFeatureOff />;
}

function useVmView() {
  return useAccountPref<VmView>(VMS_VIEW_PREF, DEFAULT_VIEW, {
    normalize: normalizeView,
    toStored: storedView,
  });
}

export function VmListPage() {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const phone = !useMinWidth(VM_CARDS_MAX_WIDTH + 1);
  const [params] = useSearchParams();
  const [view, setView] = useVmView();
  // the account's filters, then those of the address (a link from a vCenter or host page)
  const [filters, setFiltersState] = useState<VmFilters>(() =>
    filtersFromSearch(params, view.filters),
  );
  const [q, setQ] = useState(() => params.get('q') ?? ''); // [idea-S2] a link from Find
  const sort = view.sort;

  const setFilters = useCallback(
    (f: VmFilters) => {
      setFiltersState(f);
      setView((v) => (JSON.stringify(v.filters) === JSON.stringify(f) ? v : { ...v, filters: f }));
    },
    [setView],
  );

  const sources = useQuery({
    queryKey: qkVsphere.sources,
    queryFn: vsphereApi.sources,
    staleTime: 60_000,
  });
  const sourceItems = useMemo(() => sources.data?.items ?? [], [sources.data]);

  const query = useMemo(() => buildObjectQuery(filters, q, sort), [filters, q, sort]);
  const resetKey = JSON.stringify(query);
  const list = useInfiniteQuery({
    queryKey: qkVsphere.objects(query),
    queryFn: ({ pageParam }) =>
      vsphereApi.objects(
        pageParam ? { ...query, cursor: pageParam } : { ...query, facets: 'true' },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last: ObjectPage) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
  const first = list.data?.pages[0];
  const rows = useMemo(() => {
    const seen = new Set<number>();
    const out: InfraObject[] = [];
    for (const p of list.data?.pages ?? [])
      for (const o of p.items)
        if (!seen.has(o.id)) {
          seen.add(o.id);
          out.push(o);
        }
    return out;
  }, [list.data]);

  // live refresh: frames of the vCenters shown (only sockets subscribed to `bindings:<id>`)
  const topicIds = (
    filters.source !== null ? [filters.source] : sourceItems.map((s) => s.binding_id)
  ).join(',');
  const liveTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useLiveMessages(
    [INVENTORY_FRAME],
    () => {
      clearTimeout(liveTimer.current);
      liveTimer.current = setTimeout(() => {
        void qc.invalidateQueries({ queryKey: qkVsphere.all });
      }, LIVE_REFETCH_MS);
    },
    topicIds ? `bindings:${topicIds}` : null,
  );
  useEffect(() => () => clearTimeout(liveTimer.current), []);

  // selection (admins): promotable rows of the current query, ≤ 100 per promotion
  const [selected, setSelected] = useState<Map<number, InfraObject>>(new Map());
  useEffect(() => setSelected(new Map()), [resetKey]);
  const selectedIds = useMemo(() => new Set(selected.keys()), [selected]);
  const onSelect = useCallback((o: InfraObject, on: boolean) => {
    setSelected((m) => {
      const n = new Map(m);
      if (on) n.set(o.id, o);
      else n.delete(o.id);
      return n;
    });
  }, []);
  const selectable = useMemo(() => rows.filter(promotable), [rows]);
  const allSelected = selectable.length > 0 && selectable.every((o) => selected.has(o.id));
  const onSelectAll = (on: boolean) =>
    setSelected(on ? new Map(selectable.map((o) => [o.id, o])) : new Map());
  const [promote, setPromote] = useState<PromoteTarget[] | null>(null);
  const chosen = [...selected.values()];
  const mixed = new Set(chosen.map((o) => o.binding_id)).size > 1;
  const tooMany = chosen.length > PROMOTE_MAX;

  // columns: order / widths in `table.infra-vms`, hidden ones in `infra.vms.view`
  const specs = useMemo(
    () => [
      VM_COLUMN_SPECS.select,
      ...VM_COLUMNS.map((c) => VM_COLUMN_SPECS[c]),
      VM_COLUMN_SPECS.device,
    ],
    [],
  );
  const layout = useColumnLayout(VMS_TABLE_ID, specs);
  const labelOf = useCallback((id: string) => ti(`s1.col.${id}`), [ti]);
  const shown = layout.columns
    .map((c) => c.id)
    .filter(
      (id): id is VmColumn =>
        (VM_COLUMNS as readonly string[]).includes(id) && !view.hidden.includes(id),
    );

  const { ref: fillRef, height } = useFillHeight<HTMLDivElement>(phone ? 360 : 320, [
    phone,
    !!first?.stale,
    selected.size > 0,
  ]);

  const clearAll = () => {
    setQ('');
    setFilters(EMPTY_FILTERS);
  };

  if (featureOff(list.error) || featureOff(sources.error)) return <VmFeatureOff />;

  const total = first?.total ?? 0;
  const filtered = hasFilters(filters, q);
  const common = {
    rows,
    hasMore: !!list.hasNextPage,
    loadingMore: list.isFetchingNextPage,
    fetchMore: () => void list.fetchNextPage(),
    admin: isAdmin,
    selected: selectedIds,
    onSelect,
    onPromote: (o: InfraObject) => setPromote([promoteTarget(o)]),
    height,
    resetKey,
  };

  return (
    <div data-testid="vm-list-page">
      <PageHeader
        title={ti('s1.vms.title')}
        subtitle={ti('s1.vms.subtitle')}
        meta={
          first ? (
            <span data-testid="vm-total" data-capped={first.capped || undefined} aria-live="polite">
              {first.capped
                ? ti('s1.vms.capped', { n: formatNumber(total, 0) })
                : ti('s1.vms.total', { count: total, n: formatNumber(total, 0) })}
            </span>
          ) : undefined
        }
      />
      <div className="grid gap-4">
        <Card bodyClassName="px-[22px] py-4">
          <VmFilterBar
            compact={phone}
            names={{
              host: rows.find((o) => o.host?.ref === filters.host)?.host?.name ?? null,
              cluster: rows.find((o) => o.cluster?.ref === filters.cluster)?.cluster?.name ?? null,
            }}
            filters={filters}
            onChange={setFilters}
            q={q}
            onQ={setQ}
            sources={sourceItems}
            facets={first?.facets ?? null}
            onClear={clearAll}
          />
        </Card>

        {first?.stale && (
          <Banner tone="warn" title={ti('s1.vms.stale')}>
            <span data-testid="vm-stale">{ti('s1.vms.staleBody')}</span>
          </Banner>
        )}

        {isAdmin && selected.size > 0 && (
          <div
            data-testid="vm-bulk"
            className="flex flex-wrap items-center gap-3 rounded-xl bg-ink px-4 py-2.5 text-sm text-surface"
          >
            <span className="font-medium">{ti('s1.selected', { count: selected.size })}</span>
            <Button
              size="sm"
              variant="primary"
              data-testid="vm-bulk-promote"
              disabled={tooMany || mixed}
              onClick={() => setPromote(chosen.map(promoteTarget))}
            >
              {ti('s1.promoteSel', { count: selected.size })}
            </Button>
            <button
              type="button"
              data-testid="vm-bulk-clear"
              onClick={() => setSelected(new Map())}
              className="h-8 rounded-full px-3 font-medium hover:bg-white/10"
            >
              {ti('s1.clearSel')}
            </button>
            {(tooMany || mixed) && (
              <span data-testid="vm-bulk-why" className="opacity-80">
                {tooMany ? ti('s1.selMax', { max: PROMOTE_MAX }) : ti('s1.selMixed')}
              </span>
            )}
          </div>
        )}

        <Card
          bodyClassName="p-0"
          title={
            <span className="text-[14px] font-medium text-ink-muted">{ti('s1.vms.title')}</span>
          }
          actions={
            !phone ? (
              <ColumnsMenu
                layout={layout}
                labelOf={labelOf}
                visible={(id) => !view.hidden.includes(id)}
                onVisible={(id, on) => {
                  if (REQUIRED_COLUMNS.includes(id as VmColumn)) return;
                  setView((v) => ({
                    ...v,
                    hidden: on ? v.hidden.filter((x) => x !== id) : [...new Set([...v.hidden, id])],
                  }));
                }}
                onReset={() => setView((v) => ({ ...v, hidden: DEFAULT_HIDDEN }))}
                testId="vm-columns"
              />
            ) : undefined
          }
        >
          <div ref={fillRef}>
            {list.isLoading ? (
              <Loading />
            ) : list.error ? (
              <div className="p-4">
                <ErrorBox error={list.error} />
              </div>
            ) : rows.length === 0 ? (
              <div data-testid="vm-empty" data-filtered={filtered || undefined}>
                <EmptyState
                  icon={ServerStackIcon}
                  title={filtered ? ti('s1.vms.noMatch') : ti('s1.vms.empty')}
                  actions={
                    filtered ? <Button onClick={clearAll}>{ti('s1.f.clear')}</Button> : undefined
                  }
                >
                  {filtered ? ti('s1.vms.noMatchBody') : ti('s1.vms.emptyBody')}
                </EmptyState>
              </div>
            ) : phone ? (
              <div className="bg-surface-sunken p-2">
                <VmCards {...common} />
              </div>
            ) : (
              <VmTable
                {...common}
                layout={layout}
                columns={shown}
                labelOf={labelOf}
                sort={sort}
                onSort={(c) => {
                  const field = COLUMN_SORT[c];
                  if (field) setView((v) => ({ ...v, sort: nextSort(v.sort, field) }));
                }}
                onSelectAll={onSelectAll}
                allSelected={allSelected}
              />
            )}
          </div>
        </Card>
      </div>
      {promote && (
        <PromoteDialog
          targets={promote}
          onClose={() => setPromote(null)}
          onDone={() => {
            setSelected(new Map());
            void qc.invalidateQueries({ queryKey: qkVsphere.all });
          }}
        />
      )}
    </div>
  );
}
