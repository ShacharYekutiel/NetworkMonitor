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

export function VersionBadge({ status }: { status: VersionStatus | null }) {
  const ti = useInfraT();
  const s = status ?? 'unknown';
  return (
    <Chip className={TONE[s]} title={ti(`f0.version.${s}`)}>
      <span data-testid="version-badge" data-status={s}>
        {ti(`f0.version.${s}`)}
      </span>
    </Chip>
  );
}
