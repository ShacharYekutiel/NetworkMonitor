// [dash-D1] Block `maintenance_banner`: the active maintenance banner (nothing when none is active).
// Moved unchanged from pages/Dashboard.tsx (architecture § IT.2.5).
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { WrenchIcon } from '../../icons';
import { useHomeDashboard } from './shared';

export function MaintenanceBanner() {
  const { t } = useTranslation();
  const { data } = useHomeDashboard();
  if (!data?.maintenance || data.maintenance.active_window_ids.length === 0) return null;
  return (
    <Link
      to="/maintenance"
      className="mx-auto mt-6 flex flex-wrap items-center gap-3 rounded-full bg-accent-soft px-5 py-2.5 text-sm text-ink no-underline hover:underline"
    >
      <WrenchIcon size={16} />
      <span>
        {t('dashboard.maintenanceActive', { count: data.maintenance.active_window_ids.length })}
        {' · '}
        {t('dashboard.maintenanceDevices', { count: data.maintenance.device_count })}
      </span>
    </Link>
  );
}
