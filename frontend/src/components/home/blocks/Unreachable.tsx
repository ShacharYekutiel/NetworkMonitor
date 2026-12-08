// [dash-D1] Block `unreachable`: unreachable devices (nothing when none is unreachable).
// Moved unchanged from pages/Dashboard.tsx (architecture § IT.2.5).
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { useEntityMenu } from '../../treemenu/TreeContextMenu';
import { GroupList, GroupTitle, Ltr } from '../../ui';
import { Section } from './Section';
import { useHomeDashboard } from './shared';

export function Unreachable() {
  const { t } = useTranslation();
  const menu = useEntityMenu();
  const { data } = useHomeDashboard();
  if (!data || !((data.unreachable_devices?.length ?? 0) > 0)) return null;
  return (
    <Section>
      <GroupTitle>{t('dashboard.unreachableDevices')}</GroupTitle>
      <GroupList>
        {data.unreachable_devices.map((d) => (
          <li
            key={d.id}
            {...menu({ kind: 'device', id: d.id })}
            className="flex flex-wrap items-center gap-x-3.5 gap-y-1 px-5 py-3.5 text-[15px]"
          >
            <span
              aria-label={t('status.unreachable')}
              className="h-2.5 w-2.5 shrink-0 rounded-full bg-status-unreachable"
            />
            <Link
              className="font-medium text-ink no-underline hover:underline"
              to={`/devices/${d.id}`}
            >
              {d.name}
            </Link>
            <Ltr className="num text-[13px] text-ink-muted">{d.host}</Ltr>
            {d.parent_device_id !== null && (
              <span className="ms-auto text-[13px] text-ink-muted">
                {t('dashboard.parent')}{' '}
                <Link
                  {...menu({ kind: 'device', id: d.parent_device_id })}
                  className="font-medium text-status-unreachable no-underline hover:underline"
                  to={`/devices/${d.parent_device_id}`}
                >
                  {d.parent_device_name}
                </Link>
              </span>
            )}
          </li>
        ))}
      </GroupList>
    </Section>
  );
}
