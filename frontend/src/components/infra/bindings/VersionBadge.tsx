// [infra-F0] The version status of a binding: vendor-supported / out of vendor support — best
// effort / newer than this template — partial / not detected (product rule (b)).
import type { VersionStatus } from '../../../api/infra';
import { useInfraT } from '../../../i18n/infra';
import { Chip } from '../../ui';

const TONE: Record<VersionStatus, string> = {
  supported: '!bg-status-up-soft !text-status-up',
  best_effort: '!bg-status-warning-soft !text-status-warning',
  newer: '!bg-status-warning-soft !text-status-warning',
  unknown: '',
};

/** A counted phase that is reduced vendor support, not full support: VMware "technical guidance"
 * (general support ended, no new patches; ESXi finding 5), NetApp "limited" (fixes for critical
 * issues only) and Microsoft "extended" (security updates only) — ONTAP 9.12.1P5 round, finding 5.
 * Each gets its own badge label and support line, in a warning tone; only full / general /
 * mainstream support reads "Vendor-supported". */
export const REDUCED_PHASES: ReadonlySet<string> = new Set([
  'technical_guidance',
  'limited',
  'extended',
]);

export function VersionBadge({
  status,
  phase,
}: {
  status: VersionStatus | null;
  /** `support.phase` of the same binding (api.md `Binding.support`); none: today's badge. */
  phase?: string | null;
}) {
  const ti = useInfraT();
  const s = status ?? 'unknown';
  const reduced = s === 'supported' && !!phase && REDUCED_PHASES.has(phase);
  const label = reduced ? ti(`f0.version.${phase}`) : ti(`f0.version.${s}`);
  return (
    <Chip className={reduced ? TONE.best_effort : TONE[s]} title={label}>
      <span data-testid="version-badge" data-status={s} data-phase={phase ?? undefined}>
        {label}
      </span>
    </Chip>
  );
}
