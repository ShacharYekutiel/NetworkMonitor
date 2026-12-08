// [infra-S1] VM list state: every filter builds the right query of `GET /api/infra/objects`, the
// `infra.vms.view` preference round trip (only the contract's filter keys are kept), sort toggling,
// filters from the address, and which rows may be promoted.
import { describe, expect, it } from 'vitest';
import { mkVm } from './__fixtures__/vms';
import {
  DEFAULT_HIDDEN,
  DEFAULT_SORT,
  DEFAULT_VIEW,
  EMPTY_FILTERS,
  VM_PAGE_SIZE,
  buildObjectQuery,
  filtersFromSearch,
  hasFilters,
  nextSort,
  normalizeView,
  promotable,
  rowConditions,
  storedView,
  vmText,
  type VmFilters,
} from './vmView';

const q = (f: Partial<VmFilters>, text = '') =>
  buildObjectQuery({ ...EMPTY_FILTERS, ...f }, text, DEFAULT_SORT);

describe('[infra-S1] buildObjectQuery', () => {
  it('asks for VMs sorted by name with the page size by default', () => {
    expect(q({})).toEqual({ type: 'vm', sort: 'name', dir: 'asc', limit: VM_PAGE_SIZE });
  });

  it.each<[string, Partial<VmFilters>, string, Record<string, unknown>]>([
    ['source', { source: 7 }, '', { binding_id: 7 }],
    ['search', {}, '  web ', { q: 'web' }],
    [
      'power (in the contract order)',
      { power: ['suspended', 'on'] },
      '',
      { power: 'on,suspended' },
    ],
    ['host', { host: 'host-12' }, '', { host: 'host-12' }],
    ['cluster', { cluster: 'domain-c7' }, '', { cluster: 'domain-c7' }],
    ['folder prefix', { folder: ' /Prod/Web ' }, '', { folder: '/Prod/Web' }],
    ['tag', { tag: 'backup-daily' }, '', { tag: 'backup-daily' }],
    ['any condition', { condition: 'any' }, '', { condition: 'any' }],
    ['one condition', { condition: 'snapshot_age' }, '', { condition: 'snapshot_age' }],
    ['status', { status: 'down' }, '', { status: 'down' }],
    ['promoted', { promoted: true }, '', { promoted: 'true' }],
    ['not promoted', { promoted: false }, '', { promoted: 'false' }],
    ['include removed', { removed: 'include' }, '', { removed: 'include' }],
    ['only removed', { removed: 'only' }, '', { removed: 'only' }],
  ])('%s', (_name, f, text, expected) => {
    expect(q(f, text)).toEqual({
      type: 'vm',
      sort: 'name',
      dir: 'asc',
      limit: VM_PAGE_SIZE,
      ...expected,
    });
  });

  it('leaves out empty values and passes the sort', () => {
    const r = buildObjectQuery({ ...EMPTY_FILTERS, folder: '  ', tag: '' }, ' ', {
      field: 'snapshot_oldest_age_d',
      dir: 'desc',
    });
    expect(r).toEqual({
      type: 'vm',
      sort: 'snapshot_oldest_age_d',
      dir: 'desc',
      limit: VM_PAGE_SIZE,
    });
  });
});

describe('[infra-S1] infra.vms.view', () => {
  it('stores nothing for the default view (the key is removed)', () => {
    expect(storedView(DEFAULT_VIEW)).toBeNull();
  });

  it('round-trips every filter (the search is not part of it), sort and hidden columns', () => {
    const v = {
      filters: {
        ...EMPTY_FILTERS,
        source: 7,
        power: ['off' as const],
        condition: 'any' as const,
        promoted: false,
        removed: 'only' as const,
        host: 'host-12',
        cluster: 'domain-c7',
        folder: '/Prod',
        tag: 'gold',
        status: 'down' as const,
      },
      sort: { field: 'host' as const, dir: 'desc' as const },
      hidden: ['guest_os', 'tags'],
    };
    const stored = storedView(v);
    expect(stored).toEqual({
      filters: {
        source: 7,
        power: ['off'],
        condition: 'any',
        status: 'down',
        promoted: false,
        removed: 'only',
        host: 'host-12',
        cluster: 'domain-c7',
        folder: '/Prod',
        tag: 'gold',
      },
      sort: { field: 'host', dir: 'desc' },
      hidden: ['guest_os', 'tags'],
    });
    expect(normalizeView(JSON.parse(JSON.stringify(stored)))).toEqual(v);
  });

  it('stores only what differs from the defaults, within the contract lengths', () => {
    expect(
      storedView({
        ...DEFAULT_VIEW,
        filters: { ...EMPTY_FILTERS, folder: `  ${'x'.repeat(300)}` },
      }),
    ).toEqual({ filters: { folder: 'x'.repeat(256) } });
    expect(
      storedView({ ...DEFAULT_VIEW, filters: { ...EMPTY_FILTERS, removed: 'include' } }),
    ).toEqual({ filters: { removed: 'include' } });
  });

  it('host / cluster are stored and read only together with a source', () => {
    const f = { ...EMPTY_FILTERS, host: 'host-1', cluster: 'c-1' };
    expect(storedView({ ...DEFAULT_VIEW, filters: f })).toBeNull();
    expect(storedView({ ...DEFAULT_VIEW, filters: { ...f, source: 7 } })).toEqual({
      filters: { source: 7, host: 'host-1', cluster: 'c-1' },
    });
    expect(normalizeView({ filters: { host: 'host-1' } })!.filters.host).toBeNull();
    expect(normalizeView({ filters: { source: 7, host: 'host-1' } })!.filters.host).toBe('host-1');
  });

  it('reads malformed or unknown values as the defaults', () => {
    expect(normalizeView('x')).toBeUndefined();
    expect(
      normalizeView({
        filters: {
          source: -1,
          power: ['on', 'bogus'],
          condition: 'nope',
          promoted: 'yes',
          removed: true,
          status: 'bad',
          host: 5,
          tag: 'x'.repeat(129),
        },
        sort: { field: 'annotation', dir: 'up' },
        hidden: ['name', 'bogus', 'ip'],
      }),
    ).toEqual({
      filters: { ...EMPTY_FILTERS, power: ['on'] },
      sort: DEFAULT_SORT,
      // `name` cannot be hidden; unknown ids are dropped
      hidden: ['ip'],
    });
    expect(normalizeView({})!.hidden).toEqual(DEFAULT_HIDDEN);
  });
});

describe('[infra-S1] sort, address, rows', () => {
  it('flips the direction on the same column and starts ascending on another', () => {
    expect(nextSort(DEFAULT_SORT, 'name')).toEqual({ field: 'name', dir: 'desc' });
    expect(nextSort({ field: 'name', dir: 'desc' }, 'name')).toEqual({ field: 'name', dir: 'asc' });
    expect(nextSort({ field: 'name', dir: 'desc' }, 'host')).toEqual({ field: 'host', dir: 'asc' });
  });

  it('applies filters given in the address over the stored ones', () => {
    const p = new URLSearchParams(
      'source=9&host=host-1&cluster=c-2&condition=heartbeat_lost&status=warning&removed=only',
    );
    expect(filtersFromSearch(p, { ...EMPTY_FILTERS, power: ['on'] })).toEqual({
      ...EMPTY_FILTERS,
      power: ['on'],
      source: 9,
      host: 'host-1',
      cluster: 'c-2',
      condition: 'heartbeat_lost',
      status: 'warning',
      removed: 'only',
    });
    expect(filtersFromSearch(new URLSearchParams('source=x&condition=bad'), EMPTY_FILTERS)).toEqual(
      EMPTY_FILTERS,
    );
  });

  it('knows when a filter is set', () => {
    expect(hasFilters(EMPTY_FILTERS, '')).toBe(false);
    expect(hasFilters(EMPTY_FILTERS, 'x')).toBe(true);
    expect(hasFilters({ ...EMPTY_FILTERS, removed: 'include' }, '')).toBe(true);
  });

  it('offers Promote only for a current, not promoted VM that is not a template', () => {
    expect(promotable(mkVm(1))).toBe(true);
    expect(promotable(mkVm(1, { device: { id: 3, name: 'x' } }))).toBe(false);
    expect(promotable(mkVm(1, { deleted_at: '2026-12-02T00:00:00Z' }))).toBe(false);
    expect(promotable(mkVm(1, { attributes: { template: true } }))).toBe(false);
    expect(promotable(mkVm(1, { type: 'host' }))).toBe(false);
  });

  it('reads tags as an array and datastores by name', () => {
    const o = mkVm(1, {
      attributes: { tags: ['gold', 'backup, daily'] },
      datastores: [
        { ref: 'datastore-1', name: 'ssd-01' },
        { ref: 'datastore-2', name: '' },
      ],
    });
    expect(vmText.tags(o)).toEqual(['gold', 'backup, daily']);
    expect(vmText.tags(mkVm(2, { attributes: { tags: 'a,b' } }))).toEqual([]);
    expect(vmText.datastores(o)).toEqual(['ssd-01', 'datastore-2']);
  });

  it('orders a row’s conditions worst first', () => {
    const c = (state: 'warning' | 'down') => ({ state, since: '', detail: '', detail_l10n: null });
    const r = rowConditions(
      mkVm(1, {
        conditions: {
          snapshot_age: c('warning'),
          heartbeat_lost: c('down'),
          power_off_unexpected: c('warning'),
        },
      }),
    );
    expect(r.map((x) => x.id)).toEqual(['heartbeat_lost', 'power_off_unexpected', 'snapshot_age']);
  });
});

describe('[1.9] owner round §4: vm_kind', () => {
  it('VMs by default (no vm_kind: the server default, the card count); templates / all sent', () => {
    expect(EMPTY_FILTERS.kind).toBe('vm');
    expect(q({}).vm_kind).toBeUndefined();
    expect(q({ kind: 'template' }).vm_kind).toBe('template');
    expect(q({ kind: 'all' }).vm_kind).toBe('all');
    expect(hasFilters({ ...EMPTY_FILTERS, kind: 'template' }, '')).toBe(true);
  });

  it('is not stored in infra.vms.view (no such key there) and reads back as VMs', () => {
    const v = { ...DEFAULT_VIEW, filters: { ...EMPTY_FILTERS, kind: 'template' as const } };
    expect(storedView(v)).toBeNull();
    expect(normalizeView({ filters: { kind: 'template' } })?.filters.kind).toBe('vm');
  });

  it('the address can choose it', () => {
    const f = filtersFromSearch(new URLSearchParams('vm_kind=template'), EMPTY_FILTERS);
    expect(f.kind).toBe('template');
    expect(filtersFromSearch(new URLSearchParams('vm_kind=x'), EMPTY_FILTERS).kind).toBe('vm');
  });
});
