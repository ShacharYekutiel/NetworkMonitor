// [idea-S5] Device page › Keep templates in sync, contract-mocked: hidden for a device without a device
// template that has tables (the page as before); the preview lists what would be added / paused and
// writes nothing; turning on sends the unticked rows as `ignored`; the "new" and "no longer present"
// marks with their actions; he / en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../../i18n';
import { ToastProvider } from '../toast';
import { mockFetch, type Call } from '../../test/v13';
import { stubViewport } from '../../test/dash';
import type { SyncPreview, TemplateSyncItem } from '../../api/templateSync';
import { TemplateSyncCard } from './TemplateSyncCard';

const ITEM: TemplateSyncItem = {
  template_id: 'dell_idrac',
  name: 'Dell iDRAC',
  syncable: true,
  enabled: false,
  last_sync_at: null,
  last_result: null,
  ignored: 0,
  new: [],
  missing: [],
};
const PREVIEW: SyncPreview = {
  device_id: 7,
  template_id: 'dell_idrac',
  present: 3,
  new: [
    { name: 'PSU 3', key: ['snmp_custom', '1.3.6.1.4.1.674.1.3', null] },
    { name: 'PSU 4', key: ['snmp_custom', '1.3.6.1.4.1.674.1.4', null] },
  ],
  capped: [],
  missing: [{ sensor_id: 12, name: 'PSU 2' }],
  back: [],
  failed_entries: [],
  partial_entries: [],
  truncated_tables: [],
};

function wrap() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <TemplateSyncCard deviceId={7} />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[idea-S5] keep templates in sync', () => {
  it.each([
    ['no template with tables', [{ ...ITEM, syncable: false }]],
    ['no template at all', []],
  ])('hidden: %s', async (_n, items) => {
    const calls = mockFetch((_m, url) =>
      url === '/api/devices/7/template-sync' ? { status: 200, body: { items } } : undefined,
    );
    const v = wrap();
    await waitFor(() => expect(calls.length).toBeGreaterThan(0));
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByTestId('template-sync')).toBeNull();
    expect(v.container.textContent).toBe('');
  });

  it('preview writes nothing; turning on sends the unticked rows as ignored', async () => {
    const calls: Call[] = mockFetch((m, url) => {
      if (url === '/api/devices/7/template-sync') return { status: 200, body: { items: [ITEM] } };
      if (m === 'POST' && url.endsWith('/preview')) return { status: 200, body: PREVIEW };
      if (m === 'PUT') return { status: 200, body: { template_id: 'dell_idrac', enabled: true } };
      return undefined;
    });
    wrap();
    fireEvent.click(await screen.findByTestId('tsync-preview-btn'));
    const dlg = await screen.findByTestId('tsync-preview');
    expect(await within(dlg).findByText('Adds 2 sensors:')).toBeInTheDocument();
    expect(within(dlg).getByText('PSU 2')).toBeInTheDocument();
    expect(calls.some((c) => c.method === 'PUT')).toBe(false);
    fireEvent.click(within(dlg).getByRole('checkbox', { name: 'PSU 4' }));
    fireEvent.click(screen.getByTestId('tsync-turn-on'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const put = calls.find((c) => c.method === 'PUT')!;
    expect(put.url).toBe('/api/devices/7/template-sync/dell_idrac');
    expect(put.body).toEqual({ enabled: true, ignored: [PREVIEW.new[1].key] });
  });

  it('the marks and their actions', async () => {
    const on: TemplateSyncItem = {
      ...ITEM,
      enabled: true,
      last_sync_at: '2026-12-10T10:00:00Z',
      last_result: { added: 1, missing: 1 },
      new: [{ sensor_id: 30, name: 'PSU 3' }],
      missing: [{ sensor_id: 12, name: 'PSU 2' }],
    };
    const calls = mockFetch((m, url) => {
      if (url === '/api/devices/7/template-sync') return { status: 200, body: { items: [on] } };
      if (m === 'POST' && url.endsWith('/acknowledge'))
        return { status: 200, body: { acknowledged: 1 } };
      return undefined;
    });
    wrap();
    const fresh = await screen.findByTestId('tsync-new');
    expect(within(fresh).getByRole('link', { name: 'PSU 3' })).toHaveAttribute(
      'href',
      '/sensors/30',
    );
    expect(screen.getByTestId('tsync-missing')).toHaveTextContent('PSU 2');
    expect(screen.getByTestId('tsync-missing')).toHaveTextContent('not deleted');
    fireEvent.click(within(fresh).getByRole('button', { name: 'Mark as seen' }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith('/acknowledge'))).toBe(true));
  });

  it.each([
    ['en', 'failed; it runs again later', 'did not answer SNMP'],
    ['he', 'נכשל; הוא ירוץ שוב מאוחר יותר', 'לא ענה ב-SNMP'],
  ])(
    '[1.10.0] a sync the device did not answer is shown as failed, not "0 added" (%s)',
    async (lang, failed, cause) => {
      await i18n.changeLanguage(lang);
      const bad: TemplateSyncItem = {
        ...ITEM,
        enabled: true,
        last_sync_at: new Date(Date.now() - 2000).toISOString(),
        last_result: {
          error: 'no_answer',
          failed_entries: ['1.3.6.1.4.1.674.10892.5.4.600.12.1.5'],
        },
      };
      mockFetch((_m, url) =>
        url === '/api/devices/7/template-sync'
          ? { status: 200, body: { items: [bad] } }
          : undefined,
      );
      wrap();
      const line = await screen.findByTestId('tsync-last-error');
      expect(line).toHaveTextContent(failed);
      expect(line).toHaveTextContent(cause);
      expect(screen.getByTestId('template-sync').textContent).not.toMatch(/0 added|0 נוספו/);
    },
  );

  it('he', async () => {
    await i18n.changeLanguage('he');
    mockFetch((_m, url) =>
      url === '/api/devices/7/template-sync' ? { status: 200, body: { items: [ITEM] } } : undefined,
    );
    wrap();
    expect(await screen.findByText('סנכרון תבניות')).toBeInTheDocument();
  });
});

describe('[1.11 H7] a row of a paused link (no longer included)', () => {
  it.each([
    ['en', 'No longer included: paused and kept'],
    ['he', 'כבר לא נכללת: מושהית ונשמרת'],
  ])('%s: says paused, never "In sync"; no run or preview', async (lang, text) => {
    await i18n.changeLanguage(lang);
    const row: TemplateSyncItem = {
      ...ITEM,
      enabled: true,
      included_by: 'qa_box',
      included: false,
      paused: true,
    };
    mockFetch((_m, url) =>
      url === '/api/devices/7/template-sync' ? { status: 200, body: { items: [row] } } : undefined,
    );
    wrap();
    const r = await screen.findByTestId('tsync-row-dell_idrac');
    expect(within(r).getByTestId('tsync-paused')).toHaveTextContent(text);
    expect(r).not.toHaveTextContent(i18n.t('infra.tsync.on'));
    expect(within(r).queryByText(i18n.t('infra.tsync.runNow'))).toBeNull();
    expect(within(r).queryByTestId('tsync-preview-btn')).toBeNull();
  });
});
