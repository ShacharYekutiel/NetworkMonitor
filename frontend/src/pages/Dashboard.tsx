import { useEffect } from 'react';
import { ErrorBox, Loading } from '../components/ui';
import { HomeBlocksLayout } from '../components/home/HomeBlocksLayout';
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
 * dashboard (architecture § IT.2.5); `HomeBlocksLayout` arranges them, exactly as before the split, and
 * also renders the unmodified built-in Overview (D1-F4b).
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

  return <HomeBlocksLayout />;
}
