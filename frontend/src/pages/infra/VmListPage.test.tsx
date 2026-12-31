// [infra-S1] S1-F1 VM list page against the contract (api.md § [infra-S1], mocked): feature-off
// page (toggle OFF and 409 feature_disabled), windowing of 1 000 rows, filters → query, sort and
// cursor paging, the `infra.vms.view` / `table.infra-vms` preferences, condition badges, removed
// rows, Promote entry (admins only), Hebrew RTL, phone cards, menu entry.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import { adminUser, type Call, type Route as FetchRoute } from '../../test/v13';
import { DashWrap, viewerUser } from '../../test/dash';
import { menuSections } from '../../lib/menu';
import type { InfraObject, ObjectPage } from '../../api/infraVsphere';
import { mkPage, mkSource, mkVm } from '../../components/infra/vsphere/__fixtures__/vms';
import { VmListRoute } from './VmListPage';

type Opts = {
  on?: boolean;
  role?: 'admin' | 'viewer';
  lang?: 'en' | 'he';
  prefs?: Record<string, unknown>;
  /** the VM pages by cursor ('' = first page) */
  pages?: Record<string, ObjectPage>;
  objects?: (url: URL) => { status: number; body?: unknown } | undefined;
  sources?: number;
};

const isObj = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);
/** RFC 7386, as the server applies it */
function mergePatch(target: unknown, patch: unknown): Record<string, unknown> {
  const out: Record<string, unknown> = isObj(target) ? { ...target } : {};
  for (const [k, v] of Object.entries(patch as Record<string, unknown>))
    if (v === null) delete out[k];
    else out[k] = isObj(v) ? mergePatch(out[k], v) : v;
  return out;
}

function routes(o: Opts): { route: FetchRoute; prefs: Record<string, unknown> } {
  const prefs: Record<string, unknown> = { ...(o.prefs ?? {}) };
  const user = () => ({
    ...(o.role === 'viewer' ? viewerUser : adminUser),
    language: o.lang ?? 'en',
    preferences: { ...prefs },
  });
  const route: FetchRoute = (method, url, body) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (method === 'GET' && url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: user() } };
    if (method === 'PATCH' && url.startsWith('/api/auth/me')) {
      const p = (body as { preferences?: Record<string, unknown> }).preferences ?? {};
      // [1.9] PATCH /api/auth/me/preferences is a JSON merge patch (decision 9), validated after
      // the merge (as the server: preferences.validate_stored); /api/auth/me sets a value per key
      const next: Record<string, unknown> = url.startsWith('/api/auth/me/preferences')
        ? mergePatch(prefs, p)
        : { ...prefs, ...p };
      const bad = 'infra.vms.view' in p ? viewPrefError(next['infra.vms.view']) : null;
      if (bad)
        return {
          status: 422,
          body: { error: { code: 'validation_error', message: bad, details: null } },
        };
      for (const k of Object.keys(prefs)) delete prefs[k];
      for (const [k, v] of Object.entries(next)) if (v !== null && v !== undefined) prefs[k] = v;
      return { status: 200, body: { user: user() } };
    }
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: {
          default_language: o.lang ?? 'en',
          features: { infra_virtualization: o.on ?? true },
        },
      };
    if (url.startsWith('/api/infra/vsphere'))
      return {
        status: 200,
        body: {
          items: Array.from({ length: o.sources ?? 1 }, (_, i) =>
            mkSource(7 + i, `vc${i + 1}.example.test`),
          ),
        },
      };
    if (url.startsWith('/api/infra/objects')) {
      const u = new URL(url, 'http://x');
      // the contract: VM list limit 25–500; a picker's limit ≥ 1, clamped to
      // infra_object_picker_max (default 50) by the server
      const limit = Number(u.searchParams.get('limit') ?? 100);
      const vms = u.searchParams.get('type') === 'vm';
      if (u.searchParams.has('include_removed') || (vms ? limit < 25 || limit > 500 : limit < 1))
        return {
          status: 422,
          body: { error: { code: 'validation_error', message: 'q', details: null } },
        };
      const custom = o.objects?.(u);
      if (custom && !vms && custom.status === 200) {
        // picker answers are clamped to infra_object_picker_max (default 50)
        const page = custom.body as ObjectPage;
        return { status: 200, body: { ...page, items: page.items.slice(0, Math.min(limit, 50)) } };
      }
      if (custom) return custom;
      if (u.searchParams.get('type') !== 'vm') return { status: 200, body: mkPage([]) };
      const page = o.pages?.[u.searchParams.get('cursor') ?? ''] ?? mkPage([]);
      return { status: 200, body: page };
    }
    return undefined;
  };
  return { route, prefs };
}

/** data-model § [infra-S1] Preferences `infra.vms.view` (what S1-07b validates). */
function viewPrefError(v: unknown): string | null {
  if (v === undefined || v === null) return null;
  const isObj = (x: unknown): x is Record<string, unknown> =>
    !!x && typeof x === 'object' && !Array.isArray(x);
  if (!isObj(v)) return 'not an object';
  if (JSON.stringify(v).length > 2048) return 'too long';
  if (Object.keys(v).some((k) => !['filters', 'sort', 'hidden'].includes(k))) return 'unknown key';
  const f = v.filters ?? {};
  if (!isObj(f)) return 'filters';
  const types: Record<string, (x: unknown) => boolean> = {
    source: (x) => Number.isInteger(x),
    power: (x) => Array.isArray(x) && x.every((p) => ['on', 'off', 'suspended'].includes(p)),
    condition: (x) => typeof x === 'string',
    status: (x) => ['up', 'warning', 'down'].includes(x as string),
    promoted: (x) => typeof x === 'boolean',
    removed: (x) => ['hide', 'include', 'only'].includes(x as string),
    host: (x) => typeof x === 'string',
    cluster: (x) => typeof x === 'string',
    folder: (x) => typeof x === 'string' && x.length <= 256,
    tag: (x) => typeof x === 'string' && x.length <= 128,
  };
  for (const [k, x] of Object.entries(f)) if (!types[k]?.(x)) return `filters.${k}`;
  // S1-07b (757eafa): a host / cluster ref only together with its vCenter
  if (('host' in f || 'cluster' in f) && !('source' in f)) return 'filters.host needs source';
  if (
    v.hidden !== undefined &&
    !(Array.isArray(v.hidden) && v.hidden.every((c) => typeof c === 'string'))
  )
    return 'hidden';
  if (v.sort !== undefined) {
    const s = v.sort as Record<string, unknown>;
    if (!isObj(s) || typeof s.field !== 'string' || !['asc', 'desc'].includes(s.dir as string))
      return 'sort';
  }
  return null;
}

function mock(o: Opts) {
  const calls: Call[] = [];
  const { route, prefs } = routes(o);
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method ?? 'GET').toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, url, body });
      const r = route(method, url, body) ?? {
        status: 404,
        body: { error: { code: 'not_found', message: 'nf', details: null } },
      };
      return new Response(r.body === undefined ? null : JSON.stringify(r.body), {
        status: r.status,
        headers: { 'Content-Type': 'application/json' },
      });
    }),
  );
  return { calls, prefs };
}

const vmCalls = (calls: Call[]) =>
  calls
    .filter((c) => c.url.startsWith('/api/infra/objects') && c.url.includes('type=vm'))
    .map((c) => new URL(c.url, 'http://x').searchParams);
const lastVmQuery = (calls: Call[]) => vmCalls(calls).at(-1)!;

function renderPage(path = '/infra/vms') {
  return render(
    <DashWrap path={path} pattern="/infra/vms">
      <VmListRoute />
    </DashWrap>,
  );
}

const cond = (state: 'warning' | 'down', detail = 'x') => ({
  state,
  since: '2026-12-02T10:00:00Z',
  detail,
  detail_l10n: { en: detail, he: `עב ${detail}` },
});

function sample(): InfraObject[] {
  return [
    mkVm(1, {
      name: 'web01',
      status: 'down',
      host: { ref: 'host-1', name: 'esx1.lab.test', device_id: 41 },
      cluster: { ref: 'domain-c1', name: 'Prod' },
      datastores: [
        { ref: 'datastore-11', name: 'ssd-01' },
        { ref: 'datastore-12', name: 'ssd-02' },
      ],
      conditions: { heartbeat_lost: cond('down', 'no heartbeat for 5 min') },
      attributes: {
        power: 'on',
        ip: '10.0.0.11',
        guest_os: 'Ubuntu Linux (64-bit)',
        cpu_mhz: 1200,
        cpu_count: 4,
        mem_mb_used: 2048,
        mem_mb: 8192,
        snapshot_count: 2,
        snapshot_oldest_age_d: 45.2,
        tools: 'running',
        heartbeat: 'red',
      },
    }),
    mkVm(2, {
      name: 'db02',
      device: { id: 55, name: 'db02' },
      attributes: { power: 'off' },
    }),
    mkVm(3, {
      name: 'old03',
      deleted_at: '2026-12-02T08:00:00Z',
      attributes: { power: 'off' },
    }),
    mkVm(4, { name: 'tpl04', attributes: { power: 'off', template: true } }),
  ];
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('[infra-S1] VM list: feature OFF', () => {
  it('shows the feature-off page and calls no infra endpoint while the toggle is OFF', async () => {
    const { calls } = mock({ on: false });
    renderPage();
    expect(await screen.findByTestId('vms-feature-off')).toBeInTheDocument();
    // [1.11 stage D] "not in use yet" and how it starts; no way to an area switch (removed)
    expect(screen.getByText('Virtual machines are not monitored yet')).toBeInTheDocument();
    expect(screen.getByTestId('vms-feature-off')).toHaveTextContent(
      'link the “VMware vCenter Server” template with “Apply template”',
    );
    expect(screen.getByTestId('vms-feature-off')).not.toHaveTextContent(/feature|Settings/i);
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(calls.some((c) => c.url.startsWith('/api/infra/'))).toBe(false);
  });

  it('he: the same meaning in Hebrew', async () => {
    await i18n.changeLanguage('he');
    mock({ on: false, lang: 'he', role: 'viewer' });
    renderPage();
    const off = await screen.findByTestId('vms-feature-off');
    expect(off).toHaveTextContent('מכונות וירטואליות עדיין לא מנוטרות');
    expect(off).toHaveTextContent('„החלת תבנית”');
    expect(off).toHaveTextContent('מנהל המערכת יכול לקשר אותה.'); // a viewer
    expect(off).not.toHaveTextContent(/תכונות|כבוי/);
  });

  it('a 409 feature_disabled answer shows the same page (toggle switched off meanwhile)', async () => {
    mock({
      objects: () => ({
        status: 409,
        body: {
          error: {
            code: 'feature_disabled',
            message: 'off',
            details: [{ feature: 'infra_virtualization' }],
          },
        },
      }),
    });
    renderPage();
    expect(await screen.findByTestId('vms-feature-off')).toBeInTheDocument();
  });

  it('has no menu entry while OFF and one under Equipment while ON', () => {
    const keys = (vms: boolean) =>
      menuSections({ isAdmin: false, features: {}, vms }).flatMap((s) => s.items.map((i) => i.key));
    expect(keys(false)).not.toContain('vms');
    const on = menuSections({ isAdmin: false, features: {}, vms: true });
    const item = on.find((s) => s.key === 'equipment')!.items.find((i) => i.key === 'vms')!;
    expect(item).toMatchObject({ to: '/infra/vms', label: 'infra.s1.menu' });
  });
});

describe('[infra-S1] VM list: rows', () => {
  it('renders only the rows in view of 1 000 loaded rows, and others after a scroll', async () => {
    const items = Array.from({ length: 1000 }, (_, i) => mkVm(i + 1));
    mock({ pages: { '': mkPage(items) } });
    renderPage();
    await screen.findByTestId('vm-table');
    const rows = screen.getAllByTestId('vm-row');
    expect(rows.length).toBeGreaterThan(5);
    expect(rows.length).toBeLessThan(40);
    expect(rows[0]).toHaveAttribute('data-id', '1');
    expect(screen.getByTestId('vm-total')).toHaveTextContent('1,000 virtual machines');

    const scroller = screen.getByTestId('vm-table-scroll');
    act(() => {
      scroller.scrollTop = 48 * 600;
      fireEvent.scroll(scroller);
    });
    await waitFor(() =>
      expect(screen.getAllByTestId('vm-row')[0]).not.toHaveAttribute('data-id', '1'),
    );
    const ids = screen.getAllByTestId('vm-row').map((r) => Number(r.getAttribute('data-id')));
    expect(Math.min(...ids)).toBeGreaterThan(550);
    expect(ids.length).toBeLessThan(40);
  });

  it('shows status with word and glyph, condition badges, the removed mark and device / Promote', async () => {
    mock({ pages: { '': mkPage(sample()) } });
    renderPage();
    await screen.findByTestId('vm-table');
    const row = (id: number) =>
      screen.getAllByTestId('vm-row').find((r) => r.dataset.id === String(id))!;

    const web = row(1);
    expect(within(web).getByText('Down')).toBeInTheDocument();
    const badge = within(web).getByTestId('vm-condition');
    expect(badge).toHaveAttribute('data-state', 'down');
    expect(badge).toHaveTextContent('Heartbeat lost');
    expect(badge.getAttribute('title')).toContain('no heartbeat for 5 min');
    expect(badge.querySelector('svg')).not.toBeNull();
    expect(within(web).getByText('10.0.0.11').closest('bdi')).toHaveAttribute('dir', 'ltr');
    expect(within(web).getByText('esx1.lab.test').closest('a')).toHaveAttribute(
      'href',
      '/devices/41',
    );
    expect(within(web).getByText('2 · 45 d')).toBeInTheDocument();
    // datastores by the names the server resolved
    expect(within(web).getByText('ssd-01, ssd-02')).toBeInTheDocument();
    expect(within(web).getByTestId('vm-promote')).toBeInTheDocument();

    // promoted: the device link instead of Promote
    expect(within(row(2)).getByTestId('vm-device')).toHaveAttribute('href', '/devices/55');
    expect(within(row(2)).queryByTestId('vm-promote')).toBeNull();

    // no longer exists: marked with word + glyph, greyed, never promotable
    const old = row(3);
    expect(old).toHaveAttribute('data-removed', 'true');
    expect(within(old).getByTestId('vm-removed')).toHaveTextContent('No longer exists');
    expect(within(old).queryByTestId('vm-promote')).toBeNull();
    expect(within(old).queryByTestId('vm-select')).toBeNull();

    // a vSphere template is listed, never promoted
    expect(within(row(4)).getByText('Template')).toBeInTheDocument();
    expect(within(row(4)).queryByTestId('vm-promote')).toBeNull();
  });

  it('says the inventory may be old while a source is not collecting', async () => {
    mock({ pages: { '': mkPage(sample(), { stale: true }) } });
    renderPage();
    expect(await screen.findByTestId('vm-stale')).toBeInTheDocument();
  });

  it('shows the capped total as "more than"', async () => {
    mock({ pages: { '': mkPage(sample(), { total: 5000, capped: true }) } });
    renderPage();
    expect(await screen.findByTestId('vm-total')).toHaveTextContent(
      'More than 5,000 virtual machines',
    );
  });

  it('empty inventory vs nothing matching the filters', async () => {
    mock({});
    renderPage();
    const empty = await screen.findByTestId('vm-empty');
    expect(empty).not.toHaveAttribute('data-filtered');
    expect(empty).toHaveTextContent('No virtual machines yet');
  });
});

describe('[infra-S1] VM list: query, paging, preferences', () => {
  it('fetches the next page with the cursor when the window nears the end', async () => {
    const p1 = Array.from({ length: 20 }, (_, i) => mkVm(i + 1));
    const p2 = Array.from({ length: 20 }, (_, i) => mkVm(i + 21));
    const { calls } = mock({
      pages: { '': mkPage(p1, { total: 40, next_cursor: 'c2' }), c2: mkPage(p2, { total: 40 }) },
    });
    renderPage();
    await waitFor(() => expect(vmCalls(calls).some((q) => q.get('cursor') === 'c2')).toBe(true));
    const [first, second] = vmCalls(calls);
    expect(first.get('facets')).toBe('true');
    expect(first.get('cursor')).toBeNull();
    // the next page: same filters and sort, the cursor, no facets
    expect(second.get('sort')).toBe('name');
    expect(second.get('facets')).toBeNull();
  });

  it('every filter control builds its query parameter, and the kept ones go to the account', async () => {
    const { calls, prefs } = mock({ pages: { '': mkPage(sample()) }, sources: 2 });
    renderPage();
    await screen.findByTestId('vm-table');
    expect(lastVmQuery(calls).get('removed')).toBeNull();

    fireEvent.change(screen.getByTestId('vm-filter-source'), { target: { value: '8' } });
    await waitFor(() => expect(lastVmQuery(calls).get('binding_id')).toBe('8'));

    fireEvent.change(screen.getByTestId('vm-filter-condition'), { target: { value: 'any' } });
    await waitFor(() => expect(lastVmQuery(calls).get('condition')).toBe('any'));

    fireEvent.change(screen.getByTestId('vm-filter-promoted'), { target: { value: 'false' } });
    await waitFor(() => expect(lastVmQuery(calls).get('promoted')).toBe('false'));

    fireEvent.click(within(screen.getByTestId('vm-filter-power')).getByLabelText(/Off/));
    await waitFor(() => expect(lastVmQuery(calls).get('power')).toBe('off'));

    fireEvent.click(
      within(screen.getByTestId('vm-filter-removed')).getByRole('tab', { name: 'Only removed' }),
    );
    await waitFor(() => expect(lastVmQuery(calls).get('removed')).toBe('only'));

    fireEvent.change(screen.getByTestId('vm-search'), { target: { value: 'web' } });
    await waitFor(() => expect(lastVmQuery(calls).get('q')).toBe('web'));

    fireEvent.click(screen.getByTestId('vm-filter-more'));
    fireEvent.change(screen.getByTestId('vm-filter-folder'), { target: { value: '/Prod' } });
    await waitFor(() => expect(lastVmQuery(calls).get('folder')).toBe('/Prod'));
    fireEvent.change(screen.getByTestId('vm-filter-tag'), { target: { value: 'gold' } });
    await waitFor(() => expect(lastVmQuery(calls).get('tag')).toBe('gold'));
    fireEvent.change(screen.getByTestId('vm-filter-status'), { target: { value: 'warning' } });
    await waitFor(() => expect(lastVmQuery(calls).get('status')).toBe('warning'));
    // the host typeahead asks within the chosen vCenter
    fireEvent.focus(screen.getByTestId('vm-filter-host'));
    await waitFor(() =>
      expect(calls.some((c) => c.url.includes('type=host') && c.url.includes('binding_id=8'))).toBe(
        true,
      ),
    );

    // every filter but the search is kept in the account
    await waitFor(() =>
      expect(prefs['infra.vms.view']).toEqual({
        filters: {
          source: 8,
          power: ['off'],
          condition: 'any',
          promoted: false,
          removed: 'only',
          folder: '/Prod',
          tag: 'gold',
          status: 'warning',
        },
      }),
    );

    fireEvent.click(screen.getByTestId('vm-filter-clear'));
    await waitFor(() => {
      const q = lastVmQuery(calls);
      expect([...q.keys()].sort()).toEqual(['dir', 'facets', 'limit', 'sort', 'type']);
    });
  });

  it('host filter: server typeahead within the vCenter, choice by ref, kept with the source', async () => {
    const { calls, prefs } = mock({
      pages: { '': mkPage(sample()) },
      objects: (u) =>
        u.searchParams.get('type') === 'host'
          ? {
              status: 200,
              body: mkPage(
                [mkVm(90, { type: 'host', ref: 'host-1', name: 'esx1.lab.test' })].filter((h) =>
                  h.name.startsWith(u.searchParams.get('q') ?? ''),
                ),
              ),
            }
          : undefined,
    });
    renderPage();
    await screen.findByTestId('vm-table');
    fireEvent.click(screen.getByTestId('vm-filter-more'));
    const host = await screen.findByTestId('vm-filter-host');
    fireEvent.focus(host);
    fireEvent.change(host, { target: { value: 'esx' } });
    const typedQuery = () =>
      calls
        .filter((c) => c.url.includes('type=host'))
        .map((c) => new URL(c.url, 'http://x').searchParams)
        .find((q) => q.get('q') === 'esx');
    await waitFor(() => expect(typedQuery()).toBeDefined());
    const typed = typedQuery()!;
    // no vCenter chosen: every visible one; the picker asks the setting's default (clamped above it)
    expect(typed.get('binding_id')).toBeNull();
    expect(typed.get('limit')).toBe('50');
    const opt = await screen.findByTestId('vm-filter-host-option');
    expect(opt).toHaveTextContent('esx1.lab.test');
    // the menu floats in <body>, outside the filter card (whose overflow: hidden cut it off), a fixed
    // listbox the field controls
    const menu = screen.getByTestId('vm-filter-host-list');
    expect(screen.getByTestId('vm-filters').contains(menu)).toBe(false);
    expect(menu.parentElement).toBe(document.body);
    expect(menu.style.position).toBe('fixed');
    expect(host).toHaveAttribute('aria-controls', menu.id);
    expect(host).toHaveAttribute('aria-expanded', 'true');
    fireEvent.mouseDown(opt);
    await waitFor(() => expect(lastVmQuery(calls).get('host')).toBe('host-1'));
    // the chosen host shows by name (from the rows), not by ref
    await waitFor(() => expect(host).toHaveValue('esx1.lab.test'));
    await waitFor(() =>
      // the picked host's vCenter becomes the source (a ref is only meaningful within one vCenter)
      expect((prefs['infra.vms.view'] as { filters: object }).filters).toEqual({
        source: 7,
        host: 'host-1',
      }),
    );
    fireEvent.click(screen.getByTestId('vm-filter-host-clear'));
    await waitFor(() => expect(lastVmQuery(calls).get('host')).toBeNull());
  });

  it('[1.11 F] a field left and entered again within the blur delay keeps its menu open', async () => {
    mock({ pages: { '': mkPage(sample()) } });
    renderPage();
    await screen.findByTestId('vm-table');
    fireEvent.click(screen.getByTestId('vm-filter-more'));
    const host = await screen.findByTestId('vm-filter-host');
    fireEvent.focus(host);
    expect(await screen.findByTestId('vm-filter-host-list')).toBeInTheDocument();
    fireEvent.blur(host);
    fireEvent.focus(host); // back before the 150 ms close
    await new Promise((r) => setTimeout(r, 250));
    expect(screen.getByTestId('vm-filter-host-list')).toBeInTheDocument();
    // a blur alone still closes it
    fireEvent.blur(host);
    await waitFor(() => expect(screen.queryByTestId('vm-filter-host-list')).toBeNull());
  });

  it('reads filters, sort and hidden columns from the account and writes the sort back', async () => {
    const { calls, prefs } = mock({
      pages: { '': mkPage(sample()) },
      prefs: {
        'infra.vms.view': {
          filters: { power: ['off'], removed: 'include', tag: 'gold' },
          sort: { field: 'host', dir: 'desc' },
          hidden: ['guest_os'],
        },
      },
    });
    renderPage();
    await screen.findByTestId('vm-table');
    const first = vmCalls(calls)[0];
    expect(first.get('power')).toBe('off');
    expect(first.get('removed')).toBe('include');
    expect(first.get('tag')).toBe('gold');
    expect(first.get('sort')).toBe('host');
    expect(first.get('dir')).toBe('desc');
    const heads = () =>
      [...screen.getByTestId('vm-table').querySelectorAll('thead th[data-col]')].map((th) =>
        th.getAttribute('data-col'),
      );
    expect(heads()).not.toContain('guest_os');
    // a column hidden by default by nobody's choice is shown (the account replaced the defaults)
    expect(heads()).toContain('folder');
    expect(screen.getByTestId('vm-sort-host').closest('th')).toHaveAttribute(
      'aria-sort',
      'descending',
    );

    fireEvent.click(screen.getByTestId('vm-sort-power'));
    await waitFor(() => expect(lastVmQuery(calls).get('sort')).toBe('power'));
    expect(lastVmQuery(calls).get('dir')).toBe('asc');
    fireEvent.click(screen.getByTestId('vm-sort-power'));
    await waitFor(() => expect(lastVmQuery(calls).get('dir')).toBe('desc'));
    await waitFor(() =>
      expect((prefs['infra.vms.view'] as { sort: unknown }).sort).toEqual({
        field: 'power',
        dir: 'desc',
      }),
    );
  });

  it('applies filters given in the address without storing them', async () => {
    const { calls, prefs } = mock({ pages: { '': mkPage(sample()) } });
    renderPage('/infra/vms?source=7&host=host-3');
    await screen.findByTestId('vm-table');
    const q = vmCalls(calls)[0];
    expect(q.get('binding_id')).toBe('7');
    expect(q.get('host')).toBe('host-3');
    expect(prefs['infra.vms.view']).toBeUndefined();
  });

  it('a host from the address without a source applies to the visit but is never stored', async () => {
    const { calls, prefs } = mock({ pages: { '': mkPage(sample()) } });
    renderPage('/infra/vms?host=host-3&cluster=domain-c1');
    await screen.findByTestId('vm-table');
    expect(vmCalls(calls)[0].get('host')).toBe('host-3');
    fireEvent.change(screen.getByTestId('vm-filter-condition'), { target: { value: 'any' } });
    await waitFor(() => expect(lastVmQuery(calls).get('condition')).toBe('any'));
    expect(lastVmQuery(calls).get('host')).toBe('host-3');
    await waitFor(() => expect(prefs['infra.vms.view']).toEqual({ filters: { condition: 'any' } }));
    // no preference request was refused
    expect(calls.some((c) => c.method === 'PATCH' && JSON.stringify(c.body).includes('host'))).toBe(
      false,
    );
  });

  it('a column turned off in the Columns menu is hidden and kept in infra.vms.view', async () => {
    const { prefs } = mock({ pages: { '': mkPage(sample()) } });
    renderPage();
    await screen.findByTestId('vm-table');
    fireEvent.click(screen.getByRole('button', { name: 'Columns' }));
    const row = (await screen.findAllByTestId('columns-menu-row')).find(
      (r) => r.getAttribute('data-col') === 'ip',
    )!;
    fireEvent.click(within(row).getByRole('checkbox'));
    await waitFor(() =>
      expect(screen.getByTestId('vm-table').querySelector('th[data-col="ip"]')).toBeNull(),
    );
    await waitFor(() =>
      expect((prefs['infra.vms.view'] as { hidden: string[] }).hidden).toContain('ip'),
    );
  });
});

describe('[1.9] owner round §4: VMs / Templates / All', () => {
  const vmsOnly = () => sample().filter((o) => o.attributes.template !== true);
  const tplOnly = () => sample().filter((o) => o.attributes.template === true);
  const byKind = (u: URL) => {
    if (u.searchParams.get('type') !== 'vm') return undefined;
    const kind = u.searchParams.get('vm_kind') ?? 'vm';
    const items = kind === 'template' ? tplOnly() : kind === 'all' ? sample() : vmsOnly();
    return {
      status: 200,
      body: mkPage(items, {
        facets: {
          power: { on: 1, off: 2, suspended: 0 },
          condition: {},
          promoted: 1,
          vm_kind: { vm: 3, template: 1 },
        },
      }),
    };
  };

  it('default VMs (no vm_kind sent, as the card); Templates sends vm_kind=template and marks rows; All', async () => {
    const { calls, prefs } = mock({ objects: byKind });
    renderPage();
    await screen.findByTestId('vm-table');
    expect(lastVmQuery(calls).get('vm_kind')).toBeNull();
    expect(screen.queryByTestId('vm-template')).toBeNull();
    const kind = screen.getByTestId('vm-filter-kind');
    expect(within(kind).getByRole('tab', { selected: true })).toHaveTextContent('VMs3');
    expect(within(kind).getByRole('tab', { name: /Templates/ })).toHaveTextContent('Templates1');
    expect(within(kind).getByRole('tab', { name: /All/ })).toHaveTextContent('All4');

    fireEvent.click(within(kind).getByRole('tab', { name: /Templates/ }));
    await waitFor(() => expect(lastVmQuery(calls).get('vm_kind')).toBe('template'));
    await waitFor(() =>
      expect(screen.getAllByTestId('vm-name').map((n) => n.textContent)).toEqual(['tpl04']),
    );
    expect(screen.getByTestId('vm-template')).toHaveTextContent('Template');
    expect(screen.getByTestId('vm-filter-clear')).toBeInTheDocument();

    fireEvent.click(within(kind).getByRole('tab', { name: /All/ }));
    await waitFor(() => expect(lastVmQuery(calls).get('vm_kind')).toBe('all'));
    await waitFor(() => expect(screen.getAllByTestId('vm-name')).toHaveLength(4));
    expect(screen.getAllByTestId('vm-template')).toHaveLength(1);
    // not kept in the account (the preference has no such key): a visit starts with VMs
    expect(JSON.stringify(prefs['infra.vms.view'] ?? {})).not.toContain('template');

    fireEvent.click(screen.getByTestId('vm-filter-clear'));
    await waitFor(() => expect(lastVmQuery(calls).get('vm_kind')).toBeNull());
  });

  it('the address chooses it (?vm_kind=template)', async () => {
    const { calls } = mock({ objects: byKind });
    renderPage('/infra/vms?vm_kind=template');
    await screen.findByTestId('vm-table');
    expect(lastVmQuery(calls).get('vm_kind')).toBe('template');
  });

  it('Hebrew: מכונות וירטואליות / תבניות / הכול and the תבנית mark', async () => {
    mock({ objects: byKind, lang: 'he' });
    renderPage();
    await screen.findByTestId('vm-table');
    await waitFor(() => expect(document.documentElement.dir).toBe('rtl'));
    const kind = screen.getByTestId('vm-filter-kind');
    const tabs = within(kind)
      .getAllByRole('tab')
      .map((t) => t.textContent);
    expect(tabs).toEqual(['מכונות וירטואליות3', 'תבניות1', 'הכול4']);
    fireEvent.click(within(kind).getAllByRole('tab')[1]);
    expect(await screen.findByTestId('vm-template')).toHaveTextContent('תבנית');
  });
});

describe('[infra-S1] VM list: Promote entry', () => {
  it('per-row Promote opens the promote dialog with that VM', async () => {
    mock({ pages: { '': mkPage(sample()) } });
    renderPage();
    await screen.findByTestId('vm-table');
    fireEvent.click(screen.getAllByTestId('vm-promote')[0]);
    const dlg = await screen.findByTestId('vm-promote-dialog');
    expect(
      within(dlg)
        .getAllByTestId('vm-promote-target')
        .map((x) => x.textContent),
    ).toEqual(['web01']);
  });

  it('bulk: selected rows → one promotion; more than 100 refused', async () => {
    const items = Array.from({ length: 120 }, (_, i) => mkVm(i + 1));
    mock({ pages: { '': mkPage(items) } });
    renderPage();
    await screen.findByTestId('vm-table');
    const boxes = screen.getAllByTestId('vm-select');
    fireEvent.click(boxes[0]);
    fireEvent.click(boxes[1]);
    expect(screen.getByTestId('vm-bulk')).toHaveTextContent('2 selected');
    fireEvent.click(screen.getByTestId('vm-bulk-promote'));
    const dlg = await screen.findByTestId('vm-promote-dialog');
    expect(within(dlg).getAllByTestId('vm-promote-target')).toHaveLength(2);
    fireEvent.click(within(dlg).getAllByRole('button', { name: 'Close' }).at(-1)!);

    fireEvent.click(screen.getByTestId('vm-select-all'));
    expect(screen.getByTestId('vm-bulk')).toHaveTextContent('120 selected');
    expect(screen.getByTestId('vm-bulk-promote')).toBeDisabled();
    expect(screen.getByTestId('vm-bulk-why')).toHaveTextContent('At most 100');
  });

  it('viewers get neither Promote nor the selection column', async () => {
    mock({ pages: { '': mkPage(sample()) }, role: 'viewer' });
    renderPage();
    await screen.findByTestId('vm-table');
    expect(screen.queryByTestId('vm-promote')).toBeNull();
    expect(screen.queryByTestId('vm-select')).toBeNull();
    expect(screen.queryByTestId('vm-select-all')).toBeNull();
  });
});

describe('[infra-S1] VM list: Hebrew and phone', () => {
  it('Hebrew: RTL page, Hebrew strings, names and addresses isolated', async () => {
    mock({ pages: { '': mkPage(sample()) }, lang: 'he' });
    renderPage();
    await screen.findByTestId('vm-table');
    await waitFor(() => expect(document.documentElement.dir).toBe('rtl'));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('מכונות וירטואליות');
    expect(screen.getByTestId('vm-total')).toHaveTextContent('4 מכונות וירטואליות');
    const removed = screen.getByTestId('vm-removed');
    expect(removed).toHaveTextContent('כבר לא קיימת');
    expect(screen.getAllByTestId('vm-condition')[0]).toHaveTextContent('אובדן דופק');
    expect(screen.getAllByTestId('vm-condition')[0].getAttribute('title')).toContain('עב ');
    expect(screen.getAllByTestId('vm-name')[0].tagName).toBe('BDI');
    expect(screen.getAllByTestId('vm-promote')[0]).toHaveTextContent('הפוך להתקן');
  });

  it('phone width: cards with name, power, host, worst condition and Promote; no table', async () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn((q: string) => ({
        matches: !q.includes('min-width: 641px'),
        media: q,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
      })),
    );
    const items = [...sample(), ...Array.from({ length: 500 }, (_, i) => mkVm(i + 100))];
    mock({ pages: { '': mkPage(items) } });
    renderPage();
    await screen.findByTestId('vm-cards');
    expect(screen.queryByTestId('vm-table')).toBeNull();
    // filters fold behind one button at phone width
    expect(screen.queryByTestId('vm-filter-condition')).toBeNull();
    fireEvent.click(screen.getByTestId('vm-filter-toggle'));
    expect(screen.getByTestId('vm-filter-condition')).toBeInTheDocument();
    expect(screen.getByTestId('vm-filter-power')).toBeInTheDocument();
    const cards = screen.getAllByTestId('vm-card');
    expect(cards.length).toBeLessThan(30); // windowed too
    const web = cards.find((c) => c.dataset.id === '1')!;
    expect(within(web).getByText('web01')).toBeInTheDocument();
    expect(within(web).getByTestId('vm-power')).toHaveTextContent('On');
    expect(within(web).getByText('esx1.lab.test')).toBeInTheDocument();
    expect(within(web).getByTestId('vm-condition')).toHaveTextContent('Heartbeat lost');
    expect(within(web).getByTestId('vm-promote')).toBeInTheDocument();
    expect(cards.find((c) => c.dataset.id === '3')).toHaveAttribute('data-removed', 'true');
  });
});
