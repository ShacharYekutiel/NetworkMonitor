// [dash-D1] D1-F10: the dashboards list (the Overview, mine, per team, shared with everyone; each
// group in the account's `dashboard.order`), "New" with the owner picker, "Import".
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  dashApi,
  qkDash,
  type DashboardListItem,
  type DashboardOwnerInput,
} from '../../api/dashboards';
import { OwnerPicker } from '../../components/dash/OwnerPicker';
import { EmptyState } from '../../components/kit';
import { ChevronIcon, DashboardIcon } from '../../components/icons';
import { useToast } from '../../components/toast';
import {
  Button,
  buttonClass,
  Checkbox,
  Chip,
  ErrorBox,
  Field,
  GroupList,
  GroupTitle,
  Input,
  Loading,
  PageHeader,
} from '../../components/ui';
import { useAuth } from '../../hooks/auth';
import { useHomePref, useOrderPref } from '../../hooks/dashPrefs';
import { useInfraT } from '../../i18n/infra';

export type ListGroup = { key: string; title: string; items: DashboardListItem[] };

/** Applies `dashboard.order` (listed ids first, in that order; the rest as the server sent them). */
export function applyOrder<T extends { id: number }>(
  items: readonly T[],
  order: readonly number[],
): T[] {
  const rank = (id: number) => {
    const i = order.indexOf(id);
    return i < 0 ? Number.MAX_SAFE_INTEGER : i;
  };
  return items
    .map((x, i) => ({ x, i }))
    .sort((a, b) => rank(a.x.id) - rank(b.x.id) || a.i - b.i)
    .map((e) => e.x);
}

/** The list's groups: the Overview, mine, each team (by name), others' shared dashboards. */
export function groupDashboards(
  items: readonly DashboardListItem[],
  me: number | null,
  ti: (k: string, o?: Record<string, unknown>) => string,
): ListGroup[] {
  const out: ListGroup[] = [];
  const builtin = items.filter((d) => d.owner.kind === 'builtin');
  const mine = items.filter((d) => d.owner.kind === 'personal' && d.owner.user_id === me);
  const teams = new Map<number, DashboardListItem[]>();
  for (const d of items)
    if (d.owner.kind === 'team')
      teams.set(d.owner.team_id, [...(teams.get(d.owner.team_id) ?? []), d]);
  const shared = items.filter((d) => d.owner.kind === 'personal' && d.owner.user_id !== me);
  if (builtin.length) out.push({ key: 'builtin', title: ti('dash.overview'), items: builtin });
  if (mine.length) out.push({ key: 'mine', title: ti('dash.list.mine'), items: mine });
  for (const [id, list] of teams)
    out.push({
      key: `team-${id}`,
      title: ti('dash.list.team', {
        name: list[0].owner.kind === 'team' ? list[0].owner.team_name : '',
      }),
      items: list,
    });
  if (shared.length) out.push({ key: 'shared', title: ti('dash.list.shared'), items: shared });
  return out;
}

export function DashboardList() {
  const ti = useInfraT();
  const { user } = useAuth();
  const [order, setOrder] = useOrderPref();
  const [home] = useHomePref();
  const navigate = useNavigate();
  const toast = useToast();
  const q = useQuery({ queryKey: qkDash.list(), queryFn: () => dashApi.list() });
  const items = q.data?.items ?? [];
  const overview = items.find((d) => d.owner.kind === 'builtin');
  const dup = useMutation({
    mutationFn: (id: number) =>
      dashApi.duplicate(id, { name: ti('dash.copyName', { name: ti('dash.overview') }) }),
    onSuccess: (c) => {
      toast.push('success', ti('dash.duplicated', { name: c.name }));
      navigate(`/dashboards/${c.id}/edit`);
    },
  });
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorBox error={q.error} />;
  const groups = groupDashboards(applyOrder(items, order), user?.id ?? null, ti);
  const move = (g: ListGroup, id: number, d: -1 | 1) => {
    const ids = g.items.map((x) => x.id);
    const i = ids.indexOf(id);
    if (i + d < 0 || i + d >= ids.length) return;
    [ids[i], ids[i + d]] = [ids[i + d], ids[i]];
    // the new order of this group, then everything else as it was
    const all = applyOrder(items, order).map((x) => x.id);
    const rest = all.filter((x) => !ids.includes(x));
    setOrder([...ids, ...rest].slice(0, 200));
  };
  const own = items.filter((d) => d.owner.kind !== 'builtin');
  return (
    <div data-testid="dash-list">
      <PageHeader
        back={false}
        title={ti('dash.list.title')}
        actions={
          <>
            <Link
              to="/dashboards/import"
              className={buttonClass('secondary')}
              data-testid="dash-import"
            >
              {ti('dash.list.import')}
            </Link>
            <Link to="/dashboards/new" className={buttonClass('primary')} data-testid="dash-new">
              {ti('dash.list.new')}
            </Link>
          </>
        }
      />
      {!own.length && (
        <EmptyState
          icon={DashboardIcon}
          title={ti('dash.list.noneTitle')}
          actions={
            <>
              <Link to="/dashboards/new" className={buttonClass('primary')}>
                {ti('dash.list.new')}
              </Link>
              {overview && (
                <Button
                  busy={dup.isPending}
                  onClick={() => dup.mutate(overview.id)}
                  data-testid="dash-dup-overview"
                >
                  {ti('dash.list.dupOverview')}
                </Button>
              )}
            </>
          }
        >
          {ti('dash.list.noneBody')}
        </EmptyState>
      )}
      {groups.map((g) => (
        <section key={g.key} data-group={g.key} className="mb-6">
          <GroupTitle>{g.title}</GroupTitle>
          <GroupList>
            {g.items.map((d, i) => (
              <li key={d.id} className="flex items-center gap-2 pe-3" data-testid="dash-item">
                <Link
                  to={`/dashboards/${d.id}`}
                  className="flex min-w-0 flex-1 items-center gap-3 px-5 py-3.5 text-ink no-underline hover:bg-surface-hover"
                >
                  <span className="grid min-w-0 flex-1">
                    <b dir="auto" className="truncate text-[15.5px] font-medium">
                      {d.owner.kind === 'builtin' ? ti('dash.overview') : d.name}
                    </b>
                    <span className="truncate text-[13.5px] text-ink-muted">
                      {ti('dash.list.widgets', { count: d.widget_count })}
                    </span>
                  </span>
                  {(d.owner.kind === 'builtin' ? home === 'overview' : home === d.id) && (
                    <Chip tone="accent">{ti('dash.list.home')}</Chip>
                  )}
                  {d.shared_all && <Chip>{ti('dash.sharedAll')}</Chip>}
                  {d.on_kiosk && <Chip>{ti('dash.list.onKiosk')}</Chip>}
                  <ChevronIcon size={16} className="shrink-0 text-ink-subtle rtl:rotate-180" />
                </Link>
                {g.items.length > 1 && (
                  <span className="flex shrink-0 flex-col">
                    <button
                      type="button"
                      className="rounded px-1 text-ink-muted hover:text-ink disabled:opacity-30"
                      aria-label={ti('dash.list.moveUp', { name: d.name })}
                      disabled={i === 0}
                      onClick={() => move(g, d.id, -1)}
                    >
                      ▲
                    </button>
                    <button
                      type="button"
                      className="rounded px-1 text-ink-muted hover:text-ink disabled:opacity-30"
                      aria-label={ti('dash.list.moveDown', { name: d.name })}
                      disabled={i === g.items.length - 1}
                      onClick={() => move(g, d.id, 1)}
                    >
                      ▼
                    </button>
                  </span>
                )}
              </li>
            ))}
          </GroupList>
        </section>
      ))}
      <ErrorBox error={dup.error} />
    </div>
  );
}

/** `/dashboards/new`: name and owner, then the editor of the new (empty) dashboard. */
export function NewDashboardPage() {
  const ti = useInfraT();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [name, setName] = useState('');
  const [owner, setOwner] = useState<DashboardOwnerInput>({ kind: 'personal' });
  const [teamEdit, setTeamEdit] = useState(false);
  const create = useMutation({
    mutationFn: () =>
      dashApi.create({
        name: name.trim(),
        owner,
        ...(owner.kind === 'team' ? { team_can_edit: teamEdit } : {}),
      }),
    onSuccess: (d) => {
      void qc.invalidateQueries({ queryKey: ['dashboards', 'list'] });
      navigate(`/dashboards/${d.id}/edit`, { replace: true });
    },
  });
  return (
    <div className="max-w-xl" data-testid="dash-new-page">
      <PageHeader title={ti('dash.new.title')} />
      <form
        className="grid gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim()) create.mutate();
        }}
      >
        <Field label={ti('dash.new.name')} required>
          <Input
            dir="auto"
            maxLength={128}
            value={name}
            onChange={(e) => setName(e.target.value)}
            data-testid="new-name"
            autoFocus
          />
        </Field>
        <OwnerPicker value={owner} onChange={setOwner} />
        {owner.kind === 'team' && (
          <Checkbox label={ti('dash.new.teamEdit')} checked={teamEdit} onChange={setTeamEdit} />
        )}
        <ErrorBox error={create.error} />
        <div>
          <Button
            type="submit"
            variant="primary"
            busy={create.isPending}
            disabled={!name.trim()}
            data-testid="new-create"
          >
            {ti('dash.new.create')}
          </Button>
        </div>
      </form>
    </div>
  );
}
