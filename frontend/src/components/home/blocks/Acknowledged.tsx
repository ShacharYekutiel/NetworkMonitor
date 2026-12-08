// [dash-D1] Block `acknowledged`: the acknowledged list (nothing when none is acknowledged).
// Moved unchanged from pages/Dashboard.tsx (architecture § IT.2.5).
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { AckAction, AckDetails } from '../../Acknowledge';
import { SeverityTag } from '../../kit';
import { useEntityMenu } from '../../treemenu/TreeContextMenu';
import { cx, GroupList, GroupTitle } from '../../ui';
import { useAuth } from '../../../hooks/auth';
import { STATUS_DOT, statusClass } from '../../../lib/status';
import { Section } from './Section';
import { useHomeDashboard, useSeverityCounts } from './shared';

export function Acknowledged() {
  const { t } = useTranslation();
  const menu = useEntityMenu();
  const { isAdmin } = useAuth();
  const { data } = useHomeDashboard();
  const sevCounts = useSeverityCounts(data);
  if (!data || !((data.acknowledged_count ?? 0) > 0)) return null;
  return (
    <Section>
      <GroupTitle>
        {t('dashboard.acknowledged')}{' '}
        <span className="num ms-1 inline-flex h-[22px] min-w-[22px] items-center justify-center rounded-full bg-ack px-[7px] align-middle text-xs font-semibold text-on-status">
          {data.acknowledged_count}
        </span>
      </GroupTitle>
      <GroupList>
        {data.acknowledged_sensors.map((s) => (
          <li
            key={s.id}
            {...menu({ kind: 'sensor', id: s.id })}
            className="flex flex-wrap items-start gap-x-3.5 gap-y-1 px-5 py-3.5"
          >
            <span
              aria-label={t(`status.${s.status}`)}
              className={cx(
                'mt-2 h-2.5 w-2.5 shrink-0 rounded-full',
                statusClass(s.status, STATUS_DOT),
              )}
            />
            <div className="min-w-0 flex-1 text-[15px]">
              <div>
                <Link
                  {...menu({ kind: 'device', id: s.device_id })}
                  className="text-ink no-underline hover:underline"
                  to={`/devices/${s.device_id}`}
                >
                  {s.device_name}
                </Link>
                <span className="mx-1.5 text-ink-subtle">·</span>
                <Link
                  className="font-medium text-ink no-underline hover:underline"
                  to={`/sensors/${s.id}`}
                >
                  {s.name}
                </Link>
              </div>
              {s.acknowledgement && <AckDetails ack={s.acknowledgement} />}
            </div>
            {sevCounts && <SeverityTag severity={s.severity} className="mt-1" />}
            {isAdmin && <AckAction sensor={s} />}
          </li>
        ))}
      </GroupList>
      {data.acknowledged_count > data.acknowledged_sensors.length && (
        <p className="mx-1.5 mt-2 text-[13px] text-ink-muted">
          {t('dashboard.andMore', {
            count: data.acknowledged_count - data.acknowledged_sensors.length,
          })}
        </p>
      )}
    </Section>
  );
}
