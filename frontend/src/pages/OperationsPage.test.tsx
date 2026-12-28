// [ops] History page: list, filters to the query, detail with "details of N of M", not found.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router';
import i18n from '../i18n';
import { ToastProvider } from '../components/toast';
import { mockFetch } from '../test/v13';
import { mkOp } from '../test/opsFixtures';
import { formatDateTime } from '../lib/format';
import { OPERATION_KINDS } from '../api/operations';
import en from '../i18n/locales/en.json';
import he from '../i18n/locales/he.json';
import { kindNameKey, OperationsPage, rangeInvalid } from './OperationsPage';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const ops = [
  mkOp(12, 'sensors.bulk_delete', {
    state: 'partial',
    counters: { deleted: 4210, gone: 0 },
    failures_total: 4210,
    failures_stored: 1000,
    params: { sensors: 8420 },
  }),
  mkOp(11, 'discovery.scan', {
    state: 'running',
    progress: { done: 120, total: 254, unit: 'hosts' },
    target: { type: 'discovery_profile', id: 3, name: 'HQ' },
    finished_at: null,
    dismissed: true,
  }),
];

function mount(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/operations" element={<OperationsPage />} />
            <Route path="/operations/:id" element={<OperationsPage />} />
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

function routes() {
  return mockFetch((m, url) => {
    if (m === 'GET' && url.startsWith('/api/operations/history'))
      return { status: 200, body: { items: ops, total: 2, page: 1, page_size: 50 } };
    if (m === 'GET' && url.startsWith('/api/operations/12/failures'))
      return {
        status: 200,
        body: {
          items: [
            {
              seq: 1,
              item: { type: 'sensor', id: 7, name: 'Gi1/0/3' },
              code: 'batch_failed',
              message: 'OperationalError',
            },
          ],
          total: 1000,
          page: 1,
          page_size: 100,
        },
      };
    if (m === 'GET' && url === '/api/operations/12') return { status: 200, body: ops[0] };
    return undefined;
  });
}

describe('[ops] history page', () => {
  it('every kind has a plain name in en and he', () => {
    const get = (o: unknown, k: string) =>
      k.split('.').reduce<unknown>((x, p) => (x as Record<string, unknown>)?.[p], o);
    for (const k of OPERATION_KINDS) {
      expect(get(en, kindNameKey(k)), k).toBeTypeOf('string');
      expect(get(he, kindNameKey(k)), k).toBeTypeOf('string');
    }
  });

  it('rangeInvalid', () => {
    expect(rangeInvalid('2026-12-02T00:00:00Z', '2026-12-01T00:00:00Z')).toBe(true);
    expect(rangeInvalid('2026-12-01T00:00:00Z', null)).toBe(false);
  });

  it('lists every own operation (dismissed too) and sends the filters', async () => {
    const calls = routes();
    mount('/operations');
    const rows = await screen.findAllByTestId('ops-row');
    expect(rows).toHaveLength(2);
    expect(rows[1].textContent).toContain('Cleared');
    expect(calls[0].url).toContain('dismissed=include');
    fireEvent.click(
      within(screen.getByTestId('ops-filter-state')).getByLabelText('Finished with problems'),
    );
    fireEvent.click(within(screen.getByTestId('ops-filter-dismissed')).getByText('Hide'));
    await waitFor(() =>
      expect(
        calls.some((c) => c.url.includes('state=partial') && c.url.includes('dismissed=exclude')),
      ).toBe(true),
    );
  });

  it('/operations/:id: the detail with the failures and "details of N of M"', async () => {
    routes();
    mount('/operations/12');
    const d = await screen.findByTestId('ops-detail');
    const f = await within(d).findByTestId('ops-failures');
    expect(f.textContent).toContain('Details of 1,000 of 4,210 failures are kept.');
    expect((await within(f).findAllByTestId('ops-failure'))[0].textContent).toContain('Gi1/0/3');
  });

  it('/operations/:id: parameter values in words (en + he), names as they are', async () => {
    const apply = mkOp(13, 'template.apply', {
      params: {
        template_id: 'hpe_comware',
        template_name: 'Comware 7',
        interfaces: 'all',
        remove: 0,
      },
      target: { type: 'device', id: 4, name: 'core-sw' },
    });
    mockFetch((m, url) => {
      if (m === 'GET' && url.startsWith('/api/operations/history'))
        return { status: 200, body: { items: [apply], total: 1, page: 1, page_size: 50 } };
      if (m === 'GET' && url === '/api/operations/13') return { status: 200, body: apply };
      if (m === 'GET' && url === '/api/device-templates')
        return {
          status: 200,
          body: {
            items: [
              {
                id: 'hpe_comware',
                name: { en: 'HPE Comware switch', he: 'מתג HPE Comware' },
                priority: 1,
              },
            ],
          },
        };
      return undefined;
    });
    mount('/operations/13');
    const d = await screen.findByTestId('ops-detail');
    await waitFor(() => expect(d.textContent).toContain('HPE Comware switch'));
    expect(d.textContent).toContain('InterfacesAll');
    expect(d.textContent).toContain('Comware 7');
    expect(d.textContent).not.toContain('hpe_comware');
    expect(d.textContent).not.toMatch(/Interfaces\s*all/);
    await act(async () => {
      await i18n.changeLanguage('he');
    });
    expect(d.textContent).toContain('מתג HPE Comware');
    expect(d.textContent).toContain('ממשקיםהכול');
    await act(async () => {
      await i18n.changeLanguage('en');
    });
  });

  it('an unknown (or foreign) id says so', async () => {
    mockFetch((_m, url) =>
      url.startsWith('/api/operations/history')
        ? { status: 200, body: { items: [], total: 0, page: 1, page_size: 50 } }
        : undefined,
    );
    mount('/operations/99');
    expect(await screen.findByTestId('ops-detail-missing')).toBeTruthy();
    expect(await screen.findByTestId('ops-empty')).toBeTruthy();
  });
});

describe('[ops] 1.9.1 § 6: export file availability in the history list and detail', () => {
  const until = new Date(Date.now() + 23 * 3_600_000).toISOString();
  const exp = [
    mkOp(31, 'export.audit_csv', {
      file: {
        name: 'audit.csv',
        media_type: 'text/csv',
        size: 2048,
        state: 'ready',
        expires_at: until,
      },
    }),
    mkOp(30, 'export.audit_csv', {
      file: {
        name: 'old.csv',
        media_type: 'text/csv',
        size: 10,
        state: 'expired',
        expires_at: null,
      },
    }),
  ];
  function expRoutes() {
    return mockFetch((m, url) => {
      if (m === 'GET' && url.startsWith('/api/operations/history'))
        return { status: 200, body: { items: exp, total: 2, page: 1, page_size: 50 } };
      if (m === 'GET' && url === '/api/operations/31') return { status: 200, body: exp[0] };
      if (m === 'GET' && url === '/api/operations/30') return { status: 200, body: exp[1] };
      if (m === 'GET' && url.includes('/failures'))
        return { status: 200, body: { items: [], total: 0, page: 1, page_size: 100 } };
      return undefined;
    });
  }

  it.each(['en', 'he'] as const)('list rows and the detail (%s)', async (lang) => {
    await i18n.changeLanguage(lang);
    try {
      expRoutes();
      mount('/operations');
      const rows = await screen.findAllByTestId('ops-row');
      const ready = within(rows[0]).getByTestId('op-file-until');
      expect(ready).toHaveTextContent(lang === 'en' ? 'Available until' : 'זמין עד');
      expect(ready).toHaveTextContent(formatDateTime(until));
      expect(within(rows[1]).getByTestId('op-file-state')).toHaveTextContent(
        lang === 'en' ? 'File expired' : 'פג תוקף הקובץ',
      );
    } finally {
      await i18n.changeLanguage('en');
    }
  });

  it('detail: ready shows the download and its date; expired has no download', async () => {
    expRoutes();
    const r = mount('/operations/31');
    const d = await screen.findByTestId('ops-detail');
    expect(await within(d).findByTestId('op-download')).toBeInTheDocument();
    expect(within(d).getByTestId('op-file-until')).toHaveTextContent('Available until');
    r.unmount();
    mount('/operations/30');
    const d2 = await screen.findByTestId('ops-detail');
    expect(await within(d2).findByTestId('op-file-state')).toHaveTextContent('File expired');
    expect(within(d2).queryByTestId('op-download')).toBeNull();
  });
});
