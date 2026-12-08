// [infra-S4] S4-F1: the `cluster` part of the bind dialog for `windows_failover_cluster` (api.md
// § [infra-S4] bind body `cluster: {seed_device_id, nodes?}` and `BindingPreview.cluster`;
// architecture § IT.9.1, § IT.9.4). Before the dry run: the **seed node** — a server device with a
// WinRM binding, through which the cluster is read once (never through the cluster name). After it:
// what was read (name, FQDN, functional level, quorum, the seed's Windows version, node count) or
// why not (`not_cluster_node` and the S3 reasons), the node preview — each node with its state, its
// match to an existing device (by DNS name, name or address; an ambiguous match is never linkable;
// an existing member is not offered again) and link / create / skip —, the node devices' group and
// the optional `windows_server` binding for created nodes, or "confirm the nodes later" (`nodes:
// null`), and the sets' counts / caps. Nothing is created before the apply; the click builds the body.
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import type { BindingSupport, VersionStatus } from '../../../api/infra';
import {
  CLUSTER_NODE_TEMPLATE,
  type ClusterBindBody,
  type ClusterNodeAction,
  type ClusterNodeItem,
  type ClusterPreview,
} from '../../../api/infraClusters';
import { qkServers, serversApi } from '../../../api/infraServers';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { GroupSelect } from '../../EntityForms';
import { StatusGlyph } from '../../Status';
import { Checkbox, cx, Field, Notice, Select } from '../../ui';
import { winrmReasonText } from '../credentials/WinrmTestDialog';
import { SetCapLine } from '../storage/SetCapLine';
import { SupportText } from './SupportText';
import { VersionBadge } from './VersionBadge';

/** What the user chose in the block (kept by the dialog; the node choices reset per preview). */
export type ClusterBindChoice = {
  seedDeviceId: number | null;
  /** confirm the nodes with the binding (else later, on the cluster card) */
  nodesNow: boolean;
  groupId: number | null;
  /** bind `windows_server` to the node devices created */
  serverTemplate: boolean;
  /** per node name: a choice that differs from the proposal */
  overrides: Record<string, ClusterNodeAction>;
};

export function initialClusterChoice(seed: number | null = null): ClusterBindChoice {
  return { seedDeviceId: seed, nodesNow: true, groupId: null, serverTemplate: true, overrides: {} };
}

/** The actions a node offers: none for an existing member; never `link` when ambiguous. */
export function clusterNodeActions(n: ClusterNodeItem): ClusterNodeAction[] {
  if (n.proposed === 'existing' || n.device_id !== null) return [];
  return n.match && !n.ambiguous ? ['link', 'create', 'skip'] : ['create', 'skip'];
}

/** The node's chosen action (the proposal unless changed), null for an existing member. */
export function clusterNodeChoice(
  n: ClusterNodeItem,
  overrides: Record<string, ClusterNodeAction>,
): ClusterNodeAction | null {
  const allowed = clusterNodeActions(n);
  if (!allowed.length) return null;
  const o = overrides[n.name];
  if (o && allowed.includes(o)) return o;
  return allowed.includes(n.proposed as ClusterNodeAction)
    ? (n.proposed as ClusterNodeAction)
    : allowed[0];
}

/**
 * The `cluster` key: the seed always; with "confirm now", the group, the optional `windows_server`
 * template and only the overrides that differ from the proposal (allowed ones).
 */
export function clusterBindBody(
  c: ClusterBindChoice,
  p: ClusterPreview | null | undefined,
): ClusterBindBody {
  const body: ClusterBindBody = { seed_device_id: c.seedDeviceId! };
  if (!p) return body;
  if (!c.nodesNow || c.groupId === null) return { ...body, nodes: null };
  const overrides: Record<string, ClusterNodeAction> = {};
  for (const n of p.nodes) {
    const v = c.overrides[n.name];
    if (v && v !== n.proposed && clusterNodeActions(n).includes(v)) overrides[n.name] = v;
  }
  return {
    ...body,
    nodes: {
      group_id: c.groupId,
      ...(c.serverTemplate ? { templates: [CLUSTER_NODE_TEMPLATE] } : {}),
      ...(Object.keys(overrides).length ? { overrides } : {}),
    },
  };
}

/** What blocks the apply: no seed, or "confirm now" without a group. */
export function clusterBindInvalid(c: ClusterBindChoice, p: ClusterPreview | null | undefined) {
  return c.seedDeviceId === null || (!!p && c.nodesNow && c.groupId === null);
}

/** `422 seed_not_cluster_node`: the seed is not a member of a failover cluster. */
export function isSeedNotClusterNode(e: unknown): boolean {
  return isApiError(e) && e.code === 'seed_not_cluster_node';
}

/** The seed picker: server devices with a WinRM binding (only they can read the cluster). */
export function ClusterSeedPicker({
  value,
  onChange,
  error,
}: {
  value: number | null;
  onChange: (id: number | null) => void;
  /** the dry run's error (seed_not_cluster_node is said here) */
  error?: unknown;
}) {
  const ti = useInfraT();
  const servers = useQuery({
    // cluster members first, then by name (6e3d396)
    queryKey: qkServers.list({ limit: 200, sort: 'cluster_member' }),
    queryFn: () => serversApi.list({ limit: 200, sort: 'cluster_member' }),
    staleTime: 30_000,
  });
  const items = servers.data?.items ?? [];
  return (
    <div className="grid gap-1.5" data-testid="cluster-seed">
      <Field label={ti('s4.bind.seed')} hint={ti('s4.bind.seedHint')} required>
        <Select
          value={value ?? ''}
          onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}
          className="sm:max-w-sm"
          data-testid="cluster-seed-select"
        >
          <option value="">{ti('s4.bind.seedChoose')}</option>
          {items.map((h) => (
            <option key={h.device_id} value={h.device_id}>
              {h.device_name}
              {h.cluster_member
                ? ` — ${
                    h.cluster_member.cluster_name
                      ? ti('s4.bind.seedIn', { name: h.cluster_member.cluster_name })
                      : ti('s4.bind.seedInUnset')
                  }`
                : ''}
            </option>
          ))}
        </Select>
      </Field>
      {servers.isSuccess && items.length === 0 && (
        <span className="text-xs text-status-warning" data-testid="cluster-seed-none">
          {ti('s4.bind.seedNone')}
        </span>
      )}
      {isSeedNotClusterNode(error) && (
        <Notice tone="warning" className="text-[13px]">
          <span data-testid="cluster-seed-error">{ti('s4.bind.seedNotNode')}</span>
        </Notice>
      )}
    </div>
  );
}

const NODE_STATUS: Record<ClusterNodeItem['state'], 'up' | 'down' | 'warning' | 'unknown'> = {
  up: 'up',
  down: 'down',
  // owner item 17 provisional default: a paused node reads warning (no maintenance window)
  paused: 'warning',
  joining: 'warning',
  unknown: 'unknown',
};

export function ClusterNodeState({ state }: { state: ClusterNodeItem['state'] }) {
  const ti = useInfraT();
  return (
    <span
      className="inline-flex items-center gap-1 whitespace-nowrap"
      data-testid="cluster-node-state"
      data-state={state}
    >
      <StatusGlyph status={NODE_STATUS[state]} />
      {ti(`s4.node.state.${state}`)}
    </span>
  );
}

export function ClusterBindBlock({
  preview: p,
  versionStatus,
  support,
  value,
  onChange,
}: {
  preview: ClusterPreview;
  versionStatus: VersionStatus | null;
  support: BindingSupport | null | undefined;
  value: ClusterBindChoice;
  onChange: (c: ClusterBindChoice) => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const a = p.about;
  const err = p.about_error;
  const errText = err
    ? err.reason === 'not_cluster_node'
      ? ti('s4.bind.seedNotNode')
      : winrmReasonText(ti, i18n.language, err.reason, err.message_l10n)
    : '';
  const offered = p.nodes.filter((n) => clusterNodeActions(n).length > 0);
  const sets = Object.keys(p.counts).sort();
  return (
    <div className="grid gap-5 rounded-xl border border-line p-4" data-testid="cluster-bind">
      <div className="grid gap-1.5">
        <h3 className="m-0 text-[15px] font-semibold">{ti('s4.bind.title')}</h3>
        {a ? (
          <div className="grid gap-1 text-[13.5px]" data-testid="cluster-bind-about">
            <p className="m-0 flex flex-wrap items-center gap-2">
              <bdi dir="ltr" className="font-medium">
                {a.fqdn ?? a.name}
              </bdi>
              <span className="text-ink-muted">
                {ti('s4.bind.nodeCount', { count: a.node_count, n: formatNumber(a.node_count, 0) })}
              </span>
              <VersionBadge status={versionStatus} phase={support?.phase} />
              <SupportText support={support} />
            </p>
            <p className="m-0 text-ink-muted">
              {ti('s4.bind.osVia', { version: a.os_version })}
              {a.quorum_type && <> · {ti('s4.bind.quorum', { type: a.quorum_type })}</>}
              {a.functional_level !== null && (
                <> · {ti('s4.bind.level', { level: a.functional_level })}</>
              )}
            </p>
          </div>
        ) : (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="cluster-bind-nologin" className="grid gap-1">
              <span>{ti('s4.bind.noRead')}</span>
              {errText && (
                <span data-testid="cluster-bind-about-error" data-reason={err?.reason ?? ''}>
                  {errText}
                </span>
              )}
            </span>
          </Notice>
        )}
      </div>

      {p.nodes.length > 0 && (
        <section className="grid gap-2" data-testid="cluster-bind-nodes">
          <h3 className="m-0 text-[15px] font-semibold">{ti('s4.bind.nodesTitle')}</h3>
          <p className="m-0 text-[13px] text-ink-muted">{ti('s4.bind.nodesHint')}</p>
          <ul className="m-0 grid list-none divide-y divide-line rounded-lg border border-line p-0 text-[13.5px]">
            {p.nodes.map((n) => {
              const actions = clusterNodeActions(n);
              const choice = clusterNodeChoice(n, value.overrides);
              return (
                <li
                  key={n.name}
                  className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2"
                  data-testid="cluster-node"
                  data-name={n.name}
                  data-proposed={n.proposed}
                  data-choice={choice ?? ''}
                >
                  <bdi dir="ltr" className="min-w-0 font-medium">
                    {n.name}
                  </bdi>
                  <ClusterNodeState state={n.state} />
                  {n.os_version && (
                    <bdi dir="ltr" className="text-xs text-ink-muted">
                      {n.os_version}
                    </bdi>
                  )}
                  <span className="min-w-0 flex-1 text-xs text-ink-muted">
                    {n.ambiguous ? (
                      <span className="text-status-warning" data-testid="cluster-node-ambiguous">
                        {ti('s4.bind.ambiguous')}
                      </span>
                    ) : n.match ? (
                      <span data-testid="cluster-node-match">
                        {ti('s4.bind.matches', {
                          name: n.match.device_name,
                          by: ti(`s4.bind.by.${n.match.by}`),
                        })}
                      </span>
                    ) : null}
                  </span>
                  {actions.length === 0 ? (
                    <span className="text-xs text-ink-muted" data-testid="cluster-node-existing">
                      {ti('s4.bind.existing')}
                    </span>
                  ) : (
                    <Select
                      value={choice ?? ''}
                      disabled={!value.nodesNow}
                      onChange={(e) =>
                        onChange({
                          ...value,
                          overrides: {
                            ...value.overrides,
                            [n.name]: e.target.value as ClusterNodeAction,
                          },
                        })
                      }
                      aria-label={ti('s4.bind.actionFor', { name: n.name })}
                      className="w-auto min-w-[10rem] py-1 text-[13px]"
                      data-testid="cluster-node-action"
                    >
                      {actions.map((x) => (
                        <option key={x} value={x}>
                          {ti(`s4.bind.action.${x}`)}
                        </option>
                      ))}
                    </Select>
                  )}
                </li>
              );
            })}
          </ul>
          {offered.length > 0 && (
            <div className="grid gap-2">
              <Checkbox
                label={ti('s4.bind.nodesNow')}
                checked={value.nodesNow}
                onChange={(v) => onChange({ ...value, nodesNow: v })}
              />
              {!value.nodesNow && (
                <p className="m-0 text-[13px] text-ink-muted" data-testid="cluster-nodes-later">
                  {ti('s4.bind.nodesLater')}
                </p>
              )}
              {value.nodesNow && (
                <div className="grid gap-2 sm:max-w-sm">
                  <label className="block min-w-0">
                    <span className="mb-1.5 block text-[13.5px] text-ink-muted">
                      {ti('s4.bind.group')}
                      <span className="ms-0.5 text-status-down">*</span>
                    </span>
                    <span data-testid="cluster-nodes-group">
                      <GroupSelect
                        value={value.groupId}
                        onChange={(g) => onChange({ ...value, groupId: g })}
                        allowRoot
                        rootLabel={ti('s1.promoteDlg.chooseGroup')}
                      />
                    </span>
                  </label>
                  <Checkbox
                    label={ti('s4.bind.serverTemplate')}
                    checked={value.serverTemplate}
                    onChange={(v) => onChange({ ...value, serverTemplate: v })}
                  />
                  <span className="text-xs text-ink-subtle">{ti('s4.bind.credHint')}</span>
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {sets.length > 0 && (
        <section className="grid gap-2" data-testid="cluster-bind-sets">
          <h3 className="m-0 text-[15px] font-semibold">{ti('s2.bind.setsTitle')}</h3>
          <ul className="m-0 grid list-none gap-1.5 p-0 text-[14px]">
            {sets.map((s) => {
              const c = p.counts[s];
              return (
                <li
                  key={s}
                  className={cx('grid gap-0.5')}
                  data-testid="cluster-bind-set"
                  data-set={s}
                  data-capped={c.capped}
                >
                  <span>
                    <b dir="auto">{ti(`s4.set.${s}`, { defaultValue: s })}</b>
                    {': '}
                    {c.rows === 0
                      ? ti('f0.bind.nothingFound')
                      : ti('s2.bind.found', { count: c.rows, n: formatNumber(c.rows, 0) })}
                  </span>
                  {c.capped && c.cap && (
                    <SetCapLine cap={c.cap} admin={isAdmin} testId="cluster-bind-capped" />
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </div>
  );
}
