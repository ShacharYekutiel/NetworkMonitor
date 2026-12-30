// [idea-S4] Connection health (`/connection-health`, feature `connection_health`, OFF by default):
// every connection NetworkMonitor keeps to the outside in one place — AWS connections and inventory
// accounts, the infrastructure collectors per device and source, and credentials paused after failed
// sign-ins — with the last Test / success, the error and a certificate's expiry where it is known.
// Read only: nothing is tested from this page (each card's own Test stays where it is).
// [1.11 stage G] also every device's SNMP connection (from its SNMP sensors' stored status) and the
// SSH login of the configuration backup (while config backup is ON), with the credential in effect
// by name only.
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import {
  connHealthApi,
  HEALTHS,
  qkch,
  type ChAwsAccount,
  type ChAwsConnection,
  type ChCredentialOrigin,
  type ChInfra,
  type ChSnmp,
  type ChSsh,
  type ChPaused,
  type Health,
} from '../api/connHealth';
import {
  Card,
  cx,
  Empty,
  ErrorBox,
  Loading,
  PageHeader,
  TAG,
  TAG_TONE,
  td,
  th,
} from '../components/ui';
import { useInfraT } from '../i18n/infra';
import { formatDateTime, formatRelative } from '../lib/format';

const TONE: Record<Health, string> = {
  ok: TAG_TONE.up,
  failing: TAG_TONE.down,
  paused: TAG_TONE.warning,
  disabled: TAG_TONE.paused,
  unknown: TAG_TONE.neutral,
};

function HealthTag({ h }: { h: Health }) {
  const ti = useInfraT();
  return (
    <span className={cx(TAG, TONE[h])} data-health={h}>
      {ti(`connHealth.health.${h}`)}
    </span>
  );
}

function When({ at }: { at: string | null | undefined }) {
  if (!at) return <span className="text-ink-subtle">—</span>;
  return <span title={formatDateTime(at)}>{formatRelative(at)}</span>;
}

function Table({ head, children }: { head: string[]; children: React.ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr>
            {head.map((h) => (
              <th key={h} className={th}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

function CertCell({ c }: { c: ChAwsConnection['certificate'] }) {
  const ti = useInfraT();
  if (!c || c.days_left === null)
    return <span className="text-ink-subtle">{ti('connHealth.noCert')}</span>;
  const days = Math.floor(c.days_left);
  return (
    <span
      className={c.expiring || days <= 0 ? 'text-status-down' : undefined}
      title={c.not_after ? formatDateTime(c.not_after) : undefined}
      data-testid="ch-cert"
    >
      {days <= 0 ? ti('connHealth.certExpired') : ti('connHealth.certDays', { count: days })}
    </span>
  );
}

function AwsConnections({ rows }: { rows: ChAwsConnection[] }) {
  const ti = useInfraT();
  if (!rows.length) return null;
  return (
    <Card title={ti('connHealth.aws')} bodyClassName="p-0">
      <Table
        head={[
          ti('connHealth.col.name'),
          ti('connHealth.col.state'),
          ti('connHealth.col.lastTest'),
          ti('connHealth.col.error'),
          ti('connHealth.col.certificate'),
        ]}
      >
        {rows.map((r) => (
          <tr key={r.id} data-testid={`ch-aws-${r.id}`}>
            <td className={td}>
              <Link to="/settings?tab=aws" className="font-medium text-ink hover:underline">
                <bdi dir="auto">{r.name}</bdi>
              </Link>
            </td>
            <td className={td}>
              <HealthTag h={r.health} />
            </td>
            <td className={td}>
              <When at={r.last_test?.at} />
            </td>
            <td className={cx(td, 'font-mono text-[13px]')}>{r.last_test?.error_code ?? '—'}</td>
            <td className={td}>
              <CertCell c={r.certificate} />
            </td>
          </tr>
        ))}
      </Table>
    </Card>
  );
}

function AwsAccounts({ rows }: { rows: ChAwsAccount[] }) {
  const ti = useInfraT();
  if (!rows.length) return null;
  return (
    <Card title={ti('connHealth.accounts')} bodyClassName="p-0">
      <Table
        head={[
          ti('connHealth.col.name'),
          ti('connHealth.col.state'),
          ti('connHealth.col.lastRefresh'),
          ti('connHealth.col.error'),
          ti('connHealth.col.lastTest'),
        ]}
      >
        {rows.map((r) => (
          <tr key={r.id} data-testid={`ch-account-${r.id}`}>
            <td className={td}>
              <bdi dir="auto">{r.name}</bdi>
              <div className="num text-xs text-ink-muted">
                <bdi dir="ltr">{r.account_id}</bdi>
              </div>
            </td>
            <td className={td}>
              <HealthTag h={r.health} />
            </td>
            <td className={td}>
              <When at={r.last_refresh} />
            </td>
            <td className={cx(td, 'font-mono text-[13px]')}>{r.error_code ?? '—'}</td>
            <td className={td}>
              <When at={r.last_test?.at} />
            </td>
          </tr>
        ))}
      </Table>
    </Card>
  );
}

function Infra({ rows }: { rows: ChInfra[] }) {
  const ti = useInfraT();
  if (!rows.length) return null;
  return (
    <Card title={ti('connHealth.infra')} bodyClassName="p-0">
      <Table
        head={[
          ti('connHealth.col.device'),
          ti('connHealth.col.source'),
          ti('connHealth.col.state'),
          ti('connHealth.col.lastSuccess'),
          ti('connHealth.col.lastAttempt'),
          ti('connHealth.col.error'),
          ti('connHealth.col.credential'),
          ti('connHealth.col.passwordExpiry'),
        ]}
      >
        {rows.map((r) => (
          <tr
            key={`${r.device_id}-${r.source}`}
            data-testid={`ch-infra-${r.device_id}-${r.source}`}
          >
            <td className={td}>
              <Link to={`/devices/${r.device_id}`} className="font-medium text-ink hover:underline">
                <bdi dir="auto">{r.device_name}</bdi>
              </Link>
              <div className="num text-xs text-ink-muted">
                <bdi dir="ltr">{r.host}</bdi>
              </div>
            </td>
            <td className={td}>
              {ti(`connHealth.source.${r.source}`, { defaultValue: r.source })}
            </td>
            <td className={td}>
              <HealthTag h={r.health} />
              {r.auth_failures > 0 && (
                <div className="text-xs text-status-down">
                  {ti('connHealth.authFailures', { count: r.auth_failures })}
                </div>
              )}
            </td>
            <td className={td}>
              <When at={r.last_success_at} />
            </td>
            <td className={td}>
              <When at={r.last_attempt_at} />
            </td>
            <td className={cx(td, 'max-w-[28rem] whitespace-normal text-xs')}>
              <bdi dir="auto">{r.error ?? '—'}</bdi>
            </td>
            <td className={td}>
              {r.credential?.kind === 'profile' ? (
                <bdi dir="auto">{r.credential.name}</bdi>
              ) : r.credential?.kind === 'manual' ? (
                ti('connHealth.manual')
              ) : (
                '—'
              )}
            </td>
            <td className={cx(td, 'text-ink-muted')} data-testid="ch-pw-expiry">
              {/* never known to NetworkMonitor (password_expires_at is null): shown, not blank */}
              {r.password_expires_at ?? ti('connHealth.unknown')}
            </td>
          </tr>
        ))}
      </Table>
    </Card>
  );
}

/** [1.11 stage G] the credential in effect, by name only */
function OriginCell({ c }: { c: ChCredentialOrigin }) {
  const ti = useInfraT();
  if (!c) return <>—</>;
  if (c.kind === 'profile') return <>{ti('connHealth.cred.profile', { name: c.name ?? '' })}</>;
  if (c.kind === 'group') return <>{ti('connHealth.cred.group', { group: c.group_name ?? '' })}</>;
  return <>{ti(`connHealth.cred.${c.kind}`)}</>;
}

function DeviceCell({ id, name, host }: { id: number; name: string; host: string }) {
  return (
    <td className={td}>
      <Link to={`/devices/${id}`} className="font-medium text-ink hover:underline">
        <bdi dir="auto">{name}</bdi>
      </Link>
      <div className="num text-xs text-ink-muted">
        <bdi dir="ltr">{host}</bdi>
      </div>
    </td>
  );
}

function Snmp({ rows }: { rows: ChSnmp[] }) {
  const ti = useInfraT();
  if (!rows.length) return null;
  return (
    <Card title={ti('connHealth.snmp')} bodyClassName="p-0">
      <div data-testid="ch-snmp">
        <Table
          head={[
            ti('connHealth.col.device'),
            ti('connHealth.col.state'),
            ti('connHealth.colG.lastCheck'),
            ti('connHealth.colG.upSince'),
            ti('connHealth.col.error'),
            ti('connHealth.col.credential'),
            ti('connHealth.colG.sensors'),
          ]}
        >
          {rows.map((r) => (
            <tr key={r.device_id} data-testid={`ch-snmp-${r.device_id}`}>
              <DeviceCell id={r.device_id} name={r.device_name} host={r.host} />
              <td className={td}>
                <HealthTag h={r.health} />
              </td>
              <td className={td}>
                <When at={r.last_check_at} />
              </td>
              <td className={td}>
                <When at={r.up_since} />
              </td>
              <td className={cx(td, 'max-w-[28rem] whitespace-normal text-xs')}>
                <bdi dir="auto">{r.error ?? '—'}</bdi>
              </td>
              <td className={td}>
                <OriginCell c={r.credential} />
              </td>
              <td className={cx(td, 'num')}>{r.sensors}</td>
            </tr>
          ))}
        </Table>
      </div>
    </Card>
  );
}

function Ssh({ rows }: { rows: ChSsh[] }) {
  const ti = useInfraT();
  if (!rows.length) return null;
  return (
    <Card title={ti('connHealth.ssh')} bodyClassName="p-0">
      <div data-testid="ch-ssh">
        <Table
          head={[
            ti('connHealth.col.device'),
            ti('connHealth.col.state'),
            ti('connHealth.colG.result'),
            ti('connHealth.col.lastSuccess'),
            ti('connHealth.col.lastAttempt'),
            ti('connHealth.col.error'),
            ti('connHealth.col.credential'),
          ]}
        >
          {rows.map((r) => (
            <tr key={r.device_id} data-testid={`ch-ssh-${r.device_id}`}>
              <DeviceCell id={r.device_id} name={r.device_name} host={r.host} />
              <td className={td}>
                <HealthTag h={r.health} />
                {r.consecutive_failures > 1 && (
                  <div className="text-xs text-status-down">
                    {ti('connHealth.colG.failures')}:{' '}
                    <span className="num">{r.consecutive_failures}</span>
                  </div>
                )}
              </td>
              <td className={td}>
                {r.last_result ? ti(`connHealth.result.${r.last_result}`) : '—'}
              </td>
              <td className={td}>
                <When at={r.last_success_at} />
              </td>
              <td className={td}>
                <When at={r.last_attempt_at} />
              </td>
              <td className={cx(td, 'max-w-[28rem] whitespace-normal text-xs')}>
                {r.error_code ? (
                  ti(`connHealth.sshError.${r.error_code}`, { defaultValue: r.error_code })
                ) : (
                  <bdi dir="auto">{r.error ?? '—'}</bdi>
                )}
              </td>
              <td className={td}>
                <OriginCell c={r.credential} />
              </td>
            </tr>
          ))}
        </Table>
      </div>
    </Card>
  );
}

function Paused({ rows }: { rows: ChPaused[] }) {
  const ti = useInfraT();
  if (!rows.length) return null;
  return (
    <Card title={ti('connHealth.paused')} bodyClassName="p-0">
      <Table
        head={[
          ti('connHealth.col.credential'),
          ti('connHealth.col.until'),
          ti('connHealth.col.targets'),
        ]}
      >
        {rows.map((r, i) => (
          <tr key={i} data-testid="ch-paused">
            <td className={td}>
              {r.credential.kind === 'profile' ? (
                <bdi dir="auto">{r.credential.name}</bdi>
              ) : (
                ti('connHealth.manual')
              )}
            </td>
            <td className={td}>{r.paused_until ? formatDateTime(r.paused_until) : '—'}</td>
            <td className={cx(td, 'num')}>{r.failed_targets}</td>
          </tr>
        ))}
      </Table>
    </Card>
  );
}

export function ConnectionHealthPage() {
  const ti = useInfraT();
  const q = useQuery({ queryKey: qkch.all, queryFn: connHealthApi.get, refetchInterval: 60_000 });
  const d = q.data;
  const any =
    !!d &&
    (d.cloud_connections.length > 0 ||
      (d.cloud_accounts?.length ?? 0) > 0 ||
      (d.infra?.length ?? 0) > 0 ||
      (d.paused_credentials?.length ?? 0) > 0 ||
      (d.snmp?.length ?? 0) > 0 ||
      (d.ssh?.length ?? 0) > 0);
  return (
    <div className="space-y-4" data-testid="connection-health">
      <PageHeader
        title={ti('connHealth.title')}
        subtitle={ti('connHealth.subtitle')}
        back={false}
      />
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      {d && (
        <>
          <div className="flex flex-wrap gap-2" data-testid="ch-summary">
            {HEALTHS.map((h) => (
              <span key={h} className={cx(TAG, TONE[h], 'text-sm')} data-health={h}>
                {ti(`connHealth.summary.${h}`)}: <span className="num">{d.summary[h]}</span>
              </span>
            ))}
          </div>
          {!any && <Empty>{ti('connHealth.none')}</Empty>}
          <AwsConnections rows={d.cloud_connections} />
          {d.cloud_accounts && <AwsAccounts rows={d.cloud_accounts} />}
          {d.infra && <Infra rows={d.infra} />}
          {d.paused_credentials && <Paused rows={d.paused_credentials} />}
          {d.snmp && <Snmp rows={d.snmp} />}
          {d.ssh && <Ssh rows={d.ssh} />}
          <p className="m-0 mx-1 text-xs text-ink-subtle">{ti('connHealth.passwordUnknown')}</p>
        </>
      )}
    </div>
  );
}
