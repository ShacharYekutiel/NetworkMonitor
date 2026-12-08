// [dash-D1] Block `recent_events`: the recent events table. Moved unchanged from
// pages/Dashboard.tsx (architecture § IT.2.5).
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { EventsTable } from '../../EventList';
import { Card } from '../../ui';
import { useHomeDashboard } from './shared';

export function RecentEvents() {
  const { t } = useTranslation();
  const { data } = useHomeDashboard();
  if (!data) return null;
  return (
    <Card
      title={t('dashboard.recentEvents')}
      bodyClassName="p-0"
      actions={
        <Link to="/events" className="text-sm text-ink-muted no-underline hover:text-ink">
          {t('dashboard.allEvents')}
        </Link>
      }
    >
      <EventsTable events={data.recent_events} showKind={false} />
    </Card>
  );
}
