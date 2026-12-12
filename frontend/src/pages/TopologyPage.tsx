// [2b-1] Topology map: devices and LLDP/CDP/manual links (all users view, admins edit).
import { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../api/endpoints';
import type {
  Dependency,
  DependencyBulkItem,
  LayoutPosition,
  LinkEnd,
  TopologyGraph,
  TopologyLink,
  TopologyLinkInput,
  TopologyNeighborNode,
} from '../api/types';
import { DevicePicker, useDeviceNames } from '../components/Dependency';
import { DeviceFormModal, GroupSelect } from '../components/EntityForms';
import { LinkIcon, PlusIcon, RefreshIcon, TrashIcon, WrenchIcon, XIcon } from '../components/icons';
import { StatusBadge, StatusDot } from '../components/Status';
import { TopologyChart } from '../components/TopologyChart';
import { useFillHeight } from '../hooks/fillHeight';
import { useToast } from '../components/toast';
import {
  Button,
  Card,
  Checkbox,
  ConfirmDialog,
  cx,
  Empty,
  ErrorBox,
  Field,
  FieldGroup,
  Input,
  Loading,
  Ltr,
  Modal,
  PageHeader,
  Select,
  Table,
  td,
  th,
} from '../components/ui';
import { OptionCard } from '../components/kit';
import { useAuth } from '../hooks/auth';
import { useTree } from '../hooks/queries';
import { useAccountPref } from '../hooks/prefs';
import { asBool, asId, readJson, writeJson, type PrefKey } from '../lib/prefs';
import { useTheme } from '../hooks/theme';
import { errorMessage } from '../lib/errors';
import { formatDateTime, formatRelative, formatValue } from '../lib/format';
import { chartTokens } from '../lib/chartTokens';
import { flattenGroups } from '../lib/tree';
import {
  arrangeAll,
  canvasLabelMeasurer,
  quantAspect,
  type ArrangeStyle,
  type GroupInfo,
} from '../lib/topologyLayout';
import {
  defaultSelection,
  linkState,
  suggestionRows,
  suggestionsToBulk,
  type GraphNodeDatum,
} from '../lib/topology';

/** "Fit to view": four corner marks. */
function FitIcon() {
  return (
    <svg
      width={14}
      height={14}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" />
    </svg>
  );
}

type Selection = { kind: 'link'; id: number } | { kind: 'neighbor'; id: number } | null;

function RefreshLine({ g }: { g: TopologyGraph }) {
  const { t } = useTranslation();
  const r = g.last_refresh;
  if (g.refresh_running || r?.status === 'running')
    return (
      <span className="inline-flex items-center gap-2 text-accent-ink">
        <span className="inline-block h-3 w-3 animate-spin rounded-full border-2 border-current border-t-transparent" />
        {t('topology.refreshRunning')}
        {r && r.devices_total > 0 && (
          <span className="tabular-nums">
            ({r.devices_ok + r.devices_failed}/{r.devices_total})
          </span>
        )}
      </span>
    );
  if (!r) return <span>{t('topology.neverRefreshed')}</span>;
  return (
    <span title={formatDateTime(r.finished_at ?? r.started_at)}>
      {t('topology.lastRefresh', { when: formatRelative(r.finished_at ?? r.started_at) })} ·{' '}
      {t(`topology.refreshStatus.${r.status}`)} ·{' '}
      {t('topology.refreshCounts', {
        ok: r.devices_ok,
        total: r.devices_total,
        links: r.links_found,
      })}
      {r.devices_failed > 0 && (
        <span className="text-status-down">
          {' '}
          · {t('topology.refreshFailed', { count: r.devices_failed })}
        </span>
      )}
      {r.error && <span className="text-status-down"> · {r.error}</span>}
    </span>
  );
}

function Legend() {
  const { t } = useTranslation();
  const { dark } = useTheme();
  const tk = chartTokens(dark);
  const item = (color: string, label: string, dashed?: boolean) => (
    <span className="inline-flex items-center gap-1.5">
      <span
        className="inline-block w-5 border-t-[3px]"
        style={{
          borderColor: color,
          borderStyle: dashed ? 'dashed' : 'solid',
        }}
      />
      {label}
    </span>
  );
  return (
    <div className="space-y-3 text-xs text-ink-muted">
      <p className="text-[13px] text-ink-muted">{t('topology.hint')}</p>
      <div className="flex flex-wrap gap-x-[18px] gap-y-1.5">
        {(['up', 'warning', 'down', 'unreachable', 'unknown', 'paused'] as const).map((s) => (
          <span key={s} className="inline-flex items-center gap-1">
            <StatusDot status={s} /> {t(`status.${s}`)}
          </span>
        ))}
        <span className="inline-flex items-center gap-1">
          <span className="inline-block h-2.5 w-2.5 rounded-xs border border-dashed border-line-strong" />
          {t('topology.unmanaged')}
        </span>
        <span className="inline-flex items-center gap-1 text-accent-ink">
          <WrenchIcon size={12} /> {t('maintenance.badge')}
        </span>
      </div>
      <div className="flex flex-wrap gap-x-[18px] gap-y-1.5">
        {item(tk.status.up, t('topology.linkUp'))}
        {item(tk.status.down, t('topology.linkDown'), true)}
        {item(tk.borderStrong, t('topology.linkNoSensor'))}
        {item(tk.borderStrong, t('topology.linkStale'), true)}
      </div>
    </div>
  );
}

function EndView({ end, graph }: { end: LinkEnd; graph: TopologyGraph }) {
  const { t } = useTranslation();
  const node = graph.nodes.find((n) => n.key === end.node);
  return (
    <div className="min-w-0 space-y-0.5">
      <div className="truncate font-medium">
        {end.device_id !== null ? (
          <Link className="text-accent-ink hover:underline" to={`/devices/${end.device_id}`}>
            {node?.name ?? `#${end.device_id}`}
          </Link>
        ) : (
          <span className="text-ink-muted">{node?.name ?? end.node}</span>
        )}
      </div>
      <div className="text-xs">
        <span className="text-ink-muted">{t('topology.port')}: </span>
        <Ltr className="font-mono">{end.port || '—'}</Ltr>
        {end.if_index !== null && (
          <span className="text-ink-muted">
            {' '}
            <Ltr>(ifIndex {end.if_index})</Ltr>
          </span>
        )}
      </div>
      {end.sensor_id !== null && (
        <div className="flex flex-wrap items-center gap-1 text-xs">
          <Link className="text-accent-ink hover:underline" to={`/sensors/${end.sensor_id}`}>
            {t('topology.interfaceSensor')}
          </Link>
          {end.sensor_status && <StatusBadge status={end.sensor_status} />}
          {end.oper_status !== null && (
            <span className="text-ink-muted">
              <Ltr>oper {end.oper_status === 1 ? 'up' : `${end.oper_status}`}</Ltr>
            </span>
          )}
        </div>
      )}
      {(end.in_bps !== null || end.out_bps !== null) && (
        <div className="text-xs tabular-nums text-ink-muted">
          <Ltr>
            ↓ {formatValue(end.in_bps, 'bit/s')} ↑ {formatValue(end.out_bps, 'bit/s')}
          </Ltr>
        </div>
      )}
    </div>
  );
}

function LinkPanel({
  link,
  graph,
  onClose,
  onDelete,
}: {
  link: TopologyLink;
  graph: TopologyGraph;
  onClose: () => void;
  onDelete?: () => void;
}) {
  const { t } = useTranslation();
  const st = linkState(link);
  return (
    <div className="space-y-3 text-sm">
      <div className="flex items-start justify-between gap-2">
        <h3 className="flex items-center gap-1.5 font-semibold">
          <LinkIcon size={14} /> {t('topology.link')}
        </h3>
        <button
          type="button"
          onClick={onClose}
          className="rounded p-1 text-ink-muted hover:bg-surface-hover"
          aria-label={t('common.close')}
        >
          <XIcon size={14} />
        </button>
      </div>
      <div className="flex flex-wrap items-center gap-1.5 text-xs">
        <span className="inline-flex h-[22px] items-center rounded-full bg-chip px-2 font-medium text-ink-muted">
          {t(`topology.source.${link.source}`)}
        </span>
        {st && <StatusBadge status={st} />}
        {link.stale && (
          <span className="inline-flex h-[22px] items-center rounded-full bg-status-warning-soft px-2 font-semibold text-status-warning">
            {t('topology.stale', { count: link.missed_refreshes })}
          </span>
        )}
      </div>
      <div className="grid grid-cols-1 gap-3 rounded-md bg-surface-sunken p-2.5 ring-1 ring-inset ring-line">
        <EndView end={link.a} graph={graph} />
        <div className="border-t border-line" />
        <EndView end={link.b} graph={graph} />
      </div>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 gap-y-0.5 text-xs">
        <dt className="text-ink-muted">{t('topology.firstSeen')}</dt>
        <dd>{formatDateTime(link.first_seen)}</dd>
        <dt className="text-ink-muted">{t('topology.lastSeen')}</dt>
        <dd>{formatDateTime(link.last_seen)}</dd>
      </dl>
      {onDelete && (
        <Button size="sm" variant="danger" onClick={onDelete}>
          <TrashIcon size={12} /> {t('topology.deleteLink')}
        </Button>
      )}
      {onDelete && link.source !== 'manual' && (
        <p className="text-xs text-ink-muted">{t('topology.deleteDiscoveredHint')}</p>
      )}
    </div>
  );
}

function NeighborPanel({
  n,
  onClose,
  onAdd,
}: {
  n: TopologyNeighborNode;
  onClose: () => void;
  onAdd?: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="space-y-3 text-sm">
      <div className="flex items-start justify-between gap-2">
        <h3 dir="auto" className="min-w-0 break-words font-semibold">
          {n.name}
        </h3>
        <button
          type="button"
          onClick={onClose}
          className="rounded p-1 text-ink-muted hover:bg-surface-hover"
          aria-label={t('common.close')}
        >
          <XIcon size={14} />
        </button>
      </div>
      <p className="text-xs text-ink-muted">{t('topology.unmanagedHint')}</p>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 gap-y-1 text-xs">
        <dt className="text-ink-muted">{t('topology.chassisId')}</dt>
        <dd className="min-w-0 break-all font-mono">
          <Ltr>{n.chassis_id}</Ltr>
        </dd>
        <dt className="text-ink-muted">{t('topology.mgmtAddress')}</dt>
        <dd className="font-mono">
          <Ltr>{n.mgmt_address ?? '—'}</Ltr>
        </dd>
        {n.sys_descr && (
          <>
            <dt className="text-ink-muted">sysDescr</dt>
            <dd className="min-w-0 break-words">
              <Ltr>{n.sys_descr}</Ltr>
            </dd>
          </>
        )}
      </dl>
      {onAdd && (
        <Button size="sm" variant="primary" onClick={onAdd}>
          <PlusIcon size={12} /> {t('topology.addAsDevice')}
        </Button>
      )}
    </div>
  );
}

/** Interface select of a device (SNMP walk); falls back to free text when unavailable. */
function PortInput({
  deviceId,
  ifIndex,
  port,
  onChange,
  label,
}: {
  deviceId: number | null;
  ifIndex: number | null;
  port: string;
  onChange: (ifIndex: number | null, port: string) => void;
  label: string;
}) {
  const { t } = useTranslation();
  const ifs = useQuery({
    queryKey: qk.snmpInterfaces(deviceId ?? 0),
    queryFn: () => endpoints.snmpInterfaces(deviceId as number),
    enabled: deviceId !== null,
    retry: false,
    staleTime: 60_000,
  });
  return (
    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
      <Field
        label={t('topology.interface')}
        help="help.topology.interface"
        hint={ifs.error ? t('topology.noInterfaces') : undefined}
      >
        <Select
          value={ifIndex === null ? '' : String(ifIndex)}
          disabled={!ifs.data?.items.length}
          onChange={(e) => {
            const i = e.target.value ? Number(e.target.value) : null;
            const name = ifs.data?.items.find((x) => x.if_index === i)?.name;
            onChange(i, name ?? port);
          }}
        >
          <option value="">{t('topology.noInterface')}</option>
          {ifs.data?.items.map((x) => (
            <option key={x.if_index} value={x.if_index}>
              {x.name || x.descr} ({x.if_index})
            </option>
          ))}
        </Select>
      </Field>
      <Field label={label} help="help.topology.port">
        <Input
          value={port}
          onChange={(e) => onChange(ifIndex, e.target.value)}
          dir="ltr"
          maxLength={255}
        />
      </Field>
    </div>
  );
}

function AddLinkModal({
  open,
  onClose,
  graph,
}: {
  open: boolean;
  onClose: () => void;
  graph: TopologyGraph;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [a, setA] = useState<number | null>(null);
  const [aIf, setAIf] = useState<number | null>(null);
  const [aPort, setAPort] = useState('');
  const [bKind, setBKind] = useState<'device' | 'neighbor'>('device');
  const [b, setB] = useState<number | null>(null);
  const [bIf, setBIf] = useState<number | null>(null);
  const [bPort, setBPort] = useState('');
  useEffect(() => {
    if (!open) return;
    setA(null);
    setAIf(null);
    setAPort('');
    setBKind('device');
    setB(null);
    setBIf(null);
    setBPort('');
  }, [open]);
  const neighbors = graph.nodes.filter((n): n is TopologyNeighborNode => n.kind === 'neighbor');
  const m = useMutation({
    mutationFn: (body: TopologyLinkInput) => endpoints.createTopologyLink(body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['topology'] });
      toast.push('success', t('common.saved'));
      onClose();
    },
  });
  const valid = a !== null && b !== null && !(bKind === 'device' && a === b);
  const submit = () => {
    if (!valid) return;
    const body: TopologyLinkInput = {
      a_device_id: a,
      a_if_index: aIf,
      b_device_id: bKind === 'device' ? b : null,
      b_neighbor_id: bKind === 'neighbor' ? b : null,
      b_if_index: bKind === 'device' ? bIf : null,
    };
    // Blank ports are omitted so the backend defaults them to the ifName of the if_index.
    if (bPort.trim()) body.b_port = bPort.trim();
    // a_port defaults to the ifName of a_if_index when omitted (api.md).
    if (aPort.trim() || aIf === null) body.a_port = aPort.trim();
    m.mutate(body);
  };
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t('topology.addLink')}
      wide
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button variant="primary" disabled={!valid} busy={m.isPending} onClick={submit}>
            {t('common.save')}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <fieldset className="min-w-0 space-y-2 rounded-lg border border-line px-4 py-3.5">
          <legend className="px-1 text-xs font-semibold text-ink-muted">
            {t('topology.endA')}
          </legend>
          <Field label={t('topology.device')} required help="help.topology.device">
            <DevicePicker
              label={t('topology.device')}
              value={a}
              onChange={(v) => {
                setA(v);
                setAIf(null);
              }}
            />
          </Field>
          <PortInput
            deviceId={a}
            ifIndex={aIf}
            port={aPort}
            label={t('topology.port')}
            onChange={(i, p) => {
              setAIf(i);
              setAPort(p);
            }}
          />
        </fieldset>
        <fieldset className="min-w-0 space-y-2 rounded-lg border border-line px-4 py-3.5">
          <legend className="px-1 text-xs font-semibold text-ink-muted">
            {t('topology.endB')}
          </legend>
          <FieldGroup label={t('topology.endBKind')} help="help.topology.endBKind">
            <div className="flex gap-5">
              {(['device', 'neighbor'] as const).map((k) => (
                <label key={k} className="inline-flex items-center gap-2 text-sm">
                  <input
                    type="radio"
                    name="b-kind"
                    checked={bKind === k}
                    disabled={k === 'neighbor' && !neighbors.length}
                    onChange={() => {
                      setBKind(k);
                      setB(null);
                      setBIf(null);
                    }}
                  />
                  {t(`topology.bKind.${k}`)}
                </label>
              ))}
            </div>
          </FieldGroup>
          {bKind === 'device' ? (
            <>
              <Field label={t('topology.device')} required help="help.topology.device">
                <DevicePicker
                  label={t('topology.device')}
                  value={b}
                  exclude={a !== null ? [a] : []}
                  onChange={(v) => {
                    setB(v);
                    setBIf(null);
                  }}
                />
              </Field>
              <PortInput
                deviceId={b}
                ifIndex={bIf}
                port={bPort}
                label={t('topology.port')}
                onChange={(i, p) => {
                  setBIf(i);
                  setBPort(p);
                }}
              />
            </>
          ) : (
            <>
              <Field label={t('topology.neighbor')} required help="help.topology.neighbor">
                <Select
                  value={b === null ? '' : String(b)}
                  onChange={(e) => setB(e.target.value ? Number(e.target.value) : null)}
                >
                  <option value="">{t('topology.chooseNeighbor')}</option>
                  {neighbors.map((n) => (
                    <option key={n.neighbor_id} value={n.neighbor_id}>
                      {n.name} ({n.mgmt_address ?? n.chassis_id})
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label={t('topology.port')} help="help.topology.port">
                <Input
                  value={bPort}
                  onChange={(e) => setBPort(e.target.value)}
                  dir="ltr"
                  maxLength={255}
                />
              </Field>
            </>
          )}
        </fieldset>
        <ErrorBox error={m.error} />
      </div>
    </Modal>
  );
}

function currentText(t: TFunction, c: Dependency, effName: string | null): string {
  if (c.mode === 'device') return c.device_name ?? `#${c.device_id}`;
  if (c.mode === 'none') return t('dependency.modes.none');
  return effName
    ? t('topology.inheritEffective', { name: effName })
    : t('dependency.modes.inherit');
}

export function SuggestModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const deviceName = useDeviceNames();
  const [root, setRoot] = useState<number | null>(null);
  const q = useQuery({
    queryKey: qk.dependencySuggestions(root),
    queryFn: () => endpoints.dependencySuggestions(root),
    enabled: open,
  });
  const rows = useMemo(() => suggestionRows(q.data?.items ?? []), [q.data]);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  useEffect(() => setSelected(defaultSelection(rows)), [rows]);
  const apply = useMutation({
    // [race] the click passes the items: the selection is preset in an effect, and a mutation gets
    // its new function only after that commit's effects
    mutationFn: (items: DependencyBulkItem[]) => endpoints.bulkDependencies(items),
    onSuccess: (r) => {
      toast.push('success', t('topology.applied', { count: r.updated.length }));
      void qc.invalidateQueries({ queryKey: ['devices'] });
      void qc.invalidateQueries({ queryKey: ['device'] });
      void qc.invalidateQueries({ queryKey: qk.tree });
      void qc.invalidateQueries({ queryKey: ['dependencySuggestions'] });
      onClose();
    },
  });
  const toApply = suggestionsToBulk(rows, selected).length;
  const selectable = rows.filter((r) => r.suggested_parent_id !== null && r.changes);
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t('topology.suggestTitle')}
      wide
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant="primary"
            disabled={!toApply}
            busy={apply.isPending}
            onClick={() => apply.mutate(suggestionsToBulk(rows, selected))}
          >
            {t('topology.applySelected', { count: toApply })}
          </Button>
        </>
      }
    >
      <p className="mb-3 text-sm text-ink-muted">{t('topology.suggestHint')}</p>
      <Field
        label={t('topology.root')}
        hint={t('topology.rootHint')}
        className="mb-3"
        help="help.topology.root"
      >
        <DevicePicker label={t('topology.root')} value={root} onChange={setRoot} allowNone />
      </Field>
      {q.data?.root_device_id != null && (
        <p className="mb-2 text-xs text-ink-muted">
          {t('topology.rootUsed', {
            name: deviceName(q.data.root_device_id) ?? `#${q.data.root_device_id}`,
          })}
        </p>
      )}
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      {q.data && !rows.length && <Empty>{t('topology.noSuggestions')}</Empty>}
      {rows.length > 0 && (
        <Table>
          <thead>
            <tr>
              <th className={th}>
                <input
                  type="checkbox"
                  className="h-4 w-4"
                  aria-label={t('common.selectAll')}
                  checked={
                    selectable.length > 0 && selectable.every((r) => selected.has(r.device_id))
                  }
                  onChange={(e) =>
                    setSelected(
                      e.target.checked ? new Set(selectable.map((r) => r.device_id)) : new Set(),
                    )
                  }
                />
              </th>
              <th className={th}>{t('topology.device')}</th>
              <th className={th}>{t('topology.current')}</th>
              <th className={th}>{t('topology.suggested')}</th>
              <th className={th}>{t('topology.hops')}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.device_id} className={cx(!r.changes && 'text-ink-muted')}>
                <td className={td}>
                  <input
                    type="checkbox"
                    className="h-4 w-4 disabled:opacity-40"
                    aria-label={r.device_name}
                    disabled={!r.changes || r.suggested_parent_id === null}
                    checked={selected.has(r.device_id)}
                    onChange={(e) =>
                      setSelected((cur) => {
                        const n = new Set(cur);
                        if (e.target.checked) n.add(r.device_id);
                        else n.delete(r.device_id);
                        return n;
                      })
                    }
                  />
                </td>
                <td className={`${td} font-medium`}>{r.device_name}</td>
                <td className={td}>
                  {currentText(
                    t,
                    r.current,
                    r.effective_parent_id !== null
                      ? (deviceName(r.effective_parent_id) ?? null)
                      : null,
                  )}
                </td>
                <td className={td}>
                  {r.suggested_parent_name ?? '—'}
                  {r.alreadyEffective && (
                    <span className="ms-1 text-xs text-ink-muted">
                      ({t('topology.alreadyEffective')})
                    </span>
                  )}
                </td>
                <td className={`${td} tabular-nums`}>{r.hops}</td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      <ErrorBox className="mt-3" error={apply.error} context={{ deviceName }} />
    </Modal>
  );
}

/** A topology view option: the account value, adopting the earlier per-browser `netmon.<key>` once. */
function topologyPref<T>(key: PrefKey, normalize: (v: unknown) => T | undefined) {
  return {
    normalize,
    legacy: {
      read: () => normalize(readJson(`netmon.${key}`)),
      write: (v: T) => writeJson(`netmon.${key}`, v),
    },
  };
}

export function TopologyPage() {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const { dark } = useTheme();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  // [prefs] the view options follow the account (adopting this browser's old ones once)
  const [storedGroupId, setGroupId] = useAccountPref<number | null>(
    'topology.group',
    null,
    topologyPref('topology.group', asId),
  );
  const [includeStale, setIncludeStale] = useAccountPref(
    'topology.stale',
    true,
    topologyPref('topology.stale', asBool),
  );
  const [showTraffic, setShowTraffic] = useAccountPref(
    'topology.traffic',
    false,
    topologyPref('topology.traffic', asBool),
  );
  // [2b-2] unmanaged LLDP neighbours (servers, phones…) can crowd the map. [1.7.0] Hidden by
  // default (user-facing access switches showed every PC); the choice follows the account.
  const [showNeighbors, setShowNeighbors] = useAccountPref(
    'topology.neighbors',
    false,
    topologyPref('topology.neighbors', asBool),
  );
  const [positions, setPositions] = useState<Record<string, [number, number]>>({});
  const [resetToken, setResetToken] = useState(0);
  // bumped to fit the whole picture into the canvas (first open, filter change, arrange, "Fit")
  const [fitToken, setFitToken] = useState(0);
  const [arranging, setArranging] = useState(false);
  const [arrangeStyle, setArrangeStyle] = useState<ArrangeStyle>('tiered');
  const [sel, setSel] = useState<Selection>(null);
  const [addLink, setAddLink] = useState(false);
  const [suggest, setSuggest] = useState(false);
  const [delLink, setDelLink] = useState<TopologyLink | null>(null);
  const [delStale, setDelStale] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [addDevice, setAddDevice] = useState<TopologyNeighborNode | null>(null);

  // Group names and tree order: unlinked devices are arranged (and captioned) by group.
  const tree = useTree();
  const groups = useMemo(() => {
    const m = new Map<number, GroupInfo>();
    flattenGroups(tree.data?.groups ?? []).forEach(({ group }, i) =>
      m.set(group.id, { name: group.name, order: i }),
    );
    return m;
  }, [tree.data]);
  // [prefs] a saved group that no longer exists means "all groups" (and is forgotten);
  // until the tree is known the map waits rather than asking for a group that may be gone
  const groupGone = storedGroupId !== null && !!tree.data && !groups.has(storedGroupId);
  const groupId = groupGone ? null : storedGroupId;
  const groupKnown = storedGroupId === null || !!tree.data || !!tree.error;
  useEffect(() => {
    if (groupGone) setGroupId(null);
  }, [groupGone, setGroupId]);

  const query = { group_id: groupId ?? undefined, include_stale: includeStale };
  const g = useQuery({
    queryKey: qk.topology(query),
    queryFn: () => endpoints.topology(query),
    placeholderData: keepPreviousData,
    enabled: groupKnown,
  });
  // A different filter is a different node set: start from the stored layout again.
  useEffect(() => {
    setPositions({});
    setFitToken((x) => x + 1);
  }, [groupId, includeStale, showNeighbors]);

  const save = useMutation({
    mutationFn: (p: LayoutPosition[]) => endpoints.saveLayout(p),
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });
  const refresh = useMutation({
    mutationFn: endpoints.refreshTopology,
    onSuccess: (r) => {
      qc.setQueriesData<TopologyGraph>({ queryKey: ['topology'] }, (old) =>
        old ? { ...old, last_refresh: r, refresh_running: true } : old,
      );
      toast.push('success', t('topology.refreshStarted'));
    },
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });
  const reset = useMutation({
    mutationFn: endpoints.resetLayout,
    onSuccess: async () => {
      setPositions({});
      setResetToken((x) => x + 1);
      setFitToken((x) => x + 1);
      setResetting(false);
      await qc.invalidateQueries({ queryKey: ['topology'] });
    },
  });
  const removeLink = useMutation({
    mutationFn: (l: TopologyLink) => endpoints.deleteTopologyLink(l.id),
    onSuccess: () => {
      setDelLink(null);
      setSel(null);
      void qc.invalidateQueries({ queryKey: ['topology'] });
    },
  });
  const removeStale = useMutation({
    mutationFn: endpoints.deleteStaleLinks,
    onSuccess: (r) => {
      setDelStale(false);
      toast.push('success', t('topology.staleDeleted', { count: r.deleted }));
      void qc.invalidateQueries({ queryKey: ['topology'] });
    },
  });

  const data = useMemo(() => {
    if (!g.data || showNeighbors) return g.data;
    const nodes = g.data.nodes.filter((n) => n.kind !== 'neighbor');
    const keys = new Set(nodes.map((n) => n.key));
    const links = g.data.links.filter((l) => keys.has(l.a.node) && keys.has(l.b.node));
    return { ...g.data, nodes, links };
  }, [g.data, showNeighbors]);
  const staleCount = g.data?.links.filter((l) => l.stale).length ?? 0;
  const selLink = sel?.kind === 'link' ? data?.links.find((l) => l.id === sel.id) : undefined;
  const selNeighbor =
    sel?.kind === 'neighbor'
      ? data?.nodes.find(
          (n): n is TopologyNeighborNode => n.kind === 'neighbor' && n.neighbor_id === sel.id,
        )
      : undefined;
  const running = !!data && (data.refresh_running || data.last_refresh?.status === 'running');
  // The map canvas fills the viewport under the header (never shorter than 22rem).
  const canvas = useFillHeight<HTMLElement>(352, [!!data]);

  // "Arrange automatically" (admin): the default arrangement for every node on the map, saved.
  const arrange = useMutation({
    mutationFn: async (style: ArrangeStyle) => {
      if (!data) return;
      const keys = new Set(data.nodes.map((n) => n.key));
      const el = canvas.ref.current;
      const pos = arrangeAll(
        data.nodes.map((n) => ({
          key: n.key,
          name: n.name,
          kind: n.kind,
          groupId: n.kind === 'device' ? n.group_id : null,
          deviceClass: n.kind === 'device' ? n.device_class : null,
          pos: null,
        })),
        data.links
          .filter((l) => keys.has(l.a.node) && keys.has(l.b.node))
          .map((l) => ({ a: l.a.node, b: l.b.node })),
        style,
        {
          groups,
          measure: canvasLabelMeasurer(chartTokens(dark).fontDisplay),
          aspect: quantAspect((el?.clientWidth ?? 0) - 48, (el?.clientHeight ?? 0) - 112),
        },
      );
      await endpoints.saveLayout(Object.entries(pos).map(([node, [x, y]]) => ({ node, x, y })));
      setPositions(pos);
      setFitToken((x) => x + 1);
    },
    onSuccess: () => {
      setArranging(false);
      toast.push('success', t('topology.arranged'));
    },
  });

  const onNode = (n: GraphNodeDatum) => {
    if (n.kind === 'device') navigate(`/devices/${n.refId}`);
    else setSel({ kind: 'neighbor', id: n.refId });
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title={t('topology.title')}
        subtitle={data && <RefreshLine g={data} />}
        actions={
          isAdmin && (
            <>
              <Button
                variant="primary"
                busy={refresh.isPending}
                disabled={running}
                onClick={() => refresh.mutate()}
              >
                <RefreshIcon size={14} /> {t('topology.refreshNow')}
              </Button>
              <Button onClick={() => setSuggest(true)}>{t('topology.suggest')}</Button>
              <Button onClick={() => setAddLink(true)}>
                <LinkIcon size={14} /> {t('topology.addLink')}
              </Button>
            </>
          )
        }
      />
      <div>
        <div className="flex flex-wrap items-end gap-x-4 gap-y-3">
          <Field label={t('topology.group')} className="w-full sm:w-64" help="help.topology.group">
            <GroupSelect
              value={groupId}
              onChange={setGroupId}
              allowRoot
              rootLabel={t('topology.allGroups')}
            />
          </Field>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pb-1.5">
            <Checkbox
              label={t('topology.includeStale')}
              checked={includeStale}
              onChange={setIncludeStale}
              help="help.topology.includeStale"
            />
            <Checkbox
              label={t('topology.showNeighbors')}
              checked={showNeighbors}
              onChange={setShowNeighbors}
              help="help.topology.showNeighbors"
            />
            <Checkbox
              label={t('topology.showTraffic')}
              checked={showTraffic}
              onChange={setShowTraffic}
              help="help.topology.showTraffic"
            />
          </div>
          {isAdmin && (
            <div className="flex flex-wrap gap-2 pb-px sm:ms-auto">
              <Button
                size="sm"
                disabled={!data?.nodes.length}
                busy={save.isPending}
                onClick={() =>
                  save.mutate(
                    Object.entries(positions).map(([node, [x, y]]) => ({ node, x, y })),
                    { onSuccess: () => toast.push('success', t('topology.layoutSaved')) },
                  )
                }
              >
                {t('topology.saveLayout')}
              </Button>
              <Button
                size="sm"
                disabled={!data?.nodes.length}
                onClick={() => {
                  arrange.reset();
                  setArranging(true);
                }}
              >
                {t('topology.arrange')}
              </Button>
              <Button size="sm" onClick={() => setResetting(true)}>
                {t('topology.resetLayout')}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={!staleCount}
                onClick={() => setDelStale(true)}
              >
                <TrashIcon size={12} /> {t('topology.deleteStale', { count: staleCount })}
              </Button>
            </div>
          )}
        </div>
      </div>
      {g.isLoading && <Loading />}
      <ErrorBox error={g.error} />
      {data && (
        <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
          {/* The map canvas: the stage of the home map (prototype .topo: radius 28, no grid). */}
          <section
            ref={canvas.ref}
            style={canvas.height ? { height: canvas.height } : undefined}
            // min height: the chart must never be created at 0 px (ECharts 6 view transform)
            className="stage-bg relative flex min-h-[22rem] min-w-0 flex-col overflow-hidden rounded-[28px]"
          >
            {data.nodes.length ? (
              <>
                <TopologyChart
                  graph={data}
                  dark={dark}
                  showTraffic={showTraffic}
                  canSave={isAdmin}
                  positions={positions}
                  onPositions={setPositions}
                  onSave={(p) => save.mutate(p)}
                  onNodeClick={onNode}
                  onLinkClick={(id) => setSel({ kind: 'link', id })}
                  onBackgroundClick={() => setSel(null)}
                  resetToken={resetToken}
                  fitToken={fitToken}
                  groups={groups}
                  selected={selNeighbor?.key ?? null}
                  className="min-h-0 flex-1"
                />
                <div className="absolute end-3 top-3">
                  <Button
                    size="sm"
                    className="bg-surface shadow-[0_1px_3px_rgba(0,0,0,0.08)]"
                    title={t('topology.fit')}
                    onClick={() => setFitToken((x) => x + 1)}
                  >
                    <FitIcon /> {t('topology.fit')}
                  </Button>
                </div>
                <p
                  data-testid="topology-drag-hint"
                  className="pointer-events-none absolute inset-x-0 bottom-0 truncate px-5 pb-3 text-xs text-ink-muted"
                >
                  {t(isAdmin ? 'topology.dragHintAdmin' : 'topology.dragHintViewer')}
                </p>
              </>
            ) : (
              <Empty>{t('topology.empty')}</Empty>
            )}
          </section>
          <Card bodyClassName="p-4">
            {selLink ? (
              <LinkPanel
                link={selLink}
                graph={data}
                onClose={() => setSel(null)}
                onDelete={isAdmin ? () => setDelLink(selLink) : undefined}
              />
            ) : selNeighbor ? (
              <NeighborPanel
                n={selNeighbor}
                onClose={() => setSel(null)}
                onAdd={isAdmin ? () => setAddDevice(selNeighbor) : undefined}
              />
            ) : (
              <Legend />
            )}
          </Card>
        </div>
      )}
      {/* the whole graph: a link to an unmanaged neighbour can be added while they are hidden */}
      {isAdmin && g.data && (
        <AddLinkModal open={addLink} onClose={() => setAddLink(false)} graph={g.data} />
      )}
      {isAdmin && <SuggestModal open={suggest} onClose={() => setSuggest(false)} />}
      {isAdmin && (
        <DeviceFormModal
          open={!!addDevice}
          onClose={() => setAddDevice(null)}
          initial={
            addDevice
              ? {
                  host: addDevice.mgmt_address ?? '',
                  name: addDevice.name,
                  description: addDevice.sys_descr ?? '',
                }
              : undefined
          }
          onCreated={(d) => navigate(`/devices/${d.id}`)}
        />
      )}
      <ConfirmDialog
        open={!!delLink}
        title={t('topology.deleteLink')}
        message={
          delLink
            ? t('topology.deleteLinkConfirm', {
                a: delLink.a.port || '?',
                b: delLink.b.port || '?',
              })
            : ''
        }
        onConfirm={() => delLink && removeLink.mutate(delLink)}
        onClose={() => setDelLink(null)}
        busy={removeLink.isPending}
        error={removeLink.error}
      />
      <ConfirmDialog
        open={delStale}
        title={t('topology.deleteStale', { count: staleCount })}
        message={t('topology.deleteStaleConfirm', { count: staleCount })}
        onConfirm={() => removeStale.mutate()}
        onClose={() => setDelStale(false)}
        busy={removeStale.isPending}
        error={removeStale.error}
      />
      {isAdmin && (
        <Modal
          open={arranging}
          onClose={() => setArranging(false)}
          title={t('topology.arrangeTitle')}
          footer={
            <>
              <Button onClick={() => setArranging(false)}>{t('common.cancel')}</Button>
              <Button
                variant="primary"
                busy={arrange.isPending}
                onClick={() => arrange.mutate(arrangeStyle)}
              >
                {t('topology.arrangeApply')}
              </Button>
            </>
          }
        >
          <div className="space-y-3">
            <p className="text-sm text-ink-muted">{t('topology.arrangeConfirm')}</p>
            <div role="radiogroup" aria-label={t('topology.arrange')} className="grid gap-2">
              {(['tiered', 'groups'] as const).map((s) => (
                <OptionCard
                  key={s}
                  name="arrange-style"
                  value={s}
                  checked={arrangeStyle === s}
                  onChange={(v) => setArrangeStyle(v as ArrangeStyle)}
                  title={t(`topology.arrangeStyle.${s}`)}
                  hint={t(`topology.arrangeStyle.${s}Hint`)}
                />
              ))}
            </div>
            <ErrorBox error={arrange.error} />
          </div>
        </Modal>
      )}
      <ConfirmDialog
        open={resetting}
        title={t('topology.resetLayout')}
        message={t('topology.resetConfirm')}
        confirmLabel={t('topology.resetLayout')}
        onConfirm={() => reset.mutate()}
        onClose={() => setResetting(false)}
        busy={reset.isPending}
        error={reset.error}
      />
    </div>
  );
}
