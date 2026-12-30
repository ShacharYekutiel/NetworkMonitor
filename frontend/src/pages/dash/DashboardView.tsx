// [dash-D1] A dashboard in view mode (architecture § IT.2.2, § IT.2.3): the definition, the
// viewer's variables (`dashvars.<id>`), one batch data call, the grid. `/` shows the home
// dashboard (`dashboard.home`, default the Overview). The unmodified built-in Overview is today's
// page composition, not the grid: at `/` exactly today's page, at `/dashboards/<id>` the title bar
// above the same body (D1-F4b, data-model § [dash-D1] "How the Overview renders").
import { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../api/client';
import { dashApi, qkDash, type Dashboard, type DashboardDefinition } from '../../api/dashboards';
import { DashGrid } from '../../components/dash/DashGrid';
import { VariablesBar } from '../../components/dash/VariablesBar';
import { Revisions } from '../../components/dash/Revisions';
import { DashMenu } from '../../components/dash/DashMenu';
import type { WidgetCtx } from '../../components/dash/WidgetFrame';
import { widgetTitle } from '../../components/dash/widgetUtil';
import { EmptyState } from '../../components/kit';
import { DashboardIcon } from '../../components/icons';
import { useToast } from '../../components/toast';
import {
  Button,
  ConfirmDialog,
  ErrorBox,
  Loading,
  PageHeader,
  buttonClass,
  Chip,
  Notice,
  Select,
} from '../../components/ui';
import { noteOpened, useDashVars, useHomePref, useOrderPref } from '../../hooks/dashPrefs';
import { applyOrder } from './DashboardList';
import { useMinWidth } from '../../hooks/media';
import {
  useAllValuesClaim,
  useDashboardData,
  useDashboardLive,
} from '../../hooks/useDashboardData';
import { useInfraT } from '../../i18n/infra';
import { cleanMobile } from '../../lib/dashGrid';
import { useTranslation } from 'react-i18next';
import { DashboardPage } from '../Dashboard';

/** Below this width the grid is one column (architecture § IT.2.6). */
export const PHONE_MAX = 640;

function NotFoundPage() {
  const ti = useInfraT();
  return (
    <div data-testid="dash-gone">
      <EmptyState
        icon={DashboardIcon}
        title={ti('dash.notFound.title')}
        actions={
          <Link to="/dashboards" className={buttonClass('primary')}>
            {ti('dash.notFound.back')}
          </Link>
        }
      >
        {ti('dash.notFound.body')}
      </EmptyState>
    </div>
  );
}

/** The definition without one widget (its phone entries dropped too). */
export function withoutWidget(def: DashboardDefinition, id: string): DashboardDefinition {
  const widgets = def.widgets.filter((w) => w.id !== id);
  return { ...def, widgets, mobile: cleanMobile({ widgets, mobile: def.mobile }) };
}

function OwnerChip({ d }: { d: Dashboard }) {
  const ti = useInfraT();
  const label =
    d.owner.kind === 'team'
      ? ti('dash.owner.team', { name: d.owner.team_name })
      : ti(`dash.owner.${d.owner.kind}`);
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <Chip>{label}</Chip>
      {d.shared_all && <Chip>{ti('dash.sharedAll')}</Chip>}
    </span>
  );
}

/** The body of a dashboard: variables bar and grid, with the data of the viewer's variables. */
/**
 * [infra-F0] Until F0-06 turns the infrastructure views on, a dashboard copied from a template has
 * widgets answered `unavailable / needs_infra`; the backend refuses editing or duplicating it.
 */
export function infraLocked(
  data: { widgets: Record<string, { state: string; reason: string | null }> } | undefined,
) {
  return Object.values(data?.widgets ?? {}).some(
    (r) => r.state === 'unavailable' && r.reason === 'needs_infra',
  );
}

export function DashboardBody({
  d,
  phone,
  onInfraLocked,
}: {
  d: Dashboard;
  phone: boolean;
  onInfraLocked?: (locked: boolean) => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const toast = useToast();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [vars, chooseVar] = useDashVars(d.id);
  const [removing, setRemoving] = useState<string | null>(null);
  const values = useMemo(() => {
    const out: Record<string, number | null> = {};
    for (const v of d.definition.variables) out[v.key] = vars[v.key] ?? v.default;
    return out;
  }, [d.definition.variables, vars]);
  const requestVars = useMemo(
    () =>
      Object.fromEntries(
        Object.entries(values).filter((e): e is [string, number] => typeof e[1] === 'number'),
      ),
    [values],
  );
  const { data, query, refetchWidgets, setPage, pages, queryKey } = useDashboardData(
    d.id,
    d.revision,
    requestVars,
  );
  const locked = infraLocked(data);
  useEffect(() => onInfraLocked?.(locked), [locked, onInfraLocked]);
  const live = useDashboardLive({
    id: d.id,
    definition: d.definition,
    queryKey,
    data,
    refetchWidgets,
  });

  // the dashboard on screen at the click is sent (it is refreshed live; `useMutation` takes a new
  // `mutationFn` only in a passive effect, so reading `d` here could send the previous revision)
  const remove = useMutation({
    mutationFn: (a: { revision: number; name: string; definition: typeof d.definition }) =>
      dashApi.save(d.id, a.revision, { name: a.name, definition: a.definition }),
    onSuccess: (saved) => {
      qc.setQueryData(qkDash.one(d.id), saved);
      toast.push('success', ti('dash.removed'));
      setRemoving(null);
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'dashboard_changed') {
        toast.push('error', ti('dash.changedElsewhere'));
        void qc.invalidateQueries({ queryKey: qkDash.one(d.id) });
        setRemoving(null);
      }
    },
  });

  const ctx: WidgetCtx = {
    canEdit: d.rights.can_edit,
    variables: d.definition.variables,
    onEdit: (wid) => navigate(`/dashboards/${d.id}/edit?widget=${encodeURIComponent(wid)}`),
    onRemove: (wid) => setRemoving(wid),
    onRetry: (wid) => void refetchWidgets([wid]),
    phone,
    page: (wid) => pages[wid],
    onPage: setPage,
  };
  const removingWidget = d.definition.widgets.find((w) => w.id === removing);

  return (
    <>
      {live.stale && live.updatedAt && (
        <Notice tone="warning" className="mb-4">
          <span data-testid="dash-stale">
            {ti('dash.stale', {
              time: new Date(live.updatedAt).toLocaleTimeString(
                i18n.language === 'he' ? 'he-IL' : 'en-GB',
              ),
            })}
          </span>
        </Notice>
      )}
      <VariablesBar
        variables={d.definition.variables}
        values={values}
        resolved={data?.variables}
        onChange={chooseVar}
        phone={phone}
      />
      {query.error && !data ? (
        <div className="grid justify-items-start gap-3">
          <ErrorBox error={query.error} />
          <Button onClick={() => void query.refetch()}>{i18n.t('common.retry')}</Button>
        </div>
      ) : d.definition.widgets.length === 0 ? (
        <EmptyState
          icon={DashboardIcon}
          title={ti('dash.empty')}
          actions={
            d.rights.can_edit ? (
              <Link to={`/dashboards/${d.id}/edit`} className={buttonClass('primary')}>
                {ti('dash.emptyEdit')}
              </Link>
            ) : undefined
          }
        />
      ) : (
        <DashGrid definition={d.definition} data={data} ctx={ctx} phone={phone} />
      )}
      <ConfirmDialog
        open={!!removingWidget}
        title={ti('dash.w.remove')}
        message={ti('dash.w.removeConfirm', {
          name: removingWidget
            ? widgetTitle(removingWidget, data?.widgets[removingWidget.id], i18n.language) ||
              removingWidget.id
            : '',
        })}
        confirmLabel={ti('dash.w.remove')}
        busy={remove.isPending}
        error={remove.error}
        onConfirm={() =>
          removing &&
          remove.mutate({
            revision: d.revision,
            name: d.name,
            definition: withoutWidget(d.definition, removing),
          })
        }
        onClose={() => setRemoving(null)}
      />
    </>
  );
}

/** D1-F10: jump to another dashboard (the list in the account's `dashboard.order`). */
function DashSwitcher({ current }: { current: number }) {
  const ti = useInfraT();
  const navigate = useNavigate();
  const [order] = useOrderPref();
  const q = useQuery({ queryKey: qkDash.list(), queryFn: () => dashApi.list(), staleTime: 30_000 });
  const items = applyOrder(q.data?.items ?? [], order);
  if (items.length < 2) return null;
  return (
    <Select
      aria-label={ti('dash.list.title')}
      data-testid="dash-switcher"
      className="!w-auto max-w-[240px]"
      value={current}
      onChange={(e) => navigate(`/dashboards/${e.target.value}`)}
    >
      {items.map((x) => (
        <option key={x.id} value={x.id}>
          {x.owner.kind === 'builtin' ? ti('dash.overview') : x.name}
        </option>
      ))}
    </Select>
  );
}

/** The page header of a dashboard: name, owner, Edit / Duplicate / Set as home. */
function DashHeader({ d, locked = false }: { d: Dashboard; locked?: boolean }) {
  const ti = useInfraT();
  const toast = useToast();
  const navigate = useNavigate();
  const [home, setHome] = useHomePref();
  const builtin = d.owner.kind === 'builtin';
  const name = builtin ? ti('dash.overview') : d.name;
  const isHome = builtin ? home === 'overview' : home === d.id;
  const [revs, setRevs] = useState(false);
  const dup = useMutation({
    mutationFn: (copyName: string) => dashApi.duplicate(d.id, { name: copyName }),
    onSuccess: (c) => {
      toast.push('success', ti('dash.duplicated', { name: c.name }));
      navigate(`/dashboards/${c.id}/edit`);
    },
  });
  return (
    <>
      <PageHeader
        back={false}
        title={<span dir="auto">{name}</span>}
        meta={<OwnerChip d={d} />}
        actions={
          <>
            {d.rights.can_edit &&
              (locked ? (
                <Button
                  variant="primary"
                  disabled
                  title={ti('dash.view.infraLocked')}
                  data-testid="dash-edit"
                >
                  {ti('dash.edit')}
                </Button>
              ) : (
                <Link
                  to={`/dashboards/${d.id}/edit`}
                  className={buttonClass('primary')}
                  data-testid="dash-edit"
                >
                  {ti('dash.edit')}
                </Link>
              ))}
            <Button
              busy={dup.isPending}
              disabled={locked}
              title={locked ? ti('dash.view.infraLocked') : undefined}
              onClick={() => dup.mutate(ti('dash.copyName', { name }))}
              data-testid="dash-duplicate"
            >
              {builtin ? ti('dash.duplicateToEdit') : ti('dash.duplicate')}
            </Button>
            <DashSwitcher current={d.id} />
            {!builtin && <DashMenu d={d} />}
            {d.rights.can_edit && !builtin && (
              <Button variant="ghost" onClick={() => setRevs(true)} data-testid="dash-revisions">
                {ti('dash.rev.open')}
              </Button>
            )}
            {isHome ? (
              <span className="text-sm text-ink-muted" data-testid="dash-is-home">
                {ti('dash.isHome')}
              </span>
            ) : (
              <Button
                variant="ghost"
                data-testid="dash-set-home"
                onClick={() => setHome(builtin ? null : d.id)}
              >
                {ti('dash.setHome')}
              </Button>
            )}
          </>
        }
      />
      {locked && (
        <div data-testid="dash-infra-locked">
          <Notice tone="info" className="mb-4">
            {ti('dash.view.infraLocked')}
          </Notice>
        </div>
      )}
      <ErrorBox error={dup.error} className="mb-4" />
      {revs && <Revisions d={d} onClose={() => setRevs(false)} />}
    </>
  );
}

/** `/dashboards/:id` */
export function DashboardViewPage() {
  const { id } = useParams();
  const n = /^\d+$/.test(id ?? '') ? Number(id) : null;
  if (n === null) return <NotFoundPage />;
  return <DashboardView id={n} />;
}

export function DashboardView({ id }: { id: number }) {
  const phone = !useMinWidth(PHONE_MAX);
  const q = useQuery({ queryKey: qkDash.one(id), queryFn: () => dashApi.get(id) });
  const [locked, setLocked] = useState(false);
  useEffect(() => noteOpened(id), [id]);
  if (q.isLoading) return <Loading />;
  if (isApiError(q.error) && q.error.status === 404) return <NotFoundPage />;
  if (q.error || !q.data) return <ErrorBox error={q.error} />;
  // D1-F4b: the unmodified built-in Overview is today's page composition, not the grid
  const builtin = q.data.owner.kind === 'builtin';
  return (
    <div data-testid="dash-view" data-dashboard-id={id} data-overview={builtin || undefined}>
      <DashHeader d={q.data} locked={locked} />
      {builtin ? (
        <TodayHome />
      ) : (
        <DashboardBody d={q.data} phone={phone} onInfraLocked={setLocked} />
      )}
    </div>
  );
}

/**
 * Today's home page (also the unmodified Overview): it renders values it did not declare, so it
 * holds an "all values" claim and the socket stays unfiltered (architecture § IT.2.4).
 */
export function TodayHome() {
  useAllValuesClaim();
  return <DashboardPage />;
}

/**
 * `/` while `dashboards` is ON: the home dashboard (`dashboard.home`). The Overview (the default) is
 * today's page itself — nothing is added above it and no builder call is made, so `/` is
 * identical with the feature ON and OFF (D1-F4b). A home dashboard that no longer exists falls back
 * to the Overview and the key is removed.
 */
export function HomeDashboard() {
  const [home, setHome] = useHomePref();
  const custom = typeof home === 'number' ? home : null;
  const q = useQuery({
    queryKey: qkDash.one(custom ?? 0),
    queryFn: () => dashApi.get(custom as number),
    enabled: custom !== null,
    retry: false,
  });
  const gone = custom !== null && isApiError(q.error) && q.error.status === 404;
  useEffect(() => {
    if (gone) setHome(null);
  }, [gone, setHome]);
  if (custom === null || gone || (q.data && q.data.owner.kind === 'builtin')) return <TodayHome />;
  if (q.isLoading) return <Loading />;
  if (q.data) return <DashboardView id={custom} />;
  // the builder's API failed: today's page
  return <TodayHome />;
}
