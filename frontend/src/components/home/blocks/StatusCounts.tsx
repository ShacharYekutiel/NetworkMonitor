// [dash-D1] Block `status_counts`: big counters in status colours divided by hairlines
// (prototype .counts). Moved unchanged from pages/Dashboard.tsx (architecture § IT.2.5).
import { useTranslation } from 'react-i18next';
import type { Status, StatusCounts as Counts } from '../../../api/types';
import { STATUS_TEXT, statusClass } from '../../../lib/status';
import { cx } from '../../ui';
import { useHomeDashboard } from './shared';

const COUNTERS: Status[] = ['down', 'warning', 'unreachable', 'up'];

/** The counters of `counts` (also used by scoped blocks with their own counts). */
export function Counters({ counts }: { counts: Counts }) {
  const { t } = useTranslation();
  const extra = (['paused', 'unknown'] as Status[]).filter((s) => counts[s] > 0);
  return (
    <ul
      aria-label={t('home.counters')}
      className="mx-auto mb-2 mt-11 flex w-full max-w-[860px] list-none justify-center p-0 [&>li+li]:border-s [&>li+li]:border-line"
    >
      {[...COUNTERS, ...extra].map((s) => (
        <li key={s} className="grid flex-1 justify-items-center gap-0.5 px-2 py-1">
          <b
            className={cx(
              'num text-[clamp(30px,3.4vw,42px)] font-medium leading-[1.05] tracking-[-0.03em]',
              s !== 'up' && counts[s] > 0 ? statusClass(s, STATUS_TEXT) : 'text-ink',
            )}
          >
            {counts[s]}
          </b>
          <span className="whitespace-nowrap text-sm text-ink-muted">{t(`status.${s}`)}</span>
        </li>
      ))}
    </ul>
  );
}

export function StatusCounts() {
  const { data } = useHomeDashboard();
  if (!data) return null;
  return <Counters counts={data.sensor_counts} />;
}
