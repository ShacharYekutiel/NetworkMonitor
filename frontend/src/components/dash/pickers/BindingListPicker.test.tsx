// [infra-F0] IT-X21: the binding-variable picker and the import finder on `GET /api/bindings`.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import type { BindingListItem } from '../../../api/infra';
import { VariablesBar } from '../VariablesBar';
import { BINDING_PAGE, isOlderServer } from './BindingListPicker';
import { ApiError } from '../../../api/client';

const item = (id: number, extra: Partial<BindingListItem> = {}): BindingListItem => ({
  id,
  device: { id: 7, name: 'sql-1', host: '10.0.0.7' },
  template_id: 'mssql',
  template_name: { en: 'SQL Server', he: 'SQL Server' },
  template_version: 1,
  instance_key: '',
  state: 'active',
  feature_on: true,
  version_status: 'supported',
  label: 'sql-1 / SQL Server',
  ...extra,
});
const TWO = [
  item(31, { instance_key: 'MAIN', label: 'sql-1 / SQL Server (MAIN)' }),
  item(32, { instance_key: 'REPORTS', label: 'sql-1 / SQL Server (REPORTS)' }),
];

type Route = (url: string) => { status: number; body?: unknown } | undefined;
function setup(route: Route, lang: 'en' | 'he' = 'en') {
  return mockFetch(dashRoutes({ lang }, (_m, url) => route(url)));
}
const VAR = {
  key: 'db',
  type: 'binding' as const,
  label: { en: 'Database server', he: 'שרת מסד נתונים' },
  default: null,
  filter: { template: 'mssql', group_id: 4 },
};
function bar(value: number | null = null, onChange = vi.fn(), phone = false) {
  render(
    <DashWrap>
      <VariablesBar
        variables={[VAR]}
        values={{ db: value }}
        resolved={undefined}
        onChange={onChange}
        phone={phone}
      />
    </DashWrap>,
  );
  return onChange;
}
const page = (items: BindingListItem[], total = items.length, next: string | null = null) => ({
  status: 200,
  body: { items, total, next_cursor: next },
});
const sel = () => screen.getByTestId('dash-var-db') as HTMLSelectElement;

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[infra-F0] IT-X21 binding picker on GET /api/bindings', () => {
  it('two instances on one device → two choices with the server label; choosing stores its id', async () => {
    const calls = setup((url) => (url.startsWith('/api/bindings?') ? page(TWO) : undefined));
    const onChange = bar();
    await waitFor(() => expect(sel().options.length).toBe(3));
    expect(Array.from(sel().options).map((o) => o.textContent)).toEqual([
      '— Choose —',
      'sql-1 / SQL Server (MAIN)',
      'sql-1 / SQL Server (REPORTS)',
    ]);
    // the variable's template and group filter, one page; no device list, no per-device call
    const q = calls.find((c) => c.url.startsWith('/api/bindings?'))!.url;
    expect(q).toContain('template=mssql');
    expect(q).toContain('group_id=4');
    expect(q).toContain(`limit=${BINDING_PAGE}`);
    expect(calls.some((c) => /\/api\/devices\/\d+\/bindings/.test(c.url))).toBe(false);
    fireEvent.change(sel(), { target: { value: '32' } });
    expect(onChange).toHaveBeenCalledWith('db', 32);
    // one page: no search, no paging
    expect(screen.queryByTestId('dash-var-db-search')).toBeNull();
  });

  it('feature OFF: listed disabled with the feature’s name; paused marked', async () => {
    setup((url) => {
      if (url.startsWith('/api/bindings?'))
        return page([
          item(31, { feature_on: false }),
          item(33, { state: 'paused', label: 'sql-2 / SQL Server' }),
        ]);
      if (url === '/api/device-templates/mssql')
        return {
          status: 200,
          body: {
            id: 'mssql',
            name: 'SQL Server',
            requires: { source: 'tds', feature: 'infra_applications' },
          },
        };
      return undefined;
    });
    bar();
    await waitFor(() =>
      expect(sel().options[1].textContent).toBe('sql-1 / SQL Server — Applications is off'),
    );
    expect(sel().options[1].disabled).toBe(true);
    expect(sel().options[2].textContent).toBe('sql-2 / SQL Server (paused)');
    expect(sel().options[2].disabled).toBe(false);
  });

  it('paging and search: Next sends the cursor, Previous goes back; search resets to the first page', async () => {
    const calls = setup((url) => {
      if (!url.startsWith('/api/bindings?')) return undefined;
      const u = new URL(url, 'http://x');
      if (u.searchParams.get('q') === 'rep') return page([TWO[1]], 1);
      if (u.searchParams.get('cursor') === 'c2')
        return page([item(90, { label: 'z / SQL Server' })], 120, null);
      return page(TWO, 120, 'c2');
    });
    bar();
    await waitFor(() => expect(screen.getByText('120 template links')).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => expect(sel().options[1].textContent).toBe('z / SQL Server'));
    expect(calls.some((c) => c.url.includes('cursor=c2'))).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Previous' }));
    await waitFor(() => expect(sel().options[1].textContent).toBe('sql-1 / SQL Server (MAIN)'));
    const search = screen.getByTestId('dash-var-db-search');
    expect(search.getAttribute('aria-label')).toBe('Search by device, address or instance');
    fireEvent.change(search, { target: { value: 'rep' } });
    await waitFor(() => expect(sel().options.length).toBe(2));
    const last = calls.filter((c) => c.url.startsWith('/api/bindings?')).at(-1)!.url;
    expect(last).toContain('q=rep');
    expect(last).not.toContain('cursor=');
  });

  it('a held value on another page: its label read with ids=', async () => {
    const calls = setup((url) => {
      if (url.startsWith('/api/bindings?') && url.includes('ids=77'))
        return page([item(77, { label: 'sql-9 / SQL Server (OLD)' })]);
      if (url.startsWith('/api/bindings?')) return page(TWO, 120, 'c2');
      return undefined;
    });
    bar(77);
    await waitFor(() =>
      expect(Array.from(sel().options).map((o) => o.textContent)).toContain(
        'sql-9 / SQL Server (OLD)',
      ),
    );
    expect(sel().value).toBe('77');
    expect(calls.filter((c) => c.url.includes('ids=')).length).toBe(1);
  });

  it('no binding of the template: said so', async () => {
    setup((url) => (url.startsWith('/api/bindings?') ? page([]) : undefined));
    bar();
    expect((await screen.findByTestId('dash-var-db-none')).textContent).toBe(
      'No link to this template yet.',
    );
  });

  it('older server: 404 and 405 count as "no endpoint"; other errors do not', () => {
    expect(isOlderServer(new ApiError(404, 'not_found', 'nf'))).toBe(true);
    expect(isOlderServer(new ApiError(405, 'method_not_allowed', 'm'))).toBe(true);
    expect(isOlderServer(new ApiError(409, 'feature_disabled', 'off'))).toBe(false);
    expect(isOlderServer(new Error('x'))).toBe(false);
  });

  it('Hebrew and the phone sheet', async () => {
    await i18n.changeLanguage('he');
    setup((url) => (url.startsWith('/api/bindings?') ? page(TWO, 120, 'c2') : undefined), 'he');
    bar(null, vi.fn(), true);
    fireEvent.click(await screen.findByTestId('dash-vars-open'));
    const dlg = await screen.findByRole('dialog');
    await waitFor(() => expect(within(dlg).getByText('120 קישורים')).toBeTruthy());
    expect(within(dlg).getByTestId('dash-var-db-search').getAttribute('placeholder')).toBe(
      'חיפוש לפי התקן, כתובת או מופע',
    );
    expect(sel().getAttribute('aria-label')).toBe('שרת מסד נתונים');
    await i18n.changeLanguage('en');
  });
});
