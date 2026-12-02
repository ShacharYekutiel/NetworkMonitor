import { useEffect } from 'react';
import { ErrorBox, Loading } from '../components/ui';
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
} from '../components/home/blocks';
import {
  useHomeDashboard,
  useHomeMap,
  useHomeSite,
  useProblemFilters,
} from '../components/home/blocks/shared';

/**
 * Home (docs/design-system/premium/BUILD.md § 4): site chip and the headline, the network map hero,
 * quick actions, counters, then "needs attention" and "network" side by side, recent events last.
 *
 * [dash-D1] Each part is a block of components/home/blocks, shared with the built-in Overview
 * dashboard (architecture § IT.2.5); this page only arranges them, exactly as before the split.
 */
export function DashboardPage() {
  const { data, isLoading, error } = useHomeDashboard();
  // started here, together with GET /api/dashboard, as before the split (the blocks read the cache)
  const [site] = useHomeSite();
  useHomeMap(site);
  const { ruleFilter, ruleProblems } = useProblemFilters(data);
  useEffect(() => {
    if (ruleFilter !== null && ruleProblems.data)
      document.getElementById('nm-problems')?.scrollIntoView({ block: 'start' });
  }, [ruleFilter, ruleProblems.data]);
  if (isLoading) return <Loading />;
  if (error || !data) return <ErrorBox error={error} />;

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
