// [dash-D1] The batch data of one dashboard view (api.md § [dash-D1] Batch data; architecture
// § IT.2.2): one POST /api/dashboards/{id}/data, then the `pending` widgets again after
// `retry_after_ms` (merged into the same cache entry), single-widget refetches (a table page),
// and a refetch of the definition when the server says it changed.
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  dashApi,
  qkDash,
  type DashboardData,
  type DashboardDataRequest,
  type DashboardDefinition,
  type TablePageRequest,
} from '../api/dashboards';
import type { WsMessage } from '../api/types';
import { applyFrame, INFRA_INSTANCES, needsAllValues, type LiveFrame } from '../lib/dashLive';
import { LiveSocketContext, useLiveMessages, useLiveState } from './live';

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

const LIVE_TYPES: WsMessage['type'][] = [
  'sensor.ack', // [infra-F0] IT-X5: acknowledgement state, never filtered
  INFRA_INSTANCES as WsMessage['type'], // [infra-F0] on `bindings:<id>` only
  'sensor.update',
  'device.status',
  'group.status',
  'config.changed',
];
/** A selector widget whose items changed status is fetched again after this (api.md). */
export const STATUS_REFETCH_MS = 5000;
/** Without the socket the view polls (the kiosk's pattern). */
export const POLL_MS = 60_000;

/** [dash-D1] An "all values" claim on the shared socket while mounted (`active`). */
export function useAllValuesClaim(active = true): void {
  const socket = useContext(LiveSocketContext);
  useEffect(() => {
    if (!socket || !active) return;
    return socket.claimAllValues();
  }, [socket, active]);
}

/**
 * [dash-D1] Live updates of a dashboard view (architecture § IT.2.4): declares the view's
 * `subscribe` ids on the shared socket (or claims all values when unscoped home blocks are on
 * it), patches frames into the data, refetches widgets on config changes and status changes,
 * refetches everything after a reconnect, and polls while the socket is down.
 */
export function useDashboardLive({
  id,
  definition,
  queryKey,
  data,
  refetchWidgets,
}: {
  id: number;
  definition: DashboardDefinition;
  queryKey: readonly unknown[];
  data: DashboardData | undefined;
  refetchWidgets: (ids: string[]) => Promise<void>;
}): { stale: boolean; updatedAt: string | null } {
  const qc = useQueryClient();
  const socket = useContext(LiveSocketContext);
  const wsState = useLiveState();
  const needAll = needsAllValues(data);
  const sensors = data?.subscribe.sensor_ids ?? [];
  const devices = data?.subscribe.device_ids ?? [];
  const interestKey = `${sensors.join(',')}|${devices.join(',')}`;
  // [infra-F0] `infra.instances` frames reach only sockets subscribed to `bindings:<id>`
  const bindingsKey = (data?.subscribe.binding_ids ?? []).join(',');
  useEffect(() => {
    if (!socket || !bindingsKey) return;
    return socket.subscribeTopic(`bindings:${bindingsKey}`);
  }, [socket, bindingsKey]);

  useEffect(() => {
    if (!socket || !data) return;
    if (needAll) return socket.claimAllValues();
    const [s, d] = interestKey.split('|');
    const ids = (x: string) => (x ? x.split(',').map(Number) : []);
    return socket.declareValues({ sensors: ids(s), devices: ids(d) });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `data` only gates the first declaration
  }, [socket, needAll, interestKey, !!data]);

  const defRef = useRef(definition);
  defRef.current = definition;
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  useEffect(() => {
    const t = timers.current;
    return () => t.forEach((x) => clearTimeout(x));
  }, []);

  useLiveMessages(LIVE_TYPES, (msg) => {
    const cur = qc.getQueryData<DashboardData>(queryKey);
    if (!cur) return;
    const r = applyFrame(cur, defRef.current, msg as LiveFrame, id);
    if (r.data !== cur) qc.setQueryData(queryKey, r.data);
    if (r.definition) void qc.invalidateQueries({ queryKey: qkDash.one(id) });
    if (r.refetch.length) void refetchWidgets(r.refetch).catch(() => undefined);
    for (const wid of r.refetchSoon) {
      if (timers.current.has(wid)) continue;
      timers.current.set(
        wid,
        setTimeout(() => {
          timers.current.delete(wid);
          void refetchWidgets([wid]).catch(() => undefined);
        }, STATUS_REFETCH_MS),
      );
    }
  });

  // reconnect → refetch everything (frames may have been missed)
  const wasOpen = useRef(wsState === 'open');
  const dropped = useRef(false);
  useEffect(() => {
    if (wsState === 'open') {
      if (dropped.current) void qc.invalidateQueries({ queryKey });
      dropped.current = false;
      wasOpen.current = true;
    } else if (wasOpen.current) dropped.current = true;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the key is stable per view
  }, [wsState, qc]);

  // socket down → poll
  const stale = !!socket && wsState !== 'open';
  useEffect(() => {
    if (!stale) return;
    const t = setInterval(() => void qc.invalidateQueries({ queryKey }), POLL_MS);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the key is stable per view
  }, [stale, qc]);

  return { stale, updatedAt: data?.generated_at ?? null };
}

/** Widgets whose data may differ from the saved dashboard's (content changed, or every widget
 * when the pickers changed); position changes alone do not count. */
export function changedWidgetIds(draft: DashboardDefinition, base: DashboardDefinition): string[] {
  const content = (w: DashboardDefinition['widgets'][number]) =>
    JSON.stringify({ type: w.type, bind: w.bind, options: w.options });
  const saved = new Map(base.widgets.map((w) => [w.id, content(w)]));
  const varsChanged = JSON.stringify(draft.variables) !== JSON.stringify(base.variables);
  return draft.widgets
    .filter((w) => varsChanged || saved.get(w.id) !== content(w))
    .map((w) => w.id);
}

export const PREVIEW_DEBOUNCE_MS = 500;

/**
 * [dash-D1] D1-F8: the data of unsaved widgets through POST /api/dashboards/data-preview (never
 * cached server-side), debounced; only the changed widgets are asked for.
 */
export function usePreviewData(
  draft: DashboardDefinition,
  base: DashboardDefinition,
  variables: Record<string, number>,
): Record<string, DashboardData['widgets'][string]> {
  const changed = changedWidgetIds(draft, base);
  const reqJson = JSON.stringify({ definition: draft, variables, widgets: changed });
  const [debounced, setDebounced] = useState(reqJson);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(reqJson), PREVIEW_DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [reqJson]);
  const body = useMemo(
    () =>
      JSON.parse(debounced) as {
        definition: DashboardDefinition;
        variables: Record<string, number>;
        widgets: string[];
      },
    [debounced],
  );
  const q = useQuery({
    queryKey: ['dashboards', 'preview', debounced],
    queryFn: () => dashApi.preview(body),
    enabled: body.widgets.length > 0,
    retry: false,
    staleTime: Infinity,
    placeholderData: (prev) => prev,
  });
  if (!changed.length || !q.data) return {};
  return Object.fromEntries(Object.entries(q.data.widgets).filter(([id]) => changed.includes(id)));
}
