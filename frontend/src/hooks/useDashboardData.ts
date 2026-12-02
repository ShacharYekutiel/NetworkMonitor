// [dash-D1] The batch data of one dashboard view (api.md § [dash-D1] Batch data; architecture
// § IT.2.2): one POST /api/dashboards/{id}/data, then the `pending` widgets again after
// `retry_after_ms` (merged into the same cache entry), single-widget refetches (a table page),
// and a refetch of the definition when the server says it changed.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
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

export function useDashboardData(
  id: number | null,
  revision: number | null,
  variablesIn: Record<string, number>,
) {
  const qc = useQueryClient();
  // a stable identity per content (callers may build the object on every render)
  const varsJson = JSON.stringify(variablesIn);
  const variables = useMemo(() => JSON.parse(varsJson) as Record<string, number>, [varsJson]);
  const key = useMemo(() => qkDash.data(id ?? 0, revision, variables), [id, revision, variables]);
  // table pages / sorts per widget: sent with every call, changed one widget at a time
  const [pages, setPages] = useState<Record<string, TablePageRequest>>({});
  const pagesRef = useRef(pages);

  const req = useCallback(
    (extra: Partial<DashboardDataRequest> = {}) => {
      const p = pagesRef.current;
      return dashApi.data(id as number, {
        revision: revision ?? undefined,
        variables,
        ...(Object.keys(p).length ? { pages: p } : {}),
        ...extra,
      });
    },
    [id, revision, variables],
  );
  const q = useQuery({
    queryKey: key,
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
        .then((part) => qc.setQueryData<DashboardData>(key, (prev) => mergeData(prev, part)))
        .catch(() => undefined);
    }, retryMs);
    return () => window.clearTimeout(timer);
  }, [pendingKey, retryMs, req, qc, key]);

  // the definition changed under the view: refetch it (the data follows its new revision)
  const changed = !!q.data?.definition_changed;
  useEffect(() => {
    if (changed && id !== null) void qc.invalidateQueries({ queryKey: qkDash.one(id) });
  }, [changed, id, qc]);

  /** Refetches some widgets (a config change, a retry) into the same entry. */
  const refetchWidgets = useCallback(
    async (ids: string[]) => {
      if (!ids.length) return;
      const part = await req({ widgets: ids });
      qc.setQueryData<DashboardData>(key, (prev) => mergeData(prev, part));
    },
    [req, qc, key],
  );

  /** Another page / sort / filter of one table widget: only that widget is fetched again. */
  const setPage = useCallback(
    (wid: string, page: TablePageRequest) => {
      pagesRef.current = { ...pagesRef.current, [wid]: page };
      setPages(pagesRef.current);
      void refetchWidgets([wid]).catch(() => undefined);
    },
    [refetchWidgets],
  );

  return { query: q, data: q.data, refetchWidgets, setPage, pages, queryKey: key };
}
