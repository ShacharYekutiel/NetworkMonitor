// [dash-D1] The built-in blocks of the home page (data-model § [dash-D1] Built-in blocks): today's
// page (`DashboardPage`) and the Overview's `builtin` widgets render the same components.
import type { ComponentType } from 'react';
import type { BuiltinBlock } from '../../../api/dashboards';
import { Acknowledged } from './Acknowledged';
import { AiIncidents } from './AiIncidents';
import { HomeHeader } from './HomeHeader';
import { HomeMapBlock } from './HomeMapBlock';
import { MaintenanceBanner } from './MaintenanceBanner';
import { Problems } from './Problems';
import { QuickActions } from './QuickActions';
import { RecentEvents } from './RecentEvents';
import { ScreensNav } from './ScreensNav';
import { StatusCounts } from './StatusCounts';
import { Unreachable } from './Unreachable';

export {
  Acknowledged,
  AiIncidents,
  HomeHeader,
  HomeMapBlock,
  MaintenanceBanner,
  Problems,
  QuickActions,
  RecentEvents,
  ScreensNav,
  StatusCounts,
  Unreachable,
};

/**
 * Blocks rendered from today's queries in a session (`client_source: "dashboard"`). The kiosk
 * widgets `group_tiles` and `topology_map` are not on today's page (they come with D1-F4 / F11).
 */
export const HOME_BLOCKS: Partial<Record<BuiltinBlock, ComponentType>> = {
  home_header: HomeHeader,
  home_map: HomeMapBlock,
  quick_actions: QuickActions,
  status_counts: StatusCounts,
  maintenance_banner: MaintenanceBanner,
  ai_incidents: AiIncidents,
  problems: Problems,
  acknowledged: Acknowledged,
  unreachable: Unreachable,
  screens_nav: ScreensNav,
  recent_events: RecentEvents,
};
