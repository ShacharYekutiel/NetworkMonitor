// [infra-S1] S1-F6: maintenance windows NetworkMonitor opened for an ESXi host in maintenance mode
// (api.md `MaintenanceWindow.infra_follow = "host"`; the network lead's condition, 2026-12-03): labelled
// "Opened by VMware maintenance follow", never edited (the server answers 409 infra_follow_window),
// and ended early only by a delete whose confirmation says it does not re-open for that period.
import { useInfraT } from '../../../i18n/infra';

/** The additive key, read without widening the shared type. */
export function isInfraFollowWindow(w: object | null | undefined): boolean {
  return (w as { infra_follow?: unknown } | null | undefined)?.infra_follow === 'host';
}

export function FollowWindowTag({ className }: { className?: string }) {
  const ti = useInfraT();
  return (
    <span className={className} title={ti('s1.mw.noEdit')} data-testid="mw-infra-follow">
      {ti('s1.mw.label')}
    </span>
  );
}

/** The reason line under a follow window (list row and its expanded detail). */
export function FollowWindowReason({ testId = 'mw-infra-follow-reason' }: { testId?: string }) {
  const ti = useInfraT();
  return (
    <span className="block text-[13px] text-ink-muted" data-testid={testId}>
      {ti('s1.mw.reason')}
    </span>
  );
}

/** Title and message of the delete confirmation of a follow window. */
export function useFollowDeleteTexts(): (name: string) => { title: string; message: string } {
  const ti = useInfraT();
  return (name) => ({ title: ti('s1.mw.deleteTitle'), message: ti('s1.mw.deleteBody', { name }) });
}
