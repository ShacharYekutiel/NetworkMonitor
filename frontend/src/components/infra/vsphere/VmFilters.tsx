// [infra-S1] Filters of the VM list (design § 6.2: cluster / host / folder / tag / state, plus
// source, power, condition, status, promoted and "include removed"). Every filter is applied by the
// server (`GET /api/infra/objects`); the facet counts come from the same request.
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  OBJECT_STATUSES,
  VM_POWER,
  VSPHERE_CONDITIONS,
  qkVsphere,
  vsphereApi,
  type ObjectPage,
  type ObjectQuery,
  type VsphereSource,
} from '../../../api/infraVsphere';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { ToggleChip } from '../../kit';
import { SearchIcon } from '../../icons';
import { Input, Select, SegmentedControl, cx } from '../../ui';
import { conditionName } from './VmCells';
import { hasFilters, type IncludeRemoved, type VmFilters } from './vmView';

/** Host / cluster pickers list at most this many choices (the API's largest page). */
const PICKER_LIMIT = 500;

const LABEL = 'grid gap-1 text-xs font-medium text-ink-muted';

function count(n: number | undefined) {
  return n === undefined ? '' : ` (${formatNumber(n, 0)})`;
}

/** Host or cluster choices of the shown vCenter(s), loaded when "More filters" opens. */
function RefPicker({
  kind,
  source,
  multi,
  value,
  onChange,
  className,
}: {
  className: string;
  kind: 'host' | 'cluster';
  source: number | null;
  multi: boolean;
  value: string | null;
  onChange: (v: string | null) => void;
}) {
  const ti = useInfraT();
  const q: ObjectQuery = {
    type: kind,
    sort: 'name',
    dir: 'asc',
    limit: PICKER_LIMIT,
    ...(source !== null ? { binding_id: source } : {}),
  };
  const list = useQuery({
    queryKey: qkVsphere.objects(q),
    queryFn: () => vsphereApi.objects(q),
    staleTime: 60_000,
  });
  const items = list.data?.items ?? [];
  // one entry per ref (the filter matches by ref); the vCenter's name tells equal names apart
  const seen = new Set<string>();
  const opts = items.filter((o) => (seen.has(o.ref) ? false : (seen.add(o.ref), true)));
  const id = `vm-filter-${kind}`;
  return (
    <label className={className} htmlFor={id}>
      {ti(`s1.f.${kind}`)}
      <Select
        id={id}
        data-testid={id}
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value || null)}
        className="min-w-[180px]"
      >
        <option value="">{ti(kind === 'host' ? 's1.f.allHosts' : 's1.f.allClusters')}</option>
        {value && !opts.some((o) => o.ref === value) && <option value={value}>{value}</option>}
        {opts.map((o) => (
          <option key={o.ref} value={o.ref}>
            {multi && source === null ? `${o.name} — ${o.source_name}` : o.name}
          </option>
        ))}
      </Select>
      {list.data?.next_cursor && (
        <span className="font-normal text-ink-subtle">
          {ti('s1.f.firstN', { count: PICKER_LIMIT })}
        </span>
      )}
    </label>
  );
}

/** A text filter applied when typing pauses (not on every key). */
function DelayedInput({
  id,
  value,
  onChange,
  placeholder,
  ltr,
  className,
}: {
  id: string;
  value: string;
  onChange: (v: string) => void;
  placeholder: string;
  ltr?: boolean;
  className?: string;
}) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  useEffect(() => {
    if (draft === value) return;
    const h = setTimeout(() => onChange(draft), 350);
    return () => clearTimeout(h);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the latest draft only
  }, [draft]);
  return (
    <Input
      id={id}
      data-testid={id}
      value={draft}
      dir={ltr ? 'ltr' : undefined}
      placeholder={placeholder}
      onChange={(e) => setDraft(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === 'Enter') onChange(draft);
      }}
      className={className ?? 'min-w-[180px]'}
    />
  );
}

/** How many filters are set (the search not counted): the phone's "Filters (n)" button. */
export function activeFilterCount(f: VmFilters): number {
  return [
    f.source !== null,
    f.power.length > 0,
    f.host !== null,
    f.cluster !== null,
    f.folder.trim() !== '',
    f.tag.trim() !== '',
    f.condition !== null,
    f.status !== null,
    f.promoted !== null,
    f.include_removed !== 'no',
  ].filter(Boolean).length;
}

export function VmFilterBar({
  filters,
  onChange,
  q,
  onQ,
  sources,
  facets,
  onClear,
  compact,
}: {
  /** phone: only the search and a "Filters (n)" button until it is opened */
  compact?: boolean;
  filters: VmFilters;
  onChange: (f: VmFilters) => void;
  q: string;
  onQ: (q: string) => void;
  sources: VsphereSource[];
  facets: ObjectPage['facets'];
  onClear: () => void;
}) {
  const ti = useInfraT();
  const { t } = useTranslation();
  const set = <K extends keyof VmFilters>(k: K, v: VmFilters[K]) =>
    onChange({ ...filters, [k]: v });
  const moreUsed =
    filters.host !== null ||
    filters.cluster !== null ||
    filters.folder !== '' ||
    filters.tag !== '' ||
    filters.status !== null;
  const [more, setMore] = useState(moreUsed);
  const [open, setOpen] = useState(false);
  const condCount = (id: string) => facets?.condition?.[id];
  const active = activeFilterCount(filters);
  const shown = !compact || open;
  const label = cx(LABEL, compact && 'min-w-0 flex-[1_1_150px]');

  const selects = (
    <>
      {sources.length > 1 && (
        <label className={label} htmlFor="vm-filter-source">
          {ti('s1.f.source')}
          <Select
            id="vm-filter-source"
            data-testid="vm-filter-source"
            value={filters.source ?? ''}
            onChange={(e) =>
              // hosts and clusters are refs of one vCenter: a new source clears them
              onChange({
                ...filters,
                source: e.target.value ? Number(e.target.value) : null,
                host: null,
                cluster: null,
              })
            }
          >
            <option value="">{ti('s1.f.allSources')}</option>
            {sources.map((s) => (
              <option key={s.binding_id} value={s.binding_id}>
                {s.device_name}
              </option>
            ))}
          </Select>
        </label>
      )}
      <label className={label} htmlFor="vm-filter-condition">
        {ti('s1.f.condition')}
        <Select
          id="vm-filter-condition"
          data-testid="vm-filter-condition"
          value={filters.condition ?? ''}
          onChange={(e) => set('condition', (e.target.value || null) as VmFilters['condition'])}
        >
          <option value="">{ti('s1.f.all')}</option>
          <option value="any">{ti('s1.f.anyCondition')}</option>
          {VSPHERE_CONDITIONS.map((c) => (
            <option key={c} value={c}>
              {conditionName(ti, c)}
              {count(condCount(c))}
            </option>
          ))}
        </Select>
      </label>
      <label className={label} htmlFor="vm-filter-promoted">
        {ti('s1.f.promoted')}
        <Select
          id="vm-filter-promoted"
          data-testid="vm-filter-promoted"
          value={filters.promoted === null ? '' : String(filters.promoted)}
          onChange={(e) =>
            set('promoted', e.target.value === '' ? null : e.target.value === 'true')
          }
        >
          <option value="">{ti('s1.f.all')}</option>
          <option value="true">
            {ti('s1.f.promotedYes')}
            {count(facets?.promoted)}
          </option>
          <option value="false">{ti('s1.f.promotedNo')}</option>
        </Select>
      </label>
    </>
  );

  return (
    <div
      className="grid gap-3"
      data-testid="vm-filters"
      role="search"
      aria-label={ti('s1.f.label')}
    >
      <div className="flex flex-wrap items-end gap-3">
        <label className="relative min-w-0 flex-[1_1_260px]">
          <span className="sr-only">{ti('s1.vms.search')}</span>
          <SearchIcon
            size={16}
            className="pointer-events-none absolute start-3 top-1/2 -translate-y-1/2 text-ink-subtle"
          />
          <DelayedInput
            id="vm-search"
            value={q}
            onChange={onQ}
            placeholder={ti('s1.vms.search')}
            className="w-full ps-9"
          />
        </label>
        {compact ? (
          <button
            type="button"
            data-testid="vm-filter-toggle"
            aria-expanded={open}
            onClick={() => setOpen((o) => !o)}
            className={cx(
              'inline-flex h-10 items-center gap-1.5 rounded-full px-4 text-[14px] font-medium',
              active ? 'bg-accent text-accent-on' : 'bg-chip text-ink',
            )}
          >
            {ti('s1.f.label')}
            {active > 0 && <span className="num">{formatNumber(active, 0)}</span>}
          </button>
        ) : (
          selects
        )}
      </div>
      {compact && open && <div className="flex flex-wrap items-end gap-3">{selects}</div>}

      {shown && (
        <>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <div
              role="group"
              aria-label={ti('s1.f.power')}
              className="flex flex-wrap items-center gap-2"
              data-testid="vm-filter-power"
            >
              <span className="text-xs font-medium text-ink-muted">{ti('s1.f.power')}</span>
              {VM_POWER.map((p) => (
                <ToggleChip
                  key={p}
                  label={
                    <>
                      {ti(`s1.power.${p}`)}
                      {facets?.power?.[p] !== undefined && (
                        <span className="num opacity-70">{formatNumber(facets.power[p], 0)}</span>
                      )}
                    </>
                  }
                  checked={filters.power.includes(p)}
                  onChange={(on) =>
                    set('power', on ? [...filters.power, p] : filters.power.filter((x) => x !== p))
                  }
                />
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium text-ink-muted">{ti('s1.f.removed')}</span>
              <span data-testid="vm-filter-removed">
                <SegmentedControl<IncludeRemoved>
                  size="sm"
                  label={ti('s1.f.removed')}
                  value={filters.include_removed}
                  onChange={(v) => set('include_removed', v)}
                  options={[
                    { value: 'no', label: ti('s1.f.removedNo') },
                    { value: 'yes', label: ti('s1.f.removedYes') },
                    { value: 'only', label: ti('s1.f.removedOnly') },
                  ]}
                />
              </span>
            </div>
            <div className="ms-auto flex flex-wrap items-center gap-2">
              <button
                type="button"
                data-testid="vm-filter-more"
                aria-expanded={more}
                onClick={() => setMore((m) => !m)}
                className="h-8 rounded-full px-3 text-[13.5px] font-medium text-accent-ink hover:bg-chip"
              >
                {more ? ti('s1.f.fewer') : ti('s1.f.more')}
              </button>
              {hasFilters(filters, q) && (
                <button
                  type="button"
                  data-testid="vm-filter-clear"
                  onClick={onClear}
                  className="h-8 rounded-full px-3 text-[13.5px] font-medium text-accent-ink hover:bg-chip"
                >
                  {ti('s1.f.clear')}
                </button>
              )}
            </div>
          </div>

          {more && (
            <div className={cx('flex flex-wrap items-end gap-3')} data-testid="vm-filters-more">
              <RefPicker
                className={label}
                kind="host"
                source={filters.source}
                multi={sources.length > 1}
                value={filters.host}
                onChange={(v) => set('host', v)}
              />
              <RefPicker
                className={label}
                kind="cluster"
                source={filters.source}
                multi={sources.length > 1}
                value={filters.cluster}
                onChange={(v) => set('cluster', v)}
              />
              <label className={label} htmlFor="vm-filter-folder">
                {ti('s1.f.folder')}
                <DelayedInput
                  id="vm-filter-folder"
                  value={filters.folder}
                  onChange={(v) => set('folder', v)}
                  placeholder={ti('s1.f.folderPh')}
                />
              </label>
              <label className={label} htmlFor="vm-filter-tag">
                {ti('s1.f.tag')}
                <DelayedInput
                  id="vm-filter-tag"
                  value={filters.tag}
                  onChange={(v) => set('tag', v)}
                  placeholder={ti('s1.f.tagPh')}
                />
              </label>
              <label className={label} htmlFor="vm-filter-status">
                {ti('s1.f.status')}
                <Select
                  id="vm-filter-status"
                  data-testid="vm-filter-status"
                  value={filters.status ?? ''}
                  onChange={(e) => set('status', (e.target.value || null) as VmFilters['status'])}
                >
                  <option value="">{ti('s1.f.all')}</option>
                  {OBJECT_STATUSES.map((s) => (
                    <option key={s} value={s}>
                      {t(`status.${s}`)}
                    </option>
                  ))}
                </Select>
              </label>
            </div>
          )}
        </>
      )}
    </div>
  );
}
