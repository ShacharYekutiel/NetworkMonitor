// [dash-D1] The batch data of one dashboard view (api.md § [dash-D1] Batch data; architecture
// § IT.2.2): one POST /api/dashboards/{id}/data, then the `pending` widgets again after
// `retry_after_ms` (merged into the same cache entry), single-widget refetches, and a refetch of
// the definition when the server says it changed.
import { useCallback, useEffect, useMemo } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  dashApi,
  qkDash,
  type DashboardData,
  type DashboardDataRequest,
  type TablePageRequest,
} from '../api/dashboards';

/** Merges a partial answer (some widgets) into the full one. */
export function mergeData(prev: DashboardData | undefined, next: DashboardData): DashboardData {
  if (!prev) return next;
  const widgets = { ...prev.widgets, ...next.widgets };
  const union = (a: number[], b: number[]) => [...new Set([...a, ...b])];
  return {
    ...next,
    widgets,
    subscribe: {
      sensor_ids: union(prev.subscribe.sensor_ids, next.subscribe.sensor_ids),
      device_ids: union(prev.subscribe.device_ids, next.subscribe.device_ids),
      binding_ids: union(prev.subscribe.binding_ids, next.subscribe.binding_ids),
    },
    variables: { ...prev.variables, ...next.variables },
  };
}

const NO_PAGES: Record<string, TablePageRequest> = {};

export function useDashboardData(
  id: number | null,
  revision: number | null,
  variablesIn: Record<string, number>,
  pagesIn: Record<string, TablePageRequest> = NO_PAGES,
) {
  const qc = useQueryClient();
  // a stable identity per content (callers may build these objects on every render)
  const varsJson = JSON.stringify(variablesIn);
  const pagesJson = JSON.stringify(pagesIn);
  const variables = useMemo(() => JSON.parse(varsJson) as Record<string, number>, [varsJson]);
  const pages = useMemo(
    () => JSON.parse(pagesJson) as Record<string, TablePageRequest>,
    [pagesJson],
  );
  const key = qkDash.data(id ?? 0, revision, variables);
  const fullKey = [...key, pages] as const;
  const req = useCallback(
    (extra: Partial<DashboardDataRequest> = {}) =>
      dashApi.data(id as number, {
        revision: revision ?? undefined,
        variables,
        ...(Object.keys(pages).length ? { pages } : {}),
        ...extra,
      }),
    [id, revision, variables, pages],
  );
  const q = useQuery({
    queryKey: fullKey,
    queryFn: () => req(),
    enabled: id !== null && revision !== null,
  });

  // pending widgets: ask again for those only, after the server's delay
  const pending = q.data?.pending ?? [];
  const retryMs = q.data?.retry_after_ms ?? 500;
  const pendingKey = pending.join(',');
  useEffect(() => {
    if (!pendingKey) return;
    const timer = window.setTimeout(() => {
      req({ widgets: pendingKey.split(',') })
        .then((part) => qc.setQueryData<DashboardData>(fullKey, (prev) => mergeData(prev, part)))
        .catch(() => undefined);
    }, retryMs);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fullKey is derived from req's inputs
  }, [pendingKey, retryMs, req, qc]);

  // the definition changed under the view: refetch it (the data follows its new revision)
  const changed = !!q.data?.definition_changed;
  useEffect(() => {
    if (changed && id !== null) void qc.invalidateQueries({ queryKey: qkDash.one(id) });
  }, [changed, id, qc]);

  /** Refetches some widgets (a table page, a config change) into the same entry. */
  const refetchWidgets = useCallback(
    async (ids: string[]) => {
      if (!ids.length) return;
      const part = await req({ widgets: ids });
      qc.setQueryData<DashboardData>(fullKey, (prev) => mergeData(prev, part));
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fullKey is derived from req's inputs
    [req, qc],
  );

  return { query: q, data: q.data, refetchWidgets, queryKey: fullKey };
}
