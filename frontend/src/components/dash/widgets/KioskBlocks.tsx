// [dash-D1] D1-F11: home blocks on the NOC wall screen. A kiosk has no session, so every block
// renders its batch payload (api.md § Built-in block payloads) without controls and without any
// session request: the headline without the site picker, the map read-only, lists without
// acknowledge / explain buttons; quick actions, the screens list and AI incidents render nothing.
// RC §11 D1: the maintenance note and the recent events are the wall's own too (the app's banner
// and events table carry links, the entity menu, column resizers and the AI explain column).
import { useTranslation } from 'react-i18next';
import type { BuiltinBlock } from '../../../api/dashboards';
import type { OverviewMap } from '../../../api/premium';
import type { Dashboard } from '../../../api/types';
import { useLocalizeMessage } from '../../../hooks/localize';
import { HomeMap } from '../../home/HomeMap';
import { Counters } from '../../home/blocks/StatusCounts';
import { useNow } from '../../home/blocks/shared';
import { StatusTransition, useEventMessage } from '../../EventList';
import { WrenchIcon } from '../../icons';
import { GroupList, GroupTitle } from '../../ui';
import { Since, StatusDot } from './common';
import { scopedDashboard } from './Builtin';

function Headline({ d }: { d: Dashboard }) {
  const { t } = useTranslation();
  const n = d.problem_count ?? d.problem_sensors.length; // [1.8.1] not capped at 20
  return (
    <div className="grid justify-items-center gap-1.5 text-center" data-testid="kiosk-headline">
      <h2 className="m-0 text-[clamp(36px,4vw,60px)] font-semibold leading-none tracking-[-0.03em]">
        {n > 0 ? (
          <>
            <span className="num text-status-down">{n}</span>{' '}
            {t('home.needAttention', { count: n })}
          </>
        ) : (
          t('home.allGood')
        )}
      </h2>
      <p className="m-0 text-[17px] text-ink-muted">
        {t('home.subline', {
          sensors: t('dashboard.sensorCount', { count: d.sensor_counts.total }),
          devices: t('dashboard.deviceCount', { count: d.device_counts.total }),
        })}
      </p>
    </div>
  );
}

function SensorRows({ d, kind }: { d: Dashboard; kind: 'problems' | 'acknowledged' }) {
  const { t } = useTranslation();
  const localize = useLocalizeMessage();
  const now = useNow(1000);
  const rows = kind === 'problems' ? d.problem_sensors : d.acknowledged_sensors;
  return (
    <section>
      <GroupTitle>
        {kind === 'problems' ? t('dashboard.problems') : t('dashboard.acknowledged')}
      </GroupTitle>
      <GroupList>
        {rows.length === 0 && kind === 'problems' && (
          <li className="px-5 py-3.5 text-[15px]">{t('home.allGood')}</li>
        )}
        {rows.map((s) => (
          <li key={s.id} className="flex items-center gap-3.5 px-5 py-3.5" data-testid="kiosk-row">
            <StatusDot status={s.status} />
            <span className="grid min-w-0 flex-1">
              <span className="truncate text-[15.5px]">
                <bdi>{s.device_name}</bdi> · <bdi>{s.name}</bdi>
              </span>
              <span dir="auto" className="truncate text-[13.5px] text-ink-muted">
                {localize(s.status_message, null, s.status_message_code) || t(`status.${s.status}`)}
              </span>
            </span>
            <Since iso={s.last_status_change_at} now={now} />
          </li>
        ))}
      </GroupList>
    </section>
  );
}

function UnreachableRows({ d }: { d: Dashboard }) {
  const { t } = useTranslation();
  if (!d.unreachable_devices.length) return null;
  return (
    <section>
      <GroupTitle>{t('dashboard.unreachableDevices')}</GroupTitle>
      <GroupList>
        {d.unreachable_devices.map((x) => (
          <li
            key={x.id}
            className="flex flex-wrap items-center gap-x-3.5 px-5 py-3.5 text-[15px]"
            data-testid="kiosk-row"
          >
            <StatusDot status="unreachable" />
            <bdi className="font-medium">{x.name}</bdi>
            {/* null unless the screen shows addresses */}
            {x.host && (
              <bdi dir="ltr" className="num text-[13px] text-ink-muted">
                {x.host}
              </bdi>
            )}
          </li>
        ))}
      </GroupList>
    </section>
  );
}

function MaintenanceNote({ d }: { d: Dashboard }) {
  const { t } = useTranslation();
  const m = d.maintenance;
  if (!m || m.active_window_ids.length === 0) return null;
  return (
    <p
      className="mx-auto mt-6 flex w-fit flex-wrap items-center gap-3 rounded-full bg-accent-soft px-5 py-2.5 text-sm text-ink"
      data-testid="kiosk-maintenance"
    >
      <WrenchIcon size={16} />
      <span>
        {t('dashboard.maintenanceActive', { count: m.active_window_ids.length })}
        {' · '}
        {t('dashboard.maintenanceDevices', { count: m.device_count })}
      </span>
    </p>
  );
}

function EventRows({ d }: { d: Dashboard }) {
  const { t } = useTranslation();
  const message = useEventMessage();
  const now = useNow(1000);
  return (
    <section>
      <GroupTitle>{t('dashboard.recentEvents')}</GroupTitle>
      <GroupList>
        {d.recent_events.length === 0 && (
          <li className="px-5 py-3.5 text-[15px] text-ink-muted">{t('events.none')}</li>
        )}
        {d.recent_events.map((ev) => (
          <li
            key={ev.id}
            className="flex items-center gap-3.5 px-5 py-3.5"
            data-testid="kiosk-event"
          >
            <StatusTransition ev={ev} />
            <span className="grid min-w-0 flex-1">
              <span className="truncate text-[15.5px]">
                {ev.device_name || ev.sensor_name ? (
                  <>
                    {ev.device_name && <bdi>{ev.device_name}</bdi>}
                    {ev.device_name && ev.sensor_name && ' · '}
                    {ev.sensor_name && <bdi>{ev.sensor_name}</bdi>}
                  </>
                ) : (
                  t('events.system')
                )}
              </span>
              <span dir="auto" className="truncate text-[13.5px] text-ink-muted">
                {message(ev)}
              </span>
            </span>
            <Since iso={ev.time} now={now} />
          </li>
        ))}
      </GroupList>
    </section>
  );
}

/** One block on the wall screen (null = renders nothing). */
export function KioskBlock({
  block,
  payload,
}: {
  block: BuiltinBlock;
  payload: Record<string, unknown> | null;
}) {
  if (!payload) return null;
  const d = scopedDashboard(payload);
  switch (block) {
    case 'home_header':
      return <Headline d={d} />;
    case 'home_map': {
      const map = payload.overview_map as OverviewMap | null | undefined;
      return map && map.nodes.length ? <HomeMap map={map} readOnly /> : null;
    }
    case 'status_counts':
      return <Counters counts={d.sensor_counts} />;
    case 'maintenance_banner':
      return <MaintenanceNote d={d} />;
    case 'recent_events':
      return <EventRows d={d} />;
    case 'problems':
      return <SensorRows d={d} kind="problems" />;
    case 'acknowledged':
      return d.acknowledged_sensors.length ? <SensorRows d={d} kind="acknowledged" /> : null;
    case 'unreachable':
      return <UnreachableRows d={d} />;
    default:
      // quick_actions, screens_nav, ai_incidents: nothing on a wall screen; group_tiles /
      // topology_map are rendered by the builtin widget itself
      return null;
  }
}
