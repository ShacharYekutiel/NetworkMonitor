// [infra-F0] IT-X21: choose a binding of one template across every visible device, from
// `GET /api/bindings` (IT-X20): one entry per instance, labelled as the server labels it, with
// search and paging. A binding whose template's feature is OFF is listed disabled with the
// feature's name. A server without the endpoint (404 / 405) → `useBindingList().older`, and the
// caller keeps today's device-then-bindings flow.
import { useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { infraApi, type BindingListItem, type BindingListPage } from '../../../api/infra';
import { useInfraT } from '../../../i18n/infra';
import { Button, ErrorBox, Input, Select } from '../../ui';

export const BINDING_PAGE = 50;

/** 404 / 405 from `GET /api/bindings`: a server before IT-X20. */
export function isOlderServer(e: unknown): boolean {
  return isApiError(e) && (e.status === 404 || e.status === 405);
}

/** The label of one option: the server's, marked when paused; feature OFF names the feature. */
export function optionLabel(
  b: BindingListItem,
  ti: (k: string, o?: Record<string, unknown>) => string,
  feature: string | null,
): string {
  if (!b.feature_on)
    return feature
      ? ti('dash.bpick.featureOff', { label: b.label, feature })
      : ti('dash.bpick.featureOffUnnamed', { label: b.label });
  return b.state === 'paused' ? ti('dash.bpick.paused', { label: b.label }) : b.label;
}

/** The feature a template needs, by name (only read when an item has its feature OFF). */
function useFeatureName(template: string, needed: boolean): string | null {
  const ti = useInfraT();
  const q = useQuery({
    queryKey: ['infra', 'template', template],
    queryFn: () => infraApi.template(template),
    enabled: needed && !!template,
    staleTime: 5 * 60_000,
    retry: false,
  });
  const f = q.data?.requires?.feature;
  return f ? ti(`features.name.${f}`, { defaultValue: f }) : null;
}

/** The label of a held id (a variable's value, a mapping) when it is not on the current page. */
export function useBindingLabel(id: number | null, enabled: boolean) {
  return useQuery({
    queryKey: ['infra', 'bindingList', 'ids', id],
    queryFn: () => infraApi.bindingList({ ids: [id!] }),
    enabled: enabled && id !== null,
    retry: false,
    select: (p: BindingListPage) => p.items[0] ?? null,
  });
}

export function useBindingList(opts: { template: string; groupId?: number | null }) {
  const [q, setQ] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const cursor = cursors[cursors.length - 1];
  const params = {
    template: opts.template || undefined,
    group_id: typeof opts.groupId === 'number' ? opts.groupId : undefined,
    q: q.trim() || undefined,
    cursor,
    limit: BINDING_PAGE,
  };
  const page = useQuery({
    queryKey: ['infra', 'bindingList', params],
    queryFn: () => infraApi.bindingList(params),
    placeholderData: keepPreviousData,
    retry: false,
  });
  return {
    page,
    older: isOlderServer(page.error),
    q,
    setQ: (v: string) => {
      setQ(v);
      setCursors([null]);
    },
    hasPrev: cursors.length > 1,
    prev: () => setCursors((c) => (c.length > 1 ? c.slice(0, -1) : c)),
    next: () => {
      const n = page.data?.next_cursor;
      if (n) setCursors((c) => [...c, n]);
    },
  };
}

/**
 * The select (plus search and paging once there is more than one page). `value` stays listed even
 * when it is on another page: its label is read with `ids=`.
 */
export function BindingListPicker({
  list,
  template,
  value,
  onChange,
  testId,
  label,
  emptyOption,
}: {
  list: ReturnType<typeof useBindingList>;
  template: string;
  value: number | null;
  onChange: (id: number | null) => void;
  testId: string;
  /** the accessible name of the select (the visible label is the caller's Field) */
  label?: string;
  /** the first, empty option's text */
  emptyOption: string;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { page } = list;
  const items = page.data?.items ?? [];
  const onPage = value !== null && items.some((b) => b.id === value);
  const held = useBindingLabel(value, !!page.data && !onPage);
  const feature = useFeatureName(
    template,
    items.some((b) => !b.feature_on) || held.data?.feature_on === false,
  );
  const searchable = (page.data?.total ?? 0) > BINDING_PAGE || !!list.q || list.hasPrev;
  if (page.error && !list.older) return <ErrorBox error={page.error} />;
  return (
    <div className="grid gap-1.5" data-testid={`${testId}-list`}>
      {searchable && (
        <Input
          type="search"
          aria-label={ti('dash.bpick.search')}
          placeholder={ti('dash.bpick.search')}
          value={list.q}
          onChange={(e) => list.setQ(e.target.value)}
          data-testid={`${testId}-search`}
        />
      )}
      <Select
        data-testid={testId}
        aria-label={label}
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}
        aria-busy={page.isFetching || undefined}
      >
        <option value="">{emptyOption}</option>
        {value !== null && !onPage && (
          <option value={value} disabled={held.data?.feature_on === false}>
            {held.data ? optionLabel(held.data, ti, feature) : `#${value}`}
          </option>
        )}
        {items.map((b) => (
          <option key={b.id} value={b.id} disabled={!b.feature_on}>
            {optionLabel(b, ti, feature)}
          </option>
        ))}
      </Select>
      {page.data && !page.data.total && !list.q && (
        <span className="text-xs text-status-warning" data-testid={`${testId}-none`}>
          {ti('dash.bpick.none')}
        </span>
      )}
      {page.data && (searchable || page.data.next_cursor) && (
        <span className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
          <span>
            {ti('dash.bpick.count', {
              count: page.data.total,
              formatted: new Intl.NumberFormat(i18n.language).format(page.data.total),
            })}
          </span>
          {(list.hasPrev || page.data.next_cursor) && (
            <>
              <Button size="sm" disabled={!list.hasPrev} onClick={list.prev}>
                {ti('f0.views.prev')}
              </Button>
              <Button size="sm" disabled={!page.data.next_cursor} onClick={list.next}>
                {ti('f0.views.next')}
              </Button>
            </>
          )}
        </span>
      )}
    </div>
  );
}
