// [infra-S7] S7-F1: the generic `binding_list` param (data-model § [infra-S7], api.md § [infra-S7]
// `Param`): ids from the S5 binding picker (`GET /api/bindings?template=`), labels by `ids=`, remove,
// the cap `max_items` said with its reason, the server's per-entry 422, a binding no longer visible,
// read-only, the params body, and no request while the target template's feature is OFF; he.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import { ApiError } from '../../../api/client';
import type { TemplateParam } from '../../../api/infra';
import { adminUser, authRoutes, mockFetch } from '../../../test/v13';
import { DashWrap } from '../../../test/dash';
import { paramErrors, paramsBody } from '../bindings/ParamsForm';
import {
  BindingListField,
  bindingIdsOf,
  bindingIdsText,
  serverBindingListErrors,
} from './BindingListField';

const P: TemplateParam = {
  key: 'sql_instances',
  type: 'binding_list',
  template: 'mssql_instance',
  max_items: 2,
  default: [],
  label: 'SQL Server instances',
};
const item = (id: number, label: string, extra: object = {}) => ({
  id,
  device: { id: id + 100, name: `D${id}`, host: 'h' },
  template_id: 'mssql_instance',
  template_name: 'SQL Server',
  template_version: 1,
  instance_key: 'MSSQLSERVER',
  state: 'active',
  feature_on: true,
  version_status: null,
  label,
  ...extra,
});
const ITEMS = [
  item(61, 'SQL1 / SQL Server'),
  item(62, 'SQL2 / SQL Server', { state: 'paused' }),
  item(63, 'SQL3 / SQL Server'),
];

function routes(on = true, lang: 'en' | 'he' = 'en') {
  return (m: string, url: string) => {
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    const a = authRoutes(m, url);
    if (a) return a;
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_applications: on } },
      };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: {
          items: [
            {
              id: 'mssql_instance',
              name: 'SQL Server',
              schema: 2,
              requires: { feature: 'infra_applications' },
            },
          ],
        },
      };
    if (url.startsWith('/api/bindings?template=mssql_instance'))
      return { status: 200, body: { items: ITEMS, total: 3, next_cursor: null } };
    if (url.startsWith('/api/bindings?ids=')) {
      const ids = decodeURIComponent(url.split('ids=')[1].split('&')[0]).split(',').map(Number);
      // 99: deleted or not visible — never in the answer
      return {
        status: 200,
        body: { items: ITEMS.filter((b) => ids.includes(b.id)), total: 0, next_cursor: null },
      };
    }
    return undefined;
  };
}

function Harness({
  initial = '',
  error,
  readOnly,
}: {
  initial?: string;
  error?: unknown;
  readOnly?: boolean;
}) {
  const [v, setV] = useState(initial);
  return (
    <>
      <BindingListField
        param={P}
        label="SQL Server instances"
        value={v}
        onChange={setV}
        error={error}
        readOnly={readOnly}
      />
      <output data-testid="value">{v}</output>
    </>
  );
}
const mount = (props: Parameters<typeof Harness>[0] = {}) =>
  render(
    <DashWrap>
      <Harness {...props} />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S7] binding_list pure', () => {
  it('ids from the form text: unique positive integers in order', () => {
    expect(bindingIdsOf('61\n62\n61\n\n-3\nx\n0\n63')).toEqual([61, 62, 63]);
    expect(bindingIdsOf(undefined)).toEqual([]);
    expect(bindingIdsText([61, 62])).toBe('61\n62');
  });

  it('params body sends the ids (always, [] clears); more than max_items blocks', () => {
    expect(paramsBody([P], { sql_instances: '61\n62' })).toEqual({ sql_instances: [61, 62] });
    expect(paramsBody([P], { sql_instances: '' })).toEqual({ sql_instances: [] });
    expect(paramErrors([P], { sql_instances: '61\n62\n63' })).toEqual({ sql_instances: 'items' });
    expect(paramErrors([P], { sql_instances: '61' })).toEqual({});
  });

  it("the server's 422 per entry and for the list", () => {
    const e = new ApiError(422, 'validation_error', 'v', [
      {
        loc: ['body', 'params', 'sql_instances', 1],
        msg: 'binding 99 is not a mssql_instance binding',
      },
      { loc: ['body', 'params', 'sql_instances'], msg: 'too many' },
      { loc: ['body', 'params', 'other', 0], msg: 'x' },
    ]);
    expect(serverBindingListErrors(e, 'sql_instances')).toEqual({
      items: { 1: 'binding 99 is not a mssql_instance binding' },
      list: 'too many',
    });
  });
});

describe('[infra-S7] BindingListField', () => {
  it('picks from GET /api/bindings?template=, labels held ids, removes; the cap with its reason', async () => {
    const calls = mockFetch(routes());
    mount();
    const f = await screen.findByTestId('blist');
    expect(within(f).getByTestId('blist-empty')).toBeInTheDocument();
    const picker = (await within(f).findByTestId('blist-picker')) as HTMLSelectElement;
    await waitFor(() => expect(picker.options.length).toBe(4));
    expect(calls.some((c) => c.url.startsWith('/api/bindings?template=mssql_instance'))).toBe(true);
    fireEvent.change(picker, { target: { value: '61' } });
    fireEvent.change(await within(f).findByTestId('blist-picker'), { target: { value: '62' } });
    expect(screen.getByTestId('value')).toHaveTextContent('61 62');
    await waitFor(() =>
      expect(within(f).getAllByTestId('blist-item')[1]).toHaveTextContent('SQL2 / SQL Server'),
    );
    expect(within(f).getAllByTestId('blist-item')[1]).toHaveTextContent('paused');
    expect(within(f).getByTestId('blist-count')).toHaveTextContent('(2 / 2)');
    // at the cap: no picker, the template's limit said
    expect(within(f).queryByTestId('blist-picker')).toBeNull();
    expect(within(f).getByTestId('blist-cap')).toHaveTextContent(
      'At most 2: the limit set by the template.',
    );
    fireEvent.click(within(f).getByRole('button', { name: 'Remove SQL1 / SQL Server' }));
    expect(screen.getByTestId('value')).toHaveTextContent('62');
    expect(await within(f).findByTestId('blist-picker')).toBeInTheDocument();
  });

  it('a held id no longer visible is said (never named); the 422 is on its entry', async () => {
    mockFetch(routes());
    const e = new ApiError(422, 'validation_error', 'v', [
      {
        loc: ['body', 'params', 'sql_instances', 1],
        msg: 'binding 99 is not a mssql_instance binding',
      },
    ]);
    mount({ initial: '61\n99', error: e });
    const items = await screen.findAllByTestId('blist-item');
    await waitFor(() => expect(items[0]).toHaveTextContent('SQL1 / SQL Server'));
    expect(items[1]).toHaveTextContent('Template link #99');
    expect(within(items[1]).getByTestId('blist-item-error')).toHaveTextContent(
      'binding 99 is not a mssql_instance binding',
    );
  });

  it('read-only: no picker, no remove', async () => {
    mockFetch(routes());
    mount({ initial: '61', readOnly: true });
    const i = await screen.findByTestId('blist-item');
    await waitFor(() => expect(i).toHaveTextContent('SQL1 / SQL Server'));
    expect(screen.queryByTestId('blist-remove')).toBeNull();
    expect(screen.queryByTestId('blist-add')).toBeNull();
  });

  // [1.11 stage D] an area is no switch any more: its template is never "off" (the area flag of an
  // older answer reading false changes nothing)
  it("the target template's area flag false: still available, no feature-off note", async () => {
    mockFetch(routes(false));
    mount();
    expect(await screen.findByTestId('blist-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('blist-feature-off')).toBeNull();
  });

  // [1.11 F] a template that is not offered (not installed, or its collector switch OFF: the list
  // leaves it out) names the template, not an empty feature; an empty `requires.feature` needs nothing
  it('template not offered: says so by name; an empty feature needs nothing', async () => {
    const base = routes();
    mockFetch((m: string, url: string) =>
      url.startsWith('/api/device-templates') ? { status: 200, body: { items: [] } } : base(m, url),
    );
    mount();
    expect(await screen.findByTestId('blist-feature-off')).toHaveTextContent(
      'the service template “mssql_instance” is not offered here',
    );
  });

  it('an empty requires.feature: available', async () => {
    const base = routes();
    mockFetch((m: string, url: string) =>
      url.startsWith('/api/device-templates')
        ? {
            status: 200,
            body: {
              items: [
                { id: 'mssql_instance', name: 'SQL Server', schema: 2, requires: { feature: '' } },
              ],
            },
          }
        : base(m, url),
    );
    mount();
    expect(await screen.findByTestId('blist-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('blist-feature-off')).toBeNull();
  });

  it('Hebrew', async () => {
    mockFetch(routes(true, 'he'));
    mount();
    await waitFor(() => expect(i18n.language).toBe('he'));
    expect(await screen.findByTestId('blist-empty')).toHaveTextContent('לא נבחר דבר.');
  });
});
