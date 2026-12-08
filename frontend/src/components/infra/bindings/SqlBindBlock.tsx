// [infra-S5] S5-F2: the `sql` block of the bind dialog for `mssql_instance` (api.md § [infra-S5]
// `BindingPreview.sql` and the apply body `sql: {accept_risk_digest?}`; architecture § IT.10): what
// was read (edition, version and level, host OS, instance) with the version / support badge, or why
// nothing could be read (the connection test's reasons); the topology line (standalone / named
// instance / failover cluster instance — "the owner node comes from the cluster" — / availability
// group replica, with each AG and its device when one exists); the privilege report with the
// explicit "I accept the risk" step for a login that can change the server (without it the binding
// is created blocked); and per set what was found and when the set's limit was reached. Express has
// no SQL Server Agent, so no jobs are read (said here). No statement text is ever shown: sets and
// queries are named by id. A 409 privileges_changed on apply reads the preview again (the dialog
// does it; this block says so).
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { BindingSupport, VersionStatus } from '../../../api/infra';
import {
  isAzure,
  isExpress,
  type SqlBindBody,
  type SqlPreview,
  type SqlTopology,
} from '../../../api/infraSql';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { Banner } from '../../kit';
import { Checkbox, Notice } from '../../ui';
import { dbReasonText, SqlAboutText } from '../credentials/DbTestDialog';
import { SetCapLine } from '../storage/SetCapLine';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { SupportText } from './SupportText';
import { VersionBadge } from './VersionBadge';

/** The template this block belongs to. */
export const SQL_TEMPLATE = 'mssql_instance';

/** What the user chose in the block (kept by the dialog; reset with every new preview). */
export type SqlBindChoice = { acceptRisk: boolean };
export function initialSqlChoice(): SqlBindChoice {
  return { acceptRisk: false };
}

/** The apply body's `sql` key: the digest only for an excess login the user accepted. */
export function sqlBindBody(p: SqlPreview, c: SqlBindChoice): SqlBindBody {
  return p.privileges.state === 'excess' && c.acceptRisk && p.privileges.digest
    ? { accept_risk_digest: p.privileges.digest }
    : {};
}

/** The topology text key: a standalone instance is "named" when it has an instance name. */
export function topologyKey(t: SqlTopology | null, instance: string | null | undefined): string {
  if (t === 'standalone') return instance ? 'named' : 'standalone';
  return t ?? 'unknown';
}

/** The AG list of a preview / source: each AG by name, its listener, a link to its device. */
export function AgList({
  ags,
  testId,
  action,
}: {
  ags: { ag: string; listener: string | null; device_id: number | null }[];
  testId: string;
  /** [infra-S5] S5-F4: an action next to an AG without a device (the card's "Create device…") */
  action?: (a: { ag: string; listener: string | null }) => ReactNode;
}) {
  const ti = useInfraT();
  if (ags.length === 0) return null;
  return (
    <ul className="m-0 grid list-none gap-1 p-0 text-[13.5px]" data-testid={testId}>
      {ags.map((a) => (
        <li key={a.ag} className="min-w-0" data-testid={`${testId}-item`} data-ag={a.ag}>
          {a.device_id !== null ? (
            <Link
              to={`/devices/${a.device_id}`}
              className="font-medium text-accent-ink underline underline-offset-2"
            >
              <bdi dir="ltr">{a.ag}</bdi>
            </Link>
          ) : (
            <bdi dir="ltr" className="font-medium">
              {a.ag}
            </bdi>
          )}
          {a.listener && (
            <span className="text-ink-muted">
              {' · '}
              {ti('s5.topo.listener')} <bdi dir="ltr">{a.listener}</bdi>
            </span>
          )}
          {a.device_id === null && (
            <span className="text-ink-muted">
              {' · '}
              {ti('s5.topo.noDevice')}
            </span>
          )}
          {a.device_id === null && action && <> {action(a)}</>}
        </li>
      ))}
    </ul>
  );
}

export function SqlBindBlock({
  preview: p,
  versionStatus,
  support,
  value,
  onChange,
  privilegesChanged,
}: {
  preview: SqlPreview;
  /** the preview's version status and vendor support (BindingPreview top level) */
  versionStatus: VersionStatus | null;
  support: BindingSupport | null | undefined;
  value: SqlBindChoice;
  onChange: (c: SqlBindChoice) => void;
  /** the apply answered 409 privileges_changed and the preview was read again */
  privilegesChanged?: boolean;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const excess = p.privileges.state === 'excess';
  const err = p.about_error;
  const errText = err ? dbReasonText(ti, i18n.language, err.reason, err.message_l10n) : '';
  const sets = Object.keys(p.counts).sort();
  const topo = topologyKey(p.topology, p.about?.instance_name);
  const withAg = p.topology === 'ag_replica' || p.topology === 'fci_ag';
  return (
    <div className="grid gap-5 rounded-xl border border-line p-4" data-testid="sql-bind">
      <div className="grid gap-1.5">
        <h3 className="m-0 text-[15px] font-semibold">{ti('s5.bind.title')}</h3>
        {p.about ? (
          <>
            <p
              className="m-0 flex flex-wrap items-center gap-2 text-[13.5px]"
              data-testid="sql-bind-about"
            >
              <SqlAboutText about={p.about} />
              <VersionBadge status={versionStatus} phase={support?.phase} />
              <SupportText support={support} />
            </p>
            {isExpress(p.about) && (
              <p className="m-0 text-[13px] text-ink-muted" data-testid="sql-bind-express">
                {ti('s5.bind.express')}
              </p>
            )}
            {isAzure(p.about) && (
              <p className="m-0 text-[13px] text-ink-muted" data-testid="sql-bind-azure">
                {ti('s5.bind.azure')}
              </p>
            )}
          </>
        ) : (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="sql-bind-nologin" className="grid gap-1">
              <span>{ti('s5.bind.noLogin')}</span>
              {err && errText && (
                <span data-testid="sql-bind-about-error" data-reason={err.reason ?? ''}>
                  {errText}
                </span>
              )}
            </span>
          </Notice>
        )}
      </div>

      <section className="grid gap-1.5" data-testid="sql-bind-topology" data-topology={topo}>
        <h3 className="m-0 text-[15px] font-semibold">{ti('s5.topo.title')}</h3>
        <p className="m-0 text-[13.5px]">
          {ti(`s5.topo.${topo}`, { instance: p.about?.instance_name ?? '' })}
        </p>
        {withAg && <AgList ags={p.ag_offers} testId="sql-bind-ag" />}
      </section>

      {privilegesChanged && (
        <Banner tone="warn" title={ti('s5.bind.accept.changed')}>
          <span data-testid="sql-bind-priv-changed" />
        </Banner>
      )}
      <PrivilegeReportView report={p.privileges} source="db" />
      {excess && (
        <div
          className="grid gap-2 rounded-lg bg-status-down-soft px-4 py-3"
          data-testid="sql-bind-accept"
        >
          <b className="text-[14px]">{ti('s5.bind.accept.title')}</b>
          <p className="m-0 text-[13px]">{ti('s5.bind.accept.body')}</p>
          <Checkbox
            label={ti('s5.bind.accept.check')}
            checked={value.acceptRisk}
            disabled={!p.privileges.digest}
            onChange={(v) => onChange({ ...value, acceptRisk: v })}
          />
          {!value.acceptRisk && (
            <p
              className="m-0 text-[13px] font-medium"
              data-testid="sql-bind-blocked-note"
              data-blocking={p.privileges.blocking}
            >
              {p.privileges.blocking
                ? ti('s5.bind.accept.blockedNote')
                : ti('s5.bind.accept.warnNote')}
            </p>
          )}
        </div>
      )}

      {sets.length > 0 && (
        <section className="grid gap-2" data-testid="sql-bind-sets">
          <h3 className="m-0 text-[15px] font-semibold">{ti('s2.bind.setsTitle')}</h3>
          <ul className="m-0 grid list-none gap-1.5 p-0 text-[14px]">
            {sets.map((s) => {
              const c = p.counts[s];
              const name = ti(`s5.set.${s}`, { defaultValue: s });
              return (
                <li
                  key={s}
                  className="grid gap-0.5"
                  data-testid="sql-bind-set"
                  data-set={s}
                  data-capped={c.capped}
                >
                  <span>
                    <b dir="auto">{name}</b>
                    {': '}
                    {c.rows === 0
                      ? ti('f0.bind.nothingFound')
                      : ti('s2.bind.found', { count: c.rows, n: formatNumber(c.rows, 0) })}
                    {c.rows > 0 && (
                      <span className="text-ink-muted">
                        {' — '}
                        {c.with_sensor === 0
                          ? ti('s2.bind.noSensor')
                          : c.with_sensor === c.rows
                            ? ti('s2.bind.eachSensor')
                            : ti('s2.bind.someSensor', {
                                count: c.with_sensor,
                                n: formatNumber(c.with_sensor, 0),
                              })}
                      </span>
                    )}
                  </span>
                  {c.capped && c.cap && (
                    <SetCapLine cap={c.cap} admin={isAdmin} testId="sql-bind-capped" />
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
