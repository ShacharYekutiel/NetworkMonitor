// [infra-S1] Filters of the VM list (design § 6.2: cluster / host / folder / tag / state, plus
// source, power, condition, status, promoted and "include removed"). Every filter is applied by the
// server (`GET /api/infra/objects`); the facet counts come from the same request.
import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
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
  type VmKindQuery,
  type VsphereSource,
} from '../../../api/infraVsphere';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { ToggleChip } from '../../kit';
import { SearchIcon, XIcon } from '../../icons';
import { Input, Select, SegmentedControl, cx } from '../../ui';
import { useFloatingPlacement } from '../../floating';
import { conditionName } from './VmCells';
import { hasFilters, type RemovedMode, type VmFilters } from './vmView';

/**
 * Typeahead rows per keystroke: the default of `infra_object_picker_max`; the server clamps a larger
 * `limit` to the setting (api.md [infra-S1] "Typeahead").
 */
export const PICKER_LIMIT = 50;

const LABEL = 'grid gap-1 text-xs font-medium text-ink-muted';

function count(n: number | undefined) {
  return n === undefined ? '' : ` (${formatNumber(n, 0)})`;
}

/** A segment's label with its facet count (as the power chips show theirs). */
function kindLabel(text: string, n: number | undefined) {
  return (
    <>
      {text}
      {n !== undefined && <span className="num ms-1 opacity-70">{formatNumber(n, 0)}</span>}
    </>
  );
}

/**
 * Host or cluster filter: a typeahead on the server (api.md [infra-S1] "Typeahead": `q` matches the
 * name, prefix matches first). `name` is the chosen object's name when known (from the list rows).
 */
function RefPicker({
  kind,
  source,
  multi,
  value,
  name,
  onChange,
  className,
}: {
  className: string;
  kind: 'host' | 'cluster';
  source: number | null;
  multi: boolean;
  value: string | null;
  name: string | null;
  /** the chosen ref and the vCenter binding it belongs to (null = cleared) */
  onChange: (v: string | null, bindingId?: number) => void;
}) {
  const ti = useInfraT();
  const [draft, setDraft] = useState('');
  const [term, setTerm] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [picked, setPicked] = useState<{ ref: string; name: string } | null>(null);
  const field = useRef<HTMLDivElement>(null);
  const menu = useRef<HTMLUListElement>(null);
  const close = useCallback(() => setOpen(false), []);
  // the menu floats over the page (portal, fixed): the filter card is `overflow: hidden` and cut it off
  // at its lower edge, behind the table (owner test round, release-infra f4763057)
  const menuStyle = useFloatingPlacement(open, field, menu, {
    maxHeight: 288,
    minWidth: 220,
    onAway: close,
  });
  // the option the arrow keys reach is scrolled into the menu's view
  useEffect(() => {
    if (!open) return;
    const el = menu.current?.querySelector<HTMLElement>('[aria-selected="true"]');
    el?.scrollIntoView?.({ block: 'nearest' });
  }, [open, active]);
  useEffect(() => {
    const h = setTimeout(() => setTerm(draft.trim()), 250);
    return () => clearTimeout(h);
  }, [draft]);
  const q: ObjectQuery = {
    type: kind,
    limit: PICKER_LIMIT,
    ...(source !== null ? { binding_id: source } : {}),
    ...(term ? { q: term } : {}),
  };
  const list = useQuery({
    queryKey: qkVsphere.objects(q),
    queryFn: () => vsphereApi.objects(q),
    enabled: open,
    staleTime: 30_000,
  });
  const opts = list.data?.items ?? [];
  const id = `vm-filter-${kind}`;
  const listId = `${id}-list`;
  const shownName = value ? (name ?? (picked?.ref === value ? picked.name : null) ?? value) : '';
  // the close a blur schedules (so a press on an option still lands) is cancelled by a new focus:
  // a field left and entered again within the delay keeps its menu open
  const blurClose = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(blurClose.current), []);
  const choose = (o: { ref: string; name: string; binding_id: number }) => {
    setPicked(o);
    onChange(o.ref, o.binding_id);
    setDraft('');
    setOpen(false);
  };
  return (
    <div className={className}>
      <label htmlFor={id}>{ti(`s1.f.${kind}`)}</label>
      <div className="relative" ref={field}>
        <Input
          id={id}
          data-testid={id}
          role="combobox"
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          autoComplete="off"
          value={open ? draft : shownName}
          placeholder={ti(kind === 'host' ? 's1.f.allHosts' : 's1.f.allClusters')}
          onFocus={() => {
            clearTimeout(blurClose.current);
            setDraft('');
            setActive(0);
            setOpen(true);
          }}
          onBlur={() => {
            clearTimeout(blurClose.current);
            blurClose.current = setTimeout(() => setOpen(false), 150);
          }}
          onChange={(e) => {
            setDraft(e.target.value);
            setActive(0);
            setOpen(true);
          }}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown') {
              e.preventDefault();
              // closed (after Escape): the arrow opens the menu again, on its first option
              if (!open) {
                setDraft('');
                setActive(0);
                setOpen(true);
              } else setActive((a) => Math.min(a + 1, Math.max(0, opts.length - 1)));
            } else if (e.key === 'ArrowUp') {
              e.preventDefault();
              setActive((a) => Math.max(a - 1, 0));
            } else if (e.key === 'Enter' && open && opts[active]) {
              e.preventDefault();
              choose(opts[active]);
            } else if (e.key === 'Escape') setOpen(false);
          }}
          className={cx('min-w-[180px]', value && 'pe-9')}
        />
        {value && !open && (
          <button
            type="button"
            data-testid={`${id}-clear`}
            aria-label={ti('s1.f.clearOne', { name: ti(`s1.f.${kind}`) })}
            title={ti('s1.f.clearOne', { name: ti(`s1.f.${kind}`) })}
            onClick={() => onChange(null)}
            className="absolute end-2 top-1/2 grid h-6 w-6 -translate-y-1/2 place-items-center rounded-full text-ink-muted hover:bg-chip hover:text-ink"
          >
            <XIcon size={14} />
          </button>
        )}
      </div>
      {open &&
        createPortal(
          <ul
            ref={menu}
            id={listId}
            role="listbox"
            data-testid={`${id}-list`}
            aria-label={ti(`s1.f.${kind}`)}
            style={menuStyle}
            // keeps the focus in the field: a press on the menu's scrollbar does not blur (and close) it
            onMouseDown={(e) => e.preventDefault()}
            className="z-[65] m-0 grid list-none content-start gap-0.5 overflow-y-auto overscroll-contain rounded-xl bg-surface p-1 text-sm text-ink shadow-[0_18px_60px_rgba(0,0,0,0.18),0_0_0_1px_var(--border)]"
          >
            {list.isLoading ? (
              <li className="px-3 py-2 text-ink-muted">…</li>
            ) : opts.length === 0 ? (
              <li className="px-3 py-2 text-ink-muted">{ti('s1.f.noChoice')}</li>
            ) : (
              opts.map((o, i) => (
                <li
                  key={`${o.binding_id}:${o.ref}`}
                  role="option"
                  aria-selected={i === active}
                  data-testid={`${id}-option`}
                  data-ref={o.ref}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    choose(o);
                  }}
                  className={cx(
                    'cursor-pointer truncate rounded-[10px] px-3 py-2 font-normal',
                    i === active ? 'bg-chip' : 'hover:bg-chip',
                  )}
                >
                  <bdi dir="auto">{o.name}</bdi>
                  {multi && source === null && (
                    <span className="text-ink-muted"> — {o.source_name}</span>
                  )}
                </li>
              ))
            )}
            {list.data?.next_cursor && (
              <li className="px-3 py-1.5 text-xs text-ink-subtle">{ti('s1.f.typeMore')}</li>
            )}
          </ul>,
          document.body,
        )}
    </div>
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
    f.removed !== 'hide',
    f.kind !== 'vm',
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
  names,
}: {
  /** names of the chosen host / cluster, when the rows tell them */
  names?: { host: string | null; cluster: string | null };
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
  // a host / cluster belongs to one vCenter: picking one also chooses its vCenter (when none is)
  const pickRef = (k: 'host' | 'cluster', v: string | null, bindingId?: number) =>
    onChange({
      ...filters,
      [k]: v,
      ...(v !== null && filters.source === null && bindingId !== undefined
        ? { source: bindingId }
        : {}),
    });
  const [open, setOpen] = useState(false);
  const condCount = (id: string) => facets?.condition?.[id];
  // [1.9] owner round §4: the `vm_kind` facet (counted under every other filter)
  const kindCount = (v: VmKindQuery) => {
    const k = facets?.vm_kind;
    if (!k) return undefined;
    return v === 'all' ? k.vm + k.template : k[v];
  };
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
                <SegmentedControl<RemovedMode>
                  size="sm"
                  label={ti('s1.f.removed')}
                  value={filters.removed}
                  onChange={(v) => set('removed', v)}
                  options={[
                    { value: 'hide', label: ti('s1.f.removedNo') },
                    { value: 'include', label: ti('s1.f.removedYes') },
                    { value: 'only', label: ti('s1.f.removedOnly') },
                  ]}
                />
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium text-ink-muted">{ti('s1.f.kind')}</span>
              <span data-testid="vm-filter-kind">
                <SegmentedControl<VmKindQuery>
                  size="sm"
                  label={ti('s1.f.kind')}
                  value={filters.kind}
                  onChange={(v) => set('kind', v)}
                  options={(
                    [
                      ['vm', 's1.f.kindVm'],
                      ['template', 's1.f.kindTemplate'],
                      ['all', 's1.f.kindAll'],
                    ] as const
                  ).map(([v, key]) => ({ value: v, label: kindLabel(ti(key), kindCount(v)) }))}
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
                name={names?.host ?? null}
                onChange={(v, b) => pickRef('host', v, b)}
              />
              <RefPicker
                className={label}
                kind="cluster"
                source={filters.source}
                multi={sources.length > 1}
                value={filters.cluster}
                name={names?.cluster ?? null}
                onChange={(v, b) => pickRef('cluster', v, b)}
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
