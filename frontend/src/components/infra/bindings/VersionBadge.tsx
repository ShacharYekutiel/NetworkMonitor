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

/** ESXi finding 5: a counted phase that is not real vendor support any more — general support
 * has ended (VMware "technical guidance": no new patches). Its own label, a warning tone. */
const REDUCED_PHASES = new Set(['technical_guidance']);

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
