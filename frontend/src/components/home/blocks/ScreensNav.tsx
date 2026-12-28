// [dash-D1] Block `screens_nav`: the "network" screen list. Moved unchanged from
// pages/Dashboard.tsx (architecture § IT.2.5).
import { useTranslation } from 'react-i18next';
import {
  BackupIcon,
  ClockIcon,
  FlowIcon,
  LayersIcon,
  LogsIcon,
  MapIcon,
  NewDeviceIcon,
  ReportIcon,
  WrenchIcon,
} from '../../icons';
import { useShell } from '../../shell/shellContext';
import { GroupList, GroupTitle, ListRow } from '../../ui';
import { useFeatures } from '../../../hooks/features';
import { flowsPageOn, ingestOn } from '../../../lib/features';
import { Section } from './Section';
import type { IconC } from './shared';

export function ScreensNav() {
  const { t } = useTranslation();
  const { features } = useFeatures();
  const shell = useShell();
  const nav: { key: string; to: string; icon: IconC; on: boolean }[] = [
    { key: 'map', to: '/topology', icon: MapIcon, on: true },
    { key: 'events', to: '/events', icon: ClockIcon, on: true },
    { key: 'logs', to: '/logs', icon: LogsIcon, on: ingestOn(features) },
    { key: 'flows', to: '/flows', icon: FlowIcon, on: flowsPageOn(features) },
    {
      key: 'newDevices',
      to: '/new-devices',
      icon: NewDeviceIcon,
      on: !!features.new_device_alerts,
    },
    { key: 'backups', to: '/config-backups', icon: BackupIcon, on: !!features.config_backup },
    { key: 'maintenance', to: '/maintenance', icon: WrenchIcon, on: true },
    { key: 'reports', to: '/reports', icon: ReportIcon, on: !!features.reports },
    { key: 'templates', to: '/templates', icon: LayersIcon, on: true },
  ];
  return (
    <Section>
      <GroupTitle>{t('home.network')}</GroupTitle>
      <GroupList>
        {nav
          .filter((x) => x.on)
          .map((x) => (
            <ListRow
              key={x.key}
              icon={<x.icon size={18} strokeWidth={1.7} />}
              title={t(`nav.${x.key}`)}
              subtitle={t(`home.sub.${x.key}`)}
              to={x.to}
            />
          ))}
        <ListRow
          icon={<LayersIcon size={18} strokeWidth={1.7} />}
          title={t('nav.allScreens')}
          subtitle={t('home.sub.all')}
          onClick={() => shell.openMenu('screens')}
        />
      </GroupList>
    </Section>
  );
}
