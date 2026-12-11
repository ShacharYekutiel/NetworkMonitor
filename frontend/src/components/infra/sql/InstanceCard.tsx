// [infra-S5] S5-F3: one card per SQL Server instance binding on the server page (api.md § [infra-S5]
// `GET /api/infra/sql/{binding_id}` → SqlSource; architecture § IT.10.7, § IT.10.9): the instance
// (default or named), what it is (edition, version and level, host OS) with the version badge and
// the vendor-support phase, Express said to have no SQL Server Agent (no jobs read), the topology —
// a failover cluster instance with its owner node from the S4 cluster binding, an availability
// group replica with each AG linked to its device —, the collection state (blocked by the login's
// rights, failed at a step, stale), and the login's rights with "check now", "accept the risk…" (an
// explicit "I accept the risk" step; the digest shown is the one sent; 409 privileges_changed /
// conflict → read again) and "withdraw…" for admins. Viewers see the state, no actions. Nothing is
// requested while `infra_applications` is OFF. No statement text is ever shown.
import { useState } from 'react';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { infraApi, qkInfra } from '../../../api/infra';
import { endpoints, qk } from '../../../api/endpoints';
import {
  databasesSkippedOf,
  isAzure,
  isExpress,
  qkSql,
  SQL_BACKUP_CHANNELS,
  SQL_SENSOR,
  SQL_PRIVILEGE_SKIP_KEY,
  sqlApi,
  type SensorBinding,
  type SqlSource,
} from '../../../api/infraSql';
import type { Sensor } from '../../../api/types';
import { Link } from 'react-router';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { Banner } from '../../kit';
import { StatusGlyph } from '../../Status';
import { useToast } from '../../toast';
import { Button, Card, Checkbox, ErrorBox, Modal, Notice } from '../../ui';
import { AgList, SQL_TEMPLATE, topologyKey } from '../bindings/SqlBindBlock';
import { SupportText } from '../bindings/SupportText';
import { VersionBadge } from '../bindings/VersionBadge';
import { SqlAboutText } from '../credentials/DbTestDialog';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { limitAnchor } from '../settings/InfraLimits';
import { AgDialog, type AgOffer } from './AgDialog';
import { NetCause } from '../../NetCause';

/** The device's `mssql_instance` binding ids (from its bindings; none while the feature is OFF). */
export function useSqlBindingIds(deviceId: number): number[] {
  const on = useInfraFeature('infra_applications').on;
  const b = useQuery({
    queryKey: qkInfra.bindings(deviceId),
    queryFn: () => infraApi.bindings(deviceId),
    enabled: on,
  });
  return on
    ? (b.data?.items ?? []).filter((x) => x.template_id === SQL_TEMPLATE).map((x) => x.id)
    : [];
}

/** A source is blocked: an excess login, the protection on, and no acceptance of today's rights. */
export const sqlBlocked = (s: SqlSource) =>
  s.privileges.state === 'excess' && s.privileges.blocking && !(s.risk.accepted && s.risk.current);

function CollectionLine({ s }: { s: SqlSource }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const c = s.collection;
  if (sqlBlocked(s))
    return (
      <Notice tone="warning" className="text-[13px]">
        <span data-testid="sql-blocked" className="inline-flex items-start gap-1.5">
          <span className="mt-0.5 shrink-0">
            <StatusGlyph status="down" size={14} />
          </span>
          {ti('s5.card.blocked')}
        </span>
      </Notice>
    );
  if (c && (c.state === 'failed' || c.state === 'backoff'))
    return (
      <Notice tone="warning" className="text-[13px]">
        <span data-testid="sql-failed" data-step={c.error_step ?? ''}>
          {ti('s3.card.failed', { step: c.error_step ?? '—' })}{' '}
          {serverText(c.error, c.error_l10n, i18n.language)}
        </span>
        <NetCause cause={c.cause} hints={c.hints} className="mt-1" />
      </Notice>
    );
  if (s.stale)
    return (
      <Notice tone="warning" className="text-[13px]">
        <span data-testid="sql-stale">{ti('s5.card.stale')}</span>
      </Notice>
    );
  return null;
}

function AcceptDialog({
  s,
  onClose,
  onDone,
}: {
  s: SqlSource;
  onClose: () => void;
  onDone: (n: SqlSource) => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [sure, setSure] = useState(false);
  const [changed, setChanged] = useState(false);
  const accept = useMutation({
    // the digest on screen when the button is clicked
    mutationFn: (digest: string) => sqlApi.acceptRisk(s.binding_id, digest),
    onSuccess: onDone,
    onError: (e) => {
      if (isApiError(e) && (e.code === 'privileges_changed' || e.code === 'conflict')) {
        setChanged(true);
        setSure(false);
        void qc.invalidateQueries({ queryKey: qkSql.source(s.binding_id) });
      }
    },
  });
  const handled =
    isApiError(accept.error) &&
    (accept.error.code === 'privileges_changed' || accept.error.code === 'conflict');
  const p = s.privileges;
  return (
    <Modal
      open
      title={ti('s5.card.acceptTitle', { name: s.device_name })}
      onClose={onClose}
      testId="sql-accept-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            disabled={!sure || !p.digest || p.state !== 'excess'}
            busy={accept.isPending}
            onClick={() => p.digest && accept.mutate(p.digest)}
            data-testid="sql-accept-do"
          >
            {ti('s2.card.acceptDo')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        {changed && (
          <Banner tone="warn" title={ti('s2.card.changed')}>
            <span data-testid="sql-accept-changed" />
          </Banner>
        )}
        <p className="m-0 text-[13.5px]">{ti('s5.card.acceptBody')}</p>
        <PrivilegeReportView report={p} title={false} source="db" />
        <Checkbox label={ti('s2.card.acceptCheck')} checked={sure} onChange={setSure} />
        {!handled && <ErrorBox error={accept.error} />}
      </div>
    </Modal>
  );
}

function WithdrawDialog({
  s,
  onClose,
  onDone,
}: {
  s: SqlSource;
  onClose: () => void;
  onDone: (n: SqlSource) => void;
}) {
  const ti = useInfraT();
  const w = useMutation({ mutationFn: () => sqlApi.withdrawRisk(s.binding_id), onSuccess: onDone });
  return (
    <Modal
      open
      title={ti('s2.card.withdrawTitle', { name: s.device_name })}
      onClose={onClose}
      testId="sql-withdraw-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            busy={w.isPending}
            onClick={() => w.mutate()}
            data-testid="sql-withdraw-do"
          >
            {ti('s2.card.withdrawDo')}
          </Button>
        </>
      }
    >
      <p className="m-0 text-[13.5px]">{ti('s5.card.withdrawBody')}</p>
      <ErrorBox error={w.error} />
    </Modal>
  );
}

function SqlPrivileges({ s }: { s: SqlSource }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [dialog, setDialog] = useState<'accept' | 'withdraw' | null>(null);
  const put = (n: SqlSource) => {
    qc.setQueryData(qkSql.source(n.binding_id), n);
    void qc.invalidateQueries({ queryKey: [...qkSql.all, 'list'] });
    setDialog(null);
  };
  const check = useMutation({
    mutationFn: () => sqlApi.checkPrivileges(s.binding_id),
    onSuccess: (n) => {
      put(n);
      toast.push('success', ti('s5.card.checked'));
    },
  });
  const p = s.privileges;
  const r = s.risk;
  return (
    <section className="grid gap-2" data-testid="sql-privileges" data-state={p.state}>
      <h3 className="m-0 text-[15px] font-semibold">{ti('s5.card.privTitle')}</h3>
      {r.accepted && r.current && (
        <Banner tone="down" title={ti('s5.card.acceptedMark')}>
          <span data-testid="sql-accepted">
            {r.accepted_at
              ? ti('s2.card.accepted', {
                  user: r.accepted_by ?? '—',
                  time: formatDateTime(r.accepted_at),
                })
              : ''}
          </span>
        </Banner>
      )}
      {/* the skip-rule count is the card's own line below (with the setting's link) */}
      <PrivilegeReportView report={p} title={false} source="db" omitNotes={['databases_skipped']} />
      {/* [infra-S5] owner item 40: databases the skip rule kept the check out of (a count only) */}
      {databasesSkippedOf(p) !== null && (
        <p
          className="m-0 text-[13px] text-ink-muted"
          data-testid="sql-dbs-skipped"
          data-n={databasesSkippedOf(p)}
        >
          {ti('s5.card.dbsSkipped', {
            count: databasesSkippedOf(p)!,
            n: formatNumber(databasesSkippedOf(p)!, 0),
          })}{' '}
          {isAdmin ? (
            <Link
              to={`/settings?tab=features#${limitAnchor(SQL_PRIVILEGE_SKIP_KEY)}`}
              className="text-accent-ink underline underline-offset-2"
              data-testid="sql-dbs-skipped-setting"
            >
              {ti(`limits.name.${SQL_PRIVILEGE_SKIP_KEY}`)}
            </Link>
          ) : (
            <span className="font-medium">{ti(`limits.name.${SQL_PRIVILEGE_SKIP_KEY}`)}</span>
          )}
        </p>
      )}
      {p.state === 'excess' && r.accepted && !r.current && (
        <p className="m-0 text-[13px] text-status-down" data-testid="sql-accept-old">
          {ti('s2.card.acceptedOld')}
        </p>
      )}
      {isAdmin && (
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            busy={check.isPending}
            onClick={() => check.mutate()}
            data-testid="sql-check"
          >
            {ti('s5.card.check')}
          </Button>
          {p.state === 'excess' && !(r.accepted && r.current) && (
            <Button
              size="sm"
              variant="danger"
              onClick={() => setDialog('accept')}
              data-testid="sql-accept"
            >
              {ti('s2.card.accept')}
            </Button>
          )}
          {r.accepted && (
            <Button size="sm" onClick={() => setDialog('withdraw')} data-testid="sql-withdraw">
              {ti('s2.card.withdraw')}
            </Button>
          )}
        </div>
      )}
      <ErrorBox error={check.error} />
      {dialog === 'accept' && <AcceptDialog s={s} onClose={() => setDialog(null)} onDone={put} />}
      {dialog === 'withdraw' && (
        <WithdrawDialog s={s} onClose={() => setDialog(null)} onDone={put} />
      )}
    </section>
  );
}

type BoundSensor = Sensor & { binding?: SensorBinding | null };

/** The summary of one instance, from its binding's own sensors (lead ruling: no SqlSource counts). */
export type SqlSummary = {
  /** database sensors with an overdue backup channel; null = no backup age read yet */
  overdue: BoundSensor[] | null;
  /** the rollups (null = the binding has no such sensor) and their value (null = not read yet) */
  jobs: { sensor: BoundSensor; value: number | null } | null;
  blocked: { sensor: BoundSensor; value: number | null } | null;
};

const primaryValue = (s: Sensor): number | null =>
  s.last_check_at === null
    ? null
    : ((s.channels.find((c) => c.key === s.primary_channel) ?? s.channels[0])?.last_value ?? null);

export function sqlSummaryOf(sensors: BoundSensor[], bindingId: number): SqlSummary {
  const mine = sensors.filter((s) => s.binding?.id === bindingId);
  const dbs = mine.filter(
    (s) => s.binding?.kind === 'instance' && s.binding.sensor_key === SQL_SENSOR.databases,
  );
  const backup = (s: Sensor) =>
    s.channels.filter((c) => (SQL_BACKUP_CHANNELS as readonly string[]).includes(c.key));
  const read = dbs.filter((s) => backup(s).some((c) => c.last_value !== null));
  const rollup = (key: string) => {
    const s = mine.find((x) => x.binding?.kind === 'rollup' && x.binding.sensor_key === key);
    return s ? { sensor: s, value: primaryValue(s) } : null;
  };
  return {
    overdue:
      read.length === 0
        ? null
        : read.filter((s) => backup(s).some((c) => c.status === 'warning' || c.status === 'down')),
    jobs: rollup(SQL_SENSOR.jobsFailed),
    blocked: rollup(SQL_SENSOR.blocked),
  };
}

function SensorLink({ s, children }: { s: Sensor; children: React.ReactNode }) {
  return (
    <Link to={`/sensors/${s.id}`} className="text-accent-ink underline underline-offset-2">
      {children}
    </Link>
  );
}

function Summary({ s }: { s: SqlSource }) {
  const ti = useInfraT();
  const q = useQuery({
    queryKey: qk.sensors({ device_id: s.device_id }),
    queryFn: () => endpoints.sensors({ device_id: s.device_id }),
    staleTime: 15_000,
  });
  if (!q.data) return q.error ? <ErrorBox error={q.error} /> : null;
  const sum = sqlSummaryOf(q.data.items as BoundSensor[], s.binding_id);
  const notRead = <span className="text-ink-muted">{ti('s5.card.sum.notRead')}</span>;
  const row = (id: string, label: string, body: React.ReactNode, bad = false) => (
    <li className="flex min-w-0 flex-wrap items-center gap-x-2" data-testid={`sql-sum-${id}`}>
      <StatusGlyph status={bad ? 'warning' : 'up'} size={13} />
      <b className="font-medium">{label}:</b> {body}
    </li>
  );
  const rollup = (r: SqlSummary['jobs'], id: string, key: string) =>
    r === null
      ? null
      : row(
          id,
          ti(`s5.card.sum.${key}`),
          r.value === null ? (
            notRead
          ) : (
            <SensorLink s={r.sensor}>
              {ti(`s5.card.sum.${key}N`, { count: r.value, n: formatNumber(r.value, 0) })}
            </SensorLink>
          ),
          (r.value ?? 0) > 0,
        );
  return (
    <section className="grid gap-1.5" data-testid="sql-summary">
      <h3 className="m-0 text-[15px] font-semibold">{ti('s5.card.sum.title')}</h3>
      <ul className="m-0 grid list-none gap-1 p-0 text-[13.5px]">
        {row(
          'backups',
          ti('s5.card.sum.backups'),
          sum.overdue === null ? (
            notRead
          ) : sum.overdue.length === 0 ? (
            ti('s5.card.sum.backupsNone')
          ) : (
            <span>
              {sum.overdue.map((d, i) => (
                <span key={d.id}>
                  {i > 0 && ', '}
                  <SensorLink s={d}>
                    <bdi dir="ltr">{d.binding?.instance_key ?? d.name}</bdi>
                  </SensorLink>
                </span>
              ))}
            </span>
          ),
          (sum.overdue?.length ?? 0) > 0,
        )}
        {isExpress(s.about)
          ? row('jobs', ti('s5.card.sum.jobs'), ti('s5.card.sum.noAgent'))
          : rollup(sum.jobs, 'jobs', 'jobs')}
        {rollup(sum.blocked, 'blocked', 'blocked')}
      </ul>
    </section>
  );
}

export function InstanceCard({ source: s }: { source: SqlSource }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  // [infra-S5] S5-F4: the AG device offer (item 22), confirm-only
  const [agOffer, setAgOffer] = useState<AgOffer | null>(null);
  const inst = s.about?.instance_name ?? null;
  const topo = topologyKey(s.topology, inst);
  const fci = s.topology === 'fci' || s.topology === 'fci_ag';
  const withAg = s.topology === 'ag_replica' || s.topology === 'fci_ag';
  return (
    <Card title={inst ? ti('s5.card.titleNamed', { instance: inst }) : ti('s5.card.titleDefault')}>
      <div className="grid gap-5" data-testid="sql-card" data-binding={s.binding_id}>
        <div className="grid gap-1.5">
          <div className="flex flex-wrap items-center gap-2 text-[14px]" data-testid="sql-header">
            {s.about ? (
              <SqlAboutText about={s.about} />
            ) : (
              <span className="text-ink-muted">{ti('s5.card.notRead')}</span>
            )}
            <VersionBadge status={s.version_status} phase={s.support?.phase} />
            <SupportText support={s.support} />
          </div>
          {isExpress(s.about) && (
            <p className="m-0 text-[13px] text-ink-muted" data-testid="sql-express">
              {ti('s5.card.express')}
            </p>
          )}
          {isAzure(s.about) && (
            <p className="m-0 text-[13px] text-ink-muted" data-testid="sql-azure">
              {ti('s5.bind.azure')}
            </p>
          )}
          {s.collection?.last_success_at && (
            <p className="m-0 text-[13px] text-ink-muted" data-testid="sql-last-success">
              {ti('s3.card.lastSuccess', { time: formatDateTime(s.collection.last_success_at) })}
            </p>
          )}
          <CollectionLine s={s} />
        </div>
        <section className="grid gap-1.5" data-testid="sql-topology" data-topology={topo}>
          <h3 className="m-0 text-[15px] font-semibold">{ti('s5.topo.title')}</h3>
          <p className="m-0 text-[13.5px]">
            {ti(`s5.card.topo.${topo}`, { instance: inst ?? '' })}
          </p>
          {fci && (
            <p className="m-0 text-[13.5px]" data-testid="sql-fci-owner">
              {s.fci_owner_node ? (
                <>
                  {ti('s5.card.ownerNode')}{' '}
                  <bdi dir="ltr" className="font-medium">
                    {s.fci_owner_node}
                  </bdi>
                </>
              ) : (
                <span className="text-ink-muted">{ti('s5.card.ownerUnknown')}</span>
              )}
            </p>
          )}
          {withAg && (
            <AgList
              ags={s.ag}
              testId="sql-ag"
              action={
                isAdmin
                  ? (a) => (
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setAgOffer(a)}
                        data-testid="sql-ag-offer"
                      >
                        {ti('s5.ag.offer')}
                      </Button>
                    )
                  : undefined
              }
            />
          )}
          {agOffer && <AgDialog source={s} offer={agOffer} onClose={() => setAgOffer(null)} />}
        </section>
        <Summary s={s} />
        <SqlPrivileges s={s} />
      </div>
    </Card>
  );
}

/** Every instance card of a device: one per `mssql_instance` binding (nothing while OFF). */
export function InstanceCards({ deviceId }: { deviceId: number }) {
  const ids = useSqlBindingIds(deviceId);
  const qs = useQueries({
    queries: ids.map((id) => ({
      queryKey: qkSql.source(id),
      queryFn: () => sqlApi.source(id),
      staleTime: 15_000,
    })),
  });
  if (ids.length === 0) return null;
  return (
    <>
      {qs.map((q, i) =>
        q.data ? (
          <InstanceCard key={ids[i]} source={q.data} />
        ) : q.error ? (
          <ErrorBox key={ids[i]} error={q.error} />
        ) : null,
      )}
    </>
  );
}
