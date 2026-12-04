// [infra-S7] S7-F3, contract-mocked (api.md § [infra-S7] `ViewPage`: a foreign view's `hidden_rows`
// and `cell_status` on `cell_bounds` columns; architecture § IT.12.6 / § IT.12.8): the hidden-rows
// line (a count, never names) in the view table, the dashboard table widget and the server
// sections; a content database over the size bound marked with colour, glyph and word; the
// `sharepoint_server` sections of a server page (setup facts, services, application pools, IIS
// sites with the link to the Views tab); feature OFF → no request; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { ViewPage } from '../../../api/infra';
import { adminUser, mockFetch } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { mkWidget, ok } from '../../../test/dashFixtures';
import { DashWidgetView } from '../../dash/widgets';
import { ForeignViewNotes, ViewPageRows } from '../server/ViewsTab';
import { SharePointServerSections } from './ServerSections';

/** The farm's foreign `content_dbs` view (target `mssql_instance` / `databases`). */
const contentDbs = (extra: Partial<ViewPage> = {}): ViewPage => ({
  binding_id: 77,
  template: 'sharepoint_farm',
  view: 'content_dbs',
  title: { en: 'Content databases', he: 'מסדי תוכן' },
  columns: [
    { field: 'label', title: { en: 'Database', he: 'מסד נתונים' }, address: false },
    { field: 'device', title: { en: 'Server', he: 'שרת' }, address: false },
    { field: 'attr.size_mb', title: { en: 'Size (MB)', he: 'גודל (MB)' }, address: false, unit: null },
  ],
  rows: [
    {
      instance_id: 1,
      device_id: 40,
      cells: { label: 'WSS_Content_Intranet', device: 'SQL1', 'attr.size_mb': 256000 },
      status: 'up',
      since: null,
      cell_status: { 'attr.size_mb': 'warning' },
    },
    {
      instance_id: 2,
      device_id: 40,
      cells: { label: 'WSS_Content_HR', device: 'SQL1', 'attr.size_mb': 2048 },
      status: 'up',
      since: null,
      cell_status: {},
    },
  ],
  total: 2,
  capped: false,
  next_cursor: null,
  prev_cursor: null,
  hidden_rows: 3,
  ...extra,
});

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S7] S7-F3 foreign views', () => {
  it('hidden rows: a count only; absent / 0 → nothing', () => {
    mockFetch(() => undefined);
    const { rerender } = render(
      <DashWrap>
        <ForeignViewNotes p={contentDbs()} />
      </DashWrap>,
    );
    expect(screen.getByTestId('view-hidden-rows')).toHaveTextContent('3 rows hidden: on devices you cannot see.');
    rerender(
      <DashWrap>
        <ForeignViewNotes p={contentDbs({ hidden_rows: 0 })} />
      </DashWrap>,
    );
    expect(screen.queryByTestId('view-hidden-rows')).toBeNull();
    rerender(
      <DashWrap>
        <ForeignViewNotes p={contentDbs({ hidden_rows: undefined })} />
      </DashWrap>,
    );
    expect(screen.queryByTestId('view-hidden-rows')).toBeNull();
  });

  it('feature_off (9e183ee): the target feature named, no rows; null / absent → nothing', () => {
    mockFetch(() => undefined);
    const off = contentDbs({ rows: [], total: 0, hidden_rows: 0, feature_off: 'infra_applications' });
    const { rerender } = render(
      <DashWrap>
        <ForeignViewNotes p={off} />
      </DashWrap>,
    );
    const n = screen.getByTestId('view-feature-off');
    expect(n).toHaveAttribute('data-feature', 'infra_applications');
    expect(n).toHaveTextContent(/^Not shown: .+ is off\.$/);
    expect(n.textContent).not.toContain('infra_applications');
    expect(screen.queryByTestId('view-hidden-rows')).toBeNull();
    rerender(
      <DashWrap>
        <ForeignViewNotes p={contentDbs({ feature_off: null })} />
      </DashWrap>,
    );
    expect(screen.queryByTestId('view-feature-off')).toBeNull();
    expect(screen.getByTestId('view-hidden-rows')).toBeInTheDocument();
  });

  it('dashboard table widget: feature_off said under the empty table', () => {
    mockFetch(() => undefined);
    render(
      <DashWrap>
        <DashWidgetView
          widget={mkWidget('t1', 'table', 0, 0, 12, 6)}
          result={ok(contentDbs({ rows: [], total: 0, hidden_rows: 0, feature_off: 'infra_applications' }) as never)}
          ctx={{ canEdit: false, variables: [], onEdit: vi.fn(), onRemove: vi.fn(), onRetry: vi.fn() }}
        />
      </DashWrap>,
    );
    expect(within(screen.getByTestId('table-view')).getByTestId('view-feature-off')).toBeInTheDocument();
  });

  it('cell_bounds: the size cell over the bound marked with colour, glyph and word', () => {
    mockFetch(() => undefined);
    render(
      <DashWrap>
        <ViewPageRows p={contentDbs()} phone={false} />
      </DashWrap>,
    );
    const rows = screen.getAllByTestId('view-row');
    const mark = rows[0].querySelector('[data-cell-status="warning"]')!;
    expect(mark).not.toBeNull();
    expect(mark).toHaveTextContent('256,000');
    expect(mark.querySelector('.sr-only')).toHaveTextContent('Size (MB): Warning');
    expect(rows[1].querySelector('[data-cell-status]')).toBeNull();
  });

  it('dashboard table widget over the foreign view: the marks and the hidden line', () => {
    mockFetch(() => undefined);
    render(
      <DashWrap>
        <DashWidgetView
          widget={mkWidget('t1', 'table', 0, 0, 12, 6)}
          result={ok(contentDbs() as never)}
          ctx={{ canEdit: false, variables: [], onEdit: vi.fn(), onRemove: vi.fn(), onRetry: vi.fn() }}
        />
      </DashWrap>,
    );
    const t = screen.getByTestId('table-view');
    expect(t.querySelector('[data-cell-status="warning"]')).not.toBeNull();
    expect(within(t).getByTestId('view-hidden-rows')).toHaveAttribute('data-n', '3');
  });

  it('Hebrew', async () => {
    mockFetch(() => undefined);
    await i18n.changeLanguage('he');
    const { rerender } = render(
      <DashWrap>
        <ForeignViewNotes p={contentDbs({ hidden_rows: 1 })} />
      </DashWrap>,
    );
    expect(screen.getByTestId('view-hidden-rows')).toHaveTextContent('שורה 1 מוסתרת: בהתקן שאינו גלוי לכם.');
    rerender(
      <DashWrap>
        <ForeignViewNotes p={contentDbs({ rows: [], total: 0, hidden_rows: 0, feature_off: 'infra_applications' })} />
      </DashWrap>,
    );
    expect(screen.getByTestId('view-feature-off')).toHaveTextContent(/^לא מוצג: .+ כבוי\.$/);
  });
});

const page = (view: string, title: string, rows: ViewPage['rows'], extra: Partial<ViewPage> = {}): ViewPage => ({
  binding_id: 51,
  template: 'sharepoint_server',
  view,
  title: { en: title, he: title },
  columns: [
    { field: 'label', title: { en: 'Name', he: 'שם' }, address: false },
    { field: 'status', title: { en: 'Status', he: 'מצב' }, address: false },
  ],
  rows,
  total: rows.length,
  capped: false,
  next_cursor: null,
  prev_cursor: null,
  ...extra,
});
const row = (i: number, label: string, status: 'up' | 'down' | null = 'up') => ({
  instance_id: i,
  device_id: 21,
  cells: { label, status },
  status,
  since: null,
});
const SETUP: ViewPage = {
  ...page('setup', 'Setup', []),
  columns: [
    { field: 'attr.version', title: { en: 'Version', he: 'גרסה' }, address: false },
    { field: 'attr.server_role', title: { en: 'Role', he: 'תפקיד' }, address: false },
    { field: 'attr.build_month', title: { en: 'Build released', he: 'שחרור ה-build' }, address: false },
    { field: 'attr.farm_id', title: { en: 'Farm', he: 'חווה' }, address: false },
  ],
  rows: [
    {
      instance_id: 1,
      device_id: 21,
      cells: {
        'attr.version': '16.0.20326.20278',
        'attr.server_role': 'Application',
        'attr.build_month': '2026-11',
        'attr.farm_id': null,
      },
      status: null,
      since: null,
    },
  ],
  total: 1,
};

function serverRoutes({ on = true, lang = 'en' }: { on?: boolean; lang?: 'en' | 'he' } = {}) {
  return mockFetch((_m: string, url: string) => {
    if (url.startsWith('/api/setup/status')) return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me')) return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: lang, features: { infra_applications: on } } };
    if (url === '/api/devices/21/bindings')
      return {
        status: 200,
        body: {
          items: [
            { id: 50, device_id: 21, template_id: 'windows_server', view_ids: ['services'] },
            {
              id: 51,
              device_id: 21,
              template_id: 'sharepoint_server',
              view_ids: ['setup', 'services', 'app_pools', 'iis_sites'],
            },
          ],
        },
      };
    if (url.startsWith('/api/bindings/51/views/setup')) return { status: 200, body: SETUP };
    if (url.startsWith('/api/bindings/51/views/services'))
      return { status: 200, body: page('services', 'Services', [row(1, 'SPTimerV4', 'down'), row(2, 'W3SVC')]) };
    if (url.startsWith('/api/bindings/51/views/app_pools'))
      return {
        status: 200,
        body: page('app_pools', 'Application pools', [row(1, 'SharePoint - 80', 'down')], {
          total: 40,
          next_cursor: 'c2',
        }),
      };
    if (url.startsWith('/api/bindings/51/views/iis_sites'))
      return { status: 200, body: page('iis_sites', 'IIS sites', []) };
    return undefined;
  });
}
const mountServer = () =>
  render(
    <DashWrap>
      <SharePointServerSections deviceId={21} />
    </DashWrap>,
  );

describe('[infra-S7] S7-F3 sharepoint_server sections', () => {
  it('setup facts, then services / pools / sites with counts and the Views link; only its own binding', async () => {
    const calls = serverRoutes();
    mountServer();
    const card = await screen.findByTestId('sp-server-card');
    expect(card).toHaveAttribute('data-binding', '51');
    expect(screen.getByText('SharePoint server')).toBeInTheDocument();
    const setup = await within(card).findByTestId('sp-server-setup');
    expect(setup).toHaveTextContent('Version16.0.20326.20278');
    expect(setup).toHaveTextContent('RoleApplication');
    expect(within(setup).getByText('2026-11').closest('bdi')).toHaveAttribute('dir', 'ltr');
    expect(setup.querySelector('[data-field="attr.farm_id"]')).toHaveTextContent('—');
    await waitFor(() => expect(within(card).getAllByTestId('sp-server-section')).toHaveLength(4));
    const s = within(card).getAllByTestId('sp-server-section');
    expect(s.map((x) => x.getAttribute('data-view'))).toEqual(['setup', 'services', 'app_pools', 'iis_sites']);
    expect(s[1]).toHaveTextContent('Services');
    expect(within(s[1]).getAllByTestId('view-row')[0]).toHaveTextContent('Down');
    expect(within(s[2]).getByTestId('sp-server-more')).toHaveTextContent('Showing 1 of 40.');
    expect(within(s[2]).getByRole('link', { name: 'All rows in the Views tab' })).toHaveAttribute(
      'href',
      '/?tab=views#infra-view-51-app_pools',
    );
    expect(s[3]).toHaveTextContent('No rows');
    // only the sharepoint_server binding's views, the first rows only
    const viewCalls = calls.filter((c) => c.url.includes('/views/'));
    expect(viewCalls.every((c) => c.url.startsWith('/api/bindings/51/views/') && c.url.includes('limit=25'))).toBe(true);
    expect(viewCalls).toHaveLength(4);
  });

  it('feature OFF: no request, nothing shown', async () => {
    const calls = serverRoutes({ on: false });
    mountServer();
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true));
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('sp-server-card')).toBeNull();
    expect(calls.filter((c) => c.url.startsWith('/api/devices/21') || c.url.includes('/views/'))).toEqual([]);
  });

  it('Hebrew at phone width: cards instead of the table, title in Hebrew', async () => {
    stubViewport(390);
    serverRoutes({ lang: 'he' });
    mountServer();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const card = await screen.findByTestId('sp-server-card');
    expect(screen.getByText('שרת SharePoint')).toBeInTheDocument();
    await waitFor(() => expect(within(card).getAllByTestId('view-card').length).toBeGreaterThan(0));
    expect(within(card).queryAllByTestId('view-row')).toHaveLength(0);
  });
});
