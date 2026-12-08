// [dash-D1] What the home blocks share: today's queries (the same keys, so the blocks of one page
// read one cache entry) and the URL state of the home (`?site=`, `?severity=`, `?rule=`).
// Moved unchanged from pages/Dashboard.tsx (architecture § IT.2.5).
import { createContext, useContext, useEffect, useState, type ComponentType } from 'react';
import { useSearchParams } from 'react-router';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { endpoints, qk } from '../../../api/endpoints';
import { premium, qkPremium } from '../../../api/premium';
import type { Dashboard } from '../../../api/types';
import type { Severity } from '../../../api/severity';
import { useFeatures } from '../../../hooks/features';
import { parseSeverities, severityCsv } from '../../../lib/severity';

export type IconC = ComponentType<{ size?: number; strokeWidth?: number; className?: string }>;

/** A ticking clock for the "time in state" column. */
export function useNow(ms = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(id);
  }, [ms]);
  return now;
}

/**
 * [dash-D1] A block with a `group_id` scope on a dashboard reads its data from the batch data
 * endpoint: the dashboard view provides that payload here and the block renders it instead of
 * GET /api/dashboard. Absent (today's page, unscoped blocks): today's query.
 */
export const HomeDataOverride = createContext<Dashboard | null>(null);

/** GET /api/dashboard (today's home data), or the scoped payload of HomeDataOverride. */
export function useHomeDashboard(): {
  data: Dashboard | undefined;
  isLoading: boolean;
  error: unknown;
} {
  const override = useContext(HomeDataOverride);
  const q = useQuery({
    queryKey: qk.dashboard,
    queryFn: endpoints.dashboard,
    enabled: override === null,
  });
  if (override) return { data: override, isLoading: false, error: null };
  return { data: q.data, isLoading: q.isLoading, error: q.error };
}

/** The scope group of the home (site picker chip; `?site=<group id>`). */
export function useHomeSite(): [number | null, (id: number | null) => void] {
  const [params, setParams] = useSearchParams();
  const site =
    params.get('site') && /^\d+$/.test(params.get('site')!) ? Number(params.get('site')) : null;
  return [site, (id) => setParams(id === null ? {} : { site: String(id) }, { replace: true })];
}

/** The overview map of the site (null from servers without the map). */
export function useHomeMap(site: number | null) {
  return useQuery({
    queryKey: qkPremium.overviewMap(site),
    queryFn: () => premium.overviewMap(site),
    retry: false,
  });
}

/** The map hero is shown only when the server has the map (older servers: counters + lists). */
export function useShowMap(): boolean {
  const [site] = useHomeSite();
  const map = useHomeMap(site);
  return !!map.data && map.data.nodes.length > 0;
}

/** [severity] counts per level above the Alerts list (null while the feature is OFF). */
export function useSeverityCounts(data: Dashboard | undefined) {
  const { features } = useFeatures();
  return features.alert_severity ? data?.severity_counts_unacknowledged : null;
}

/**
 * The problems list's filters: `?severity=` (a chip filters the list) and `?rule=ID` (the link of
 * an "already in a problem" summary: the problems that rule covers now), with their queries.
 */
export function useProblemFilters(data: Dashboard | undefined) {
  const [params, setParams] = useSearchParams();
  const sevCounts = useSeverityCounts(data);
  const sevFilter = sevCounts ? parseSeverities(params.get('severity')) : [];
  const setSevFilter = (list: Severity[]) => {
    const next = new URLSearchParams(params);
    if (list.length) next.set('severity', severityCsv(list));
    else next.delete('severity');
    setParams(next, { replace: true });
  };
  const filtered = useQuery({
    queryKey: qk.sensors({ problems: true, severity: severityCsv(sevFilter) }),
    queryFn: () =>
      endpoints.sensors({
        status: 'down,warning',
        acknowledged: false,
        severity: severityCsv(sevFilter),
        sort: 'severity',
      }),
    enabled: sevFilter.length > 0,
    placeholderData: keepPreviousData,
  });
  const ruleFilter = /^\d+$/.test(params.get('rule') ?? '') ? Number(params.get('rule')) : null;
  const ruleProblems = useQuery({
    queryKey: qk.sensors({ problems: true, alert_rule_id: ruleFilter }),
    queryFn: () =>
      endpoints.sensors({ alert_rule_id: ruleFilter as number, status: 'down,warning' }),
    enabled: ruleFilter !== null,
  });
  const clearRule = () => {
    const next = new URLSearchParams(params);
    next.delete('rule');
    setParams(next, { replace: true });
  };
  return { sevCounts, sevFilter, setSevFilter, filtered, ruleFilter, ruleProblems, clearRule };
}

export function scrollToProblems(): void {
  document.getElementById('nm-problems')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
