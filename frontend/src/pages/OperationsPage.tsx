// [ops] My operations history (architecture § 18.8 "History page"): every own operation, also the
// dismissed ones, with filters (state, kind, time, text, dismissed, [ops-sched] origin), paging,
// and the detail view `/operations/:id` (a side panel over the list) with the params, counters,
// timestamps, error, the stored failures ("details of N of M") and the actions of the panel card.
import { useMemo, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useLocation, useNavigate, useParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import {
  isActiveState,
  OPERATION_KINDS,
  OPERATION_STATES,
  opsApi,
  qkOps,
  type DismissedFilter,
  type Operation,
  type OperationHistoryFilters,
  type OperationKind,
  type OperationState,
} from '../api/operations';
import { isApiError } from '../api/client';
import { useOperation, useOperationFailures } from '../hooks/operations';
import { useDebounced } from '../components/alerts/ExistingProblems';
import { ActivityIcon } from '../components/icons';
import { EmptyState, FilterChips, Popover, ToggleChip } from '../components/kit';
import {
  ColumnsMenu,
  DataTable,
  labelOf,
  useDataTable,
  type DataColumn,
} from '../components/kitTable';
import { Drawer } from '../components/Drawer';
import { Pagination } from '../components/Pagination';
import { OperationActions } from '../components/operations/OperationCard';
import { ImportOperationResult } from '../components/operations/OperationResults';
import { ApplyOperationResult, useDeviceTemplates } from '../components/Templates';
import {
  OperationBar,
  OperationCounters,
  OperationError,
  OperationFileNote,
  OperationWarnings,
  OperationProgressLine,
  OperationStateBadge,
} from '../components/operations/OperationProgress';
import {
  Button,
  Card,
  Checkbox,
  cx,
  ErrorBox,
  Field,
  Input,
  KeyValue,
  Loading,
  PageHeader,
  TAG,
  TAG_TONE,
} from '../components/ui';
import { formatDateTime, formatDuration, formatNumber } from '../lib/format';
import { paramValue } from '../lib/opParams';
import { localToIso } from '../lib/logs';
import {
  countersLine,
  elapsedSeconds,
  operationErrorMessage,
  operationTitle,
  progressText,
  stoppedText,
  targetName,
} from '../lib/operations';

const PAGE_SIZE = 50;
const FAILURES_PAGE = 100;

type Filters = {
  states: OperationState[];
  kinds: OperationKind[];
  from: string;
  to: string;
  q: string;
  dismissed: DismissedFilter;
  origin: '' | 'user' | 'schedule';
};
const NO_FILTERS: Filters = {
  states: [],
  kinds: [],
  from: '',
  to: '',
  q: '',
  dismissed: 'include',
  origin: '',
};

/** The i18n key of a kind's plain name (dots are key separators). */
export const kindNameKey = (k: OperationKind) => `opsHistory.kindName.${k.replace(/[._]/g, '-')}`;

/** `from` after `to` (the server answers 422; the page says it in place). */
export function rangeInvalid(from: string | null, to: string | null): boolean {
  return !!from && !!to && Date.parse(from) > Date.parse(to);
}

export function historyQuery(f: Filters, q: string, page: number): OperationHistoryFilters {
  return {
    state: f.states.length ? f.states : undefined,
    kind: f.kinds.length ? f.kinds : undefined,
    origin: f.origin ? [f.origin] : undefined,
    from: localToIso(f.from) ?? undefined,
    to: localToIso(f.to) ?? undefined,
    q: q.trim().slice(0, 200) || undefined,
    dismissed: f.dismissed,
    page,
    page_size: PAGE_SIZE,
  };
}

function Num({ n }: { n: number }) {
  return (
    <span className="num" dir="ltr">
      {formatNumber(n, 0)}
    </span>
  );
}

function ProgressCell({ op }: { op: Operation }) {
  const { t } = useTranslation();
  if (isActiveState(op.state))
    return (
      <div className="grid min-w-[120px] gap-1">
        <OperationBar op={op} label={operationTitle(t, op)} />
        <span className="text-[12.5px] text-ink-muted">
          {op.state === 'queued' ? t('operations.waiting') : progressText(t, op)}
        </span>
      </div>
    );
  const line = countersLine(t, op);
  const text = (
    <span className={cx('text-[13px]', op.failures_total > 0 && 'text-status-down')}>
      {line || progressText(t, op) || '—'}
    </span>
  );
  // an export: until when its file can be downloaded, or that it is gone (backlog-1.9.1 § 6)
  if (!op.file) return text;
  return (
    <div className="grid gap-0.5">
      {text}
      <OperationFileNote op={op} />
    </div>
  );
}

function columns(t: TFunction, open: (op: Operation) => void): DataColumn<Operation>[] {
  return [
    {
      id: 'operation',
      label: t('opsHistory.col.operation'),
      minWidth: 200,
      wrap: true,
      cell: (op) => (
        <span className="inline-flex flex-wrap items-center gap-1.5">
          <bdi dir="auto" className="font-medium">
            {operationTitle(t, op)}
          </bdi>
          {op.origin === 'schedule' && (
            <span className={cx(TAG, TAG_TONE.neutral)}>{t('operations.scheduledTag')}</span>
          )}
          {op.dismissed && (
            <span className={cx(TAG, TAG_TONE.neutral)} data-testid="ops-dismissed-tag">
              {t('opsHistory.dismissedTag')}
            </span>
          )}
        </span>
      ),
    },
    {
      id: 'target',
      label: t('opsHistory.col.target'),
      width: 160,
      title: (op) => targetName(op) ?? undefined,
      cell: (op) => <bdi dir="auto">{targetName(op) ?? '—'}</bdi>,
    },
    {
      id: 'state',
      label: t('opsHistory.col.state'),
      width: 170,
      cell: (op) => <OperationStateBadge state={op.state} />,
    },
    {
      id: 'progress',
      label: t('opsHistory.col.progress'),
      minWidth: 160,
      wrap: true,
      cell: (op) => <ProgressCell op={op} />,
    },
    {
      id: 'started',
      label: t('opsHistory.col.started'),
      width: 150,
      cell: (op) => (
        <span className="num" dir="ltr">
          {formatDateTime(op.started_at ?? op.created_at)}
        </span>
      ),
    },
    {
      id: 'finished',
      label: t('opsHistory.col.finished'),
      width: 150,
      cell: (op) => (
        <span className="num" dir="ltr">
          {op.finished_at ? formatDateTime(op.finished_at) : '—'}
        </span>
      ),
    },
    {
      id: 'duration',
      label: t('opsHistory.col.duration'),
      width: 100,
      numeric: true,
      cell: (op) => formatDuration(elapsedSeconds(op)),
    },
    {
      id: 'actions',
      label: t('opsHistory.col.actions'),
      pin: 'end',
      fixed: true,
      width: 96,
      cell: (op) => (
        <Button
          size="sm"
          variant="ghost"
          onClick={(e) => {
            e.stopPropagation();
            open(op);
          }}
          aria-label={t('opsHistory.openDetails', { title: operationTitle(t, op) })}
          data-testid="ops-open"
        >
          {t('operations.details')}
        </Button>
      ),
    },
  ];
}

function KindFilter({
  value,
  onChange,
}: {
  value: OperationKind[];
  onChange: (v: OperationKind[]) => void;
}) {
  const { t } = useTranslation();
  const names = OPERATION_KINDS.map((k) => ({ k, name: t(kindNameKey(k)) })).sort((a, b) =>
    a.name.localeCompare(b.name),
  );
  return (
    <Popover
      label={t('opsHistory.filter.kind')}
      testId="ops-filter-kind-panel"
      button={
        <span data-testid="ops-filter-kind">
          {t('opsHistory.filter.kind')}
          {value.length > 0 && (
            <span className="num ms-1.5" dir="ltr">
              ({value.length})
            </span>
          )}
        </span>
      }
    >
      <div
        role="group"
        aria-label={t('opsHistory.filter.kind')}
        className="grid max-h-[50vh] gap-1.5 overflow-y-auto"
      >
        {names.map(({ k, name }) => (
          <Checkbox
            key={k}
            label={name}
            checked={value.includes(k)}
            onChange={(on) => onChange(on ? [...value, k] : value.filter((x) => x !== k))}
          />
        ))}
      </div>
      {value.length > 0 && (
        <button
          type="button"
          className="mt-3 text-[13px] font-medium text-accent-ink hover:underline"
          onClick={() => onChange([])}
        >
          {t('opsHistory.filter.allKinds')}
        </button>
      )}
    </Popover>
  );
}

/** The stored failures of one operation, paged; says when only some have details. */
function Failures({ op }: { op: Operation }) {
  const { t } = useTranslation();
  const [page, setPage] = useState(1);
  const q = useOperationFailures(op.failures_stored > 0 ? op.id : null, page, FAILURES_PAGE);
  if (op.failures_total <= 0) return null;
  return (
    <section className="grid gap-2" data-testid="ops-failures" aria-labelledby={`ops-f-${op.id}`}>
      <h3 id={`ops-f-${op.id}`} className="m-0 text-[15px] font-semibold">
        {t('opsHistory.failures', { count: op.failures_total })}
      </h3>
      {op.failures_stored < op.failures_total && (
        <p className="m-0 text-[13px] text-ink-muted" data-testid="ops-failures-partial">
          {op.failures_stored > 0
            ? t('opsHistory.detailsOf', {
                stored: formatNumber(op.failures_stored, 0),
                total: formatNumber(op.failures_total, 0),
              })
            : t('opsHistory.noDetails')}
        </p>
      )}
      {q.isLoading && <Loading />}
      {q.error && <ErrorBox error={new Error(operationErrorMessage(t, q.error))} />}
      {q.data && q.data.items.length > 0 && (
        <ol className="m-0 grid list-none gap-0 p-0 text-[13.5px]">
          {q.data.items.map((f) => (
            <li
              key={f.seq}
              className="grid gap-0.5 border-b border-line py-2 last:border-b-0"
              data-testid="ops-failure"
            >
              <span className="flex flex-wrap items-baseline gap-x-2">
                <span className="num text-ink-subtle" dir="ltr">
                  {f.seq}
                </span>
                <bdi dir="auto" className="font-medium">
                  {f.item.name}
                </bdi>
                <code className="text-[12px] text-ink-muted" dir="ltr">
                  {f.code}
                </code>
              </span>
              {f.message && (
                <span dir="auto" className="break-words text-status-down">
                  {f.message}
                </span>
              )}
            </li>
          ))}
        </ol>
      )}
      {q.data && q.data.total > FAILURES_PAGE && (
        <Pagination page={page} pageSize={FAILURES_PAGE} total={q.data.total} onPage={setPage} />
      )}
    </section>
  );
}

/** The detail view of one operation (`/operations/:id`). */
export function OperationDetail({ id, onNavigate }: { id: number; onNavigate?: () => void }) {
  const { t, i18n } = useTranslation();
  const q = useOperation(id);
  const templates = useDeviceTemplates();
  if (q.isLoading) return <Loading />;
  if (q.error)
    return isApiError(q.error) && q.error.code === 'not_found' ? (
      <p className="m-0 text-sm" data-testid="ops-detail-missing">
        {t('opsHistory.notFound')}
      </p>
    ) : (
      <ErrorBox error={new Error(operationErrorMessage(t, q.error))} />
    );
  const op = q.data;
  if (!op) return null;
  const active = isActiveState(op.state);
  const stopped = stoppedText(t, op);
  const params = Object.entries(op.params);
  return (
    <div className="grid gap-4" data-testid="ops-detail" data-op-state={op.state}>
      <div className="flex flex-wrap items-center gap-2">
        <OperationStateBadge state={op.state} />
        {op.origin === 'schedule' && (
          <span className={cx(TAG, TAG_TONE.neutral)}>{t('operations.scheduledTag')}</span>
        )}
        {op.dismissed && (
          <span className={cx(TAG, TAG_TONE.neutral)}>{t('opsHistory.dismissedTag')}</span>
        )}
      </div>
      {active && (
        <div className="grid gap-1.5">
          <OperationBar op={op} label={operationTitle(t, op)} />
          <OperationProgressLine op={op} />
        </div>
      )}
      <OperationCounters op={op} />
      {stopped && <p className="m-0 text-[13px]">{stopped}</p>}
      <OperationError op={op} />
      <OperationWarnings op={op} />
      <OperationActions op={op} onNavigate={onNavigate} dismiss />
      <KeyValue
        className="border-t border-line pt-3.5"
        items={[
          { k: t('opsHistory.kind'), v: t(kindNameKey(op.kind)) },
          {
            k: t('opsHistory.col.target'),
            v: <bdi dir="auto">{targetName(op) ?? '—'}</bdi>,
          },
          {
            k: t('opsHistory.created'),
            v: <span dir="ltr">{formatDateTime(op.created_at)}</span>,
          },
          {
            k: t('opsHistory.col.started'),
            v: <span dir="ltr">{op.started_at ? formatDateTime(op.started_at) : '—'}</span>,
          },
          {
            k: t('opsHistory.col.finished'),
            v: <span dir="ltr">{op.finished_at ? formatDateTime(op.finished_at) : '—'}</span>,
          },
          { k: t('opsHistory.col.duration'), v: formatDuration(elapsedSeconds(op)) },
          ...(op.progress.unit
            ? [
                {
                  k: t('opsHistory.progress'),
                  v: progressText(t, op) || <Num n={op.progress.done} />,
                },
              ]
            : []),
          ...params.map(([k, v]) => ({
            k: t(`opsHistory.param.${k}`, { defaultValue: k }),
            v: (
              <bdi dir="auto">
                {paramValue(t, op, k, v, { templates: templates.data, lang: i18n.language })}
              </bdi>
            ),
          })),
        ]}
      />
      {/* the old result lists of these kinds, with the old components */}
      {!active && op.kind === 'template.apply' && op.results_total > 0 && (
        <ApplyOperationResult op={op} />
      )}
      {!active && op.kind === 'discovery.import' && op.results_total > 0 && (
        <ImportOperationResult op={op} templates={templates.data} />
      )}
      <Failures op={op} />
    </div>
  );
}

export function OperationsPage() {
  const { t } = useTranslation();
  const { id: idParam } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const openId = idParam && /^\d+$/.test(idParam) ? Number(idParam) : null;
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [page, setPage] = useState(1);
  const qText = useDebounced(filters.q, 300);
  const set = (p: Partial<Filters>) => {
    setFilters((f) => ({ ...f, ...p }));
    setPage(1);
  };
  const query = historyQuery(filters, qText, page);
  const badRange = rangeInvalid(query.from ?? null, query.to ?? null);
  const list = useQuery({
    queryKey: qkOps.history(query),
    queryFn: () => opsApi.history(query),
    placeholderData: keepPreviousData,
    enabled: !badRange,
  });
  const open = (op: Operation) => navigate(`/operations/${op.id}${location.search}`);
  const close = () => navigate(`/operations${location.search}`);
  const cols = useMemo(() => columns(t, open), [t, location.search]); // eslint-disable-line react-hooks/exhaustive-deps
  const layout = useDataTable('operations', cols);
  const [hidden, setHidden] = useState<string[]>([]);
  const shown = layout.columns.filter((c) => !hidden.includes(c.id));
  const filtered =
    filters.states.length > 0 ||
    filters.kinds.length > 0 ||
    !!filters.from ||
    !!filters.to ||
    !!filters.q.trim() ||
    filters.dismissed !== 'include' ||
    !!filters.origin;
  const items = list.data?.items ?? [];
  const detail = useOperation(openId);
  const toggleState = (s: OperationState, on: boolean) =>
    set({ states: on ? [...filters.states, s] : filters.states.filter((x) => x !== s) });

  return (
    <div className="space-y-4">
      <PageHeader title={t('opsHistory.title')} subtitle={t('opsHistory.subtitle')} />
      <Card bodyClassName="px-5 py-4">
        <div className="grid gap-3" data-testid="ops-filters">
          <div
            role="group"
            aria-label={t('opsHistory.filter.state')}
            className="flex flex-wrap gap-2"
            data-testid="ops-filter-state"
          >
            {OPERATION_STATES.map((s) => (
              <ToggleChip
                key={s}
                checked={filters.states.includes(s)}
                onChange={(on) => toggleState(s, on)}
                label={s === 'queued' ? t('operations.waiting') : t(`operations.state.${s}`)}
              />
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <KindFilter value={filters.kinds} onChange={(kinds) => set({ kinds })} />
            <FilterChips
              label={t('opsHistory.filter.dismissed')}
              testId="ops-filter-dismissed"
              value={filters.dismissed}
              onChange={(v: DismissedFilter) => set({ dismissed: v })}
              options={(['include', 'exclude', 'only'] as const).map((v) => ({
                value: v,
                label: t(`opsHistory.dismissed.${v}`),
              }))}
            />
            <FilterChips
              label={t('opsHistory.filter.origin')}
              testId="ops-filter-origin"
              value={filters.origin || 'all'}
              onChange={(v: 'all' | 'user' | 'schedule') => set({ origin: v === 'all' ? '' : v })}
              options={(['all', 'user', 'schedule'] as const).map((v) => ({
                value: v,
                label: t(`opsHistory.origin.${v}`),
              }))}
            />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Field label={t('opsHistory.filter.from')}>
              <Input
                type="datetime-local"
                value={filters.from}
                onChange={(e) => set({ from: e.target.value })}
                dir="ltr"
                aria-invalid={badRange}
                data-testid="ops-filter-from"
              />
            </Field>
            <Field
              label={t('opsHistory.filter.to')}
              hint={
                badRange ? (
                  <span className="text-status-down" role="alert">
                    {t('opsHistory.filter.badRange')}
                  </span>
                ) : undefined
              }
            >
              <Input
                type="datetime-local"
                value={filters.to}
                onChange={(e) => set({ to: e.target.value })}
                dir="ltr"
                aria-invalid={badRange}
                data-testid="ops-filter-to"
              />
            </Field>
            <Field label={t('opsHistory.filter.search')}>
              <Input
                type="search"
                value={filters.q}
                maxLength={200}
                onChange={(e) => set({ q: e.target.value })}
                placeholder={t('opsHistory.filter.searchHint')}
                dir="auto"
                data-testid="ops-filter-q"
              />
            </Field>
          </div>
          {filtered && (
            <button
              type="button"
              onClick={() => set(NO_FILTERS)}
              className="justify-self-end text-[13px] font-medium text-accent-ink hover:underline"
              data-testid="ops-clear"
            >
              {t('common.clearFilters')}
            </button>
          )}
        </div>
      </Card>

      <Card
        bodyClassName="p-0"
        title={
          <span className="text-[14px] font-medium text-ink-muted" aria-live="polite">
            {list.data ? t('opsHistory.total', { count: list.data.total }) : ''}
          </span>
        }
        actions={
          <ColumnsMenu
            layout={layout}
            labelOf={(id) => labelOf(cols, id)}
            visible={(id) => !hidden.includes(id)}
            onVisible={(id, on) =>
              setHidden((h) => (on ? h.filter((x) => x !== id) : [...new Set([...h, id])]))
            }
            onReset={() => setHidden([])}
            testId="ops-columns"
          />
        }
      >
        {list.isLoading && <Loading />}
        {list.error && (
          <div className="m-3 grid gap-2">
            <ErrorBox error={new Error(operationErrorMessage(t, list.error))} />
            <Button size="sm" className="justify-self-start" onClick={() => void list.refetch()}>
              {t('common.retry')}
            </Button>
          </div>
        )}
        {list.data && items.length === 0 && (
          <EmptyState
            icon={ActivityIcon}
            title={filtered ? t('opsHistory.emptyFilter') : t('opsHistory.empty')}
            actions={
              filtered ? (
                <Button onClick={() => set(NO_FILTERS)}>{t('common.clearFilters')}</Button>
              ) : undefined
            }
          >
            <span data-testid="ops-empty">
              {filtered ? t('opsHistory.emptyFilterHint') : t('operations.empty')}
            </span>
          </EmptyState>
        )}
        {items.length > 0 && (
          <DataTable
            layout={layout}
            columns={shown}
            rows={items}
            rowKey={(op) => op.id}
            testId="ops"
            cardsWhenNarrow
            rowProps={(op) => ({
              'data-testid': 'ops-row',
              'data-op-id': op.id,
              'data-op-state': op.state,
              className: cx('cursor-pointer', openId === op.id && '[&>td]:bg-chip'),
              onClick: (e: React.MouseEvent) => {
                if ((e.target as Element).closest('a, button')) return;
                open(op);
              },
            })}
          />
        )}
        {list.data && list.data.total > PAGE_SIZE && (
          <div className="px-5 pb-4">
            <Pagination page={page} pageSize={PAGE_SIZE} total={list.data.total} onPage={setPage} />
          </div>
        )}
      </Card>

      <Drawer
        open={openId !== null}
        onClose={close}
        testId="ops-drawer"
        title={detail.data ? operationTitle(t, detail.data) : t('opsHistory.detailTitle')}
      >
        {openId !== null && <OperationDetail id={openId} />}
      </Drawer>
    </div>
  );
}
