// [dash-D1] D1-F4b: today's home page composition (the body of `DashboardPage`): the blocks of
// components/home/blocks arranged exactly as before the split — two columns from 1024 px, today's
// gaps and margins. Today's page and the unmodified built-in Overview render it, so turning
// `dashboards` on does not move a pixel (data-model § [dash-D1] "How the Overview renders").
// Callers gate on GET /api/dashboard having loaded (as `DashboardPage` does).
import {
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
} from './blocks';

export function HomeBlocksLayout() {
  return (
    <div className="grid grid-cols-1">
      <HomeHeader />

      {/* The map hero: only when the server has the map (older servers: counters + lists). */}
      <HomeMapBlock />

      <QuickActions />

      <StatusCounts />

      <MaintenanceBanner />

      {/* [3b] open incidents (feature ai_correlation) */}
      <div className="mt-6 empty:hidden">
        <AiIncidents />
      </div>

      <div className="mt-[30px] grid grid-cols-1 items-start gap-7 lg:grid-cols-2">
        <div className="grid min-w-0 gap-0">
          <Problems scrollToRule={false} />
          <Acknowledged />
          <Unreachable />
        </div>
        <ScreensNav />
      </div>

      <div className="mt-[30px]">
        <RecentEvents />
      </div>
    </div>
  );
}
