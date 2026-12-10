// [infra-S3] S3-F3: the Windows server strip and card of a server's device page (architecture
// § IT.8.9; api.md § [infra-S3] `GET /api/infra/servers/{device_id}`): the OS caption, version and
// product type with the version badge and the vendor-support phase, the account kind (never the
// user name), the collection state of the `winrm` source — blocked (the account can change the
// server) or failed at a step — and the privilege card (accept / withdraw). Shown while
// `infra_servers` is ON for a device with a `winrm` binding; nothing is requested while it is OFF.
// Last boot / uptime and the pending-reboot badge come from `WinrmHost.last_boot`, `uptime_s`,
// `pending_reboot` (97ec680; null → not shown).
import { useTranslation } from 'react-i18next';
import type { WinrmHost } from '../../../api/infraServers';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatDateTime } from '../../../lib/format';
import { StatusGlyph } from '../../Status';
import { Card, Notice } from '../../ui';
import { SupportText } from '../bindings/SupportText';
import { VersionBadge } from '../bindings/VersionBadge';
import { PrivilegeCard } from '../servers/PrivilegeCard';
import { productTypeText } from '../credentials/WinrmTestDialog';
import { NetCause } from '../../NetCause';

/** The `winrm` collection line: blocked, failed at a step, or nothing to say. */
export function WinrmCollectionLine({ host }: { host: WinrmHost }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const c = host.collection;
  if (c?.state === 'blocked')
    return (
      <Notice tone="warning" className="text-[13px]">
        <span data-testid="win-blocked" className="inline-flex items-start gap-1.5">
          <span className="mt-0.5 shrink-0">
            <StatusGlyph status="down" size={14} />
          </span>
          {ti('s3.card.blocked')}
        </span>
      </Notice>
    );
  if (c && (c.state === 'failed' || c.state === 'backoff'))
    return (
      <Notice tone="warning" className="text-[13px]">
        <span data-testid="win-failed" data-step={c.error_step ?? ''}>
          {ti('s3.card.failed', { step: c.error_step ?? '—' })}{' '}
          {serverText(c.error, c.error_l10n, i18n.language)}
        </span>
        <NetCause cause={c.cause} hints={c.hints} className="mt-1" />
      </Notice>
    );
  if (host.stale)
    return (
      <Notice tone="warning" className="text-[13px]">
        <span data-testid="win-stale">{ti('s3.card.stale')}</span>
      </Notice>
    );
  return null;
}

/** "Up 12 d 3 h · last boot …" and the pending-reboot badge with its reasons. */
export function BootLine({ host }: { host: WinrmHost }) {
  const ti = useInfraT();
  const pr = host.pending_reboot;
  if (!host.last_boot && !pr) return null;
  return (
    <p
      className="m-0 flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px]"
      data-testid="win-boot"
    >
      {host.last_boot && (
        <span className="text-ink-muted" data-testid="win-last-boot">
          {host.uptime_s !== null && host.uptime_s !== undefined && (
            <>{ti('s3.card.uptime', { up: uptimeText(ti, host.uptime_s) })} · </>
          )}
          {ti('s3.card.lastBoot', { time: formatDateTime(host.last_boot) })}
        </span>
      )}
      {pr?.pending && (
        <span
          className="inline-flex h-[22px] items-center gap-1 whitespace-nowrap rounded-full bg-status-warning-soft pe-2 ps-1.5 text-xs font-semibold text-status-warning"
          data-testid="win-pending-reboot"
          title={pr.reasons
            .map((r) => ti(`s3.card.rebootReason.${r}`, { defaultValue: r }))
            .join(', ')}
        >
          <StatusGlyph status="warning" />
          {ti('s3.card.pendingReboot')}
        </span>
      )}
      {pr?.pending && pr.reasons.length > 0 && (
        <span className="text-xs text-ink-muted" data-testid="win-reboot-reasons">
          {pr.reasons.map((r) => ti(`s3.card.rebootReason.${r}`, { defaultValue: r })).join(', ')}
        </span>
      )}
    </p>
  );
}

/** "12 d 3 h", "5 h 20 min", "7 min". */
export function uptimeText(ti: ReturnType<typeof useInfraT>, s: number): string {
  const d = Math.floor(s / 86_400);
  const h = Math.floor((s % 86_400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return ti('s3.card.upDays', { d, h });
  if (h > 0) return ti('s3.card.upHours', { h, m });
  return ti('s3.card.upMinutes', { m });
}

export function WindowsCard({ host }: { host: WinrmHost }) {
  const ti = useInfraT();
  const os = host.os;
  return (
    <Card title={ti('s3.card.title')}>
      <div className="grid gap-5" data-testid="win-card" data-device={host.device_id}>
        <div className="grid gap-1.5">
          <div className="flex flex-wrap items-center gap-2 text-[14px]" data-testid="win-header">
            {os.caption && (
              <bdi dir="ltr" className="font-medium" data-testid="win-os">
                {os.caption}
              </bdi>
            )}
            {os.version && (
              <bdi dir="ltr" className="text-ink-muted" data-testid="win-version">
                {os.version}
              </bdi>
            )}
            {productTypeText(ti, os.product_type) && (
              <span className="text-ink-muted" data-testid="win-product-type">
                · {productTypeText(ti, os.product_type)}
              </span>
            )}
            <VersionBadge status={host.version_status} phase={host.support?.phase} />
            <SupportText support={host.support} />
          </div>
          <BootLine host={host} />
          {host.account_kind && (
            <p className="m-0 text-[13px] text-ink-muted" data-testid="win-account">
              {ti(`s3.card.account.${host.account_kind}`)}
            </p>
          )}
          {host.collection?.last_success_at && (
            <p className="m-0 text-[13px] text-ink-muted" data-testid="win-last-success">
              {ti('s3.card.lastSuccess', { time: formatDateTime(host.collection.last_success_at) })}
            </p>
          )}
          <WinrmCollectionLine host={host} />
        </div>
        <PrivilegeCard host={host} />
      </div>
    </Card>
  );
}
