// [1.11 F] The upgrade report page (design-1.11 §3.7 "one admin event + a page"), contract-mocked:
// the summary, one table per non-empty part, devices linked, reasons in words, en / he; "no report"
// on 404; the upgrade events link an admin to the page (a viewer gets no link).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../i18n';
import { AuthProvider } from '../hooks/auth';
import { adminUser, mockFetch } from '../test/v13';
import type { NmEvent } from '../api/types';
import type { UpgradeReport } from '../api/upgradeReport';
import { UpgradeEventLink, useEventMessage } from '../components/EventList';
import { UpgradeReportPage } from './UpgradeReportPage';

const part = <T,>(items: T[]) => ({ count: items.length, items });
const REPORT: UpgradeReport = {
  version: '1.11',
  created_at: '2026-12-30T10:00:00Z',
  event_id: 9,
  links_created: {
    ...part([
      {
        link_id: 1,
        schema: 1,
        device_id: 5,
        device_name: 'sim-printer',
        template_id: 'printer',
        sensors: 5,
      },
    ]),
    device_templates: 1,
    service_templates: 0,
  },
  standalone: part([
    {
      sensor_id: 12,
      name: 'Old disk',
      device_id: 6,
      device_name: 'core-sw',
      schema: 1,
      reason: 'template_missing',
    },
  ]),
  paused_links: part([
    {
      link_id: 3,
      device_id: 7,
      device_name: 'fs-01',
      template_id: 'netapp',
      reason: 'feature_off:infra_storage',
    },
  ]),
  protection_exceptions: part([]),
  discovery: { rules: 1, objects: 2, sync_not_mapped: part([]) },
  device_kinds: { ambiguous: part([]) },
  area_holds: part([]),
  cmdlets_accepted: part([]),
};

function wrap(node: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AuthProvider>{node}</AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function routes(report: { status: number; body: unknown }, role = 'admin', language = 'en') {
  mockFetch((_m, url) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, role, language } } };
    if (url === '/api/upgrade-report') return report;
    return undefined;
  });
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[1.11 F] upgrade report page', () => {
  it('the summary and a table per non-empty part (en)', async () => {
    routes({ status: 200, body: REPORT });
    wrap(<UpgradeReportPage />);
    expect(await screen.findByTestId('upgrade-sum-links')).toHaveTextContent(
      '1 (1 device templates, 0 service templates)',
    );
    const links = screen.getByTestId('upgrade-links');
    expect(within(links).getByRole('link', { name: 'sim-printer' })).toHaveAttribute(
      'href',
      '/devices/5',
    );
    expect(within(links).getByText('printer')).toBeInTheDocument();
    const st = screen.getByTestId('upgrade-standalone');
    expect(within(st).getByRole('link', { name: 'Old disk' })).toHaveAttribute(
      'href',
      '/sensors/12',
    );
    expect(within(st).getByText('The template is no longer installed')).toBeInTheDocument();
    expect(
      within(screen.getByTestId('upgrade-paused')).getByText(
        'Its area was off in 1.10 (infra_storage)',
      ),
    ).toBeInTheDocument();
    // empty parts: counted in the summary, no table
    expect(screen.queryByTestId('upgrade-kinds')).toBeNull();
    expect(screen.queryByTestId('upgrade-exceptions')).toBeNull();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Upgrade report (1.11)');
  });

  it('Hebrew', async () => {
    await i18n.changeLanguage('he');
    routes({ status: 200, body: REPORT }, 'admin', 'he');
    wrap(<UpgradeReportPage />);
    expect(await screen.findByTestId('upgrade-sum-links')).toHaveTextContent(
      '1 (1 תבניות התקן, 0 תבניות שירות)',
    );
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('דוח שדרוג (1.11)');
    expect(
      within(screen.getByTestId('upgrade-standalone')).getByText('התבנית כבר לא מותקנת'),
    ).toBeInTheDocument();
  });

  it('no report (404): a plain note, no error', async () => {
    routes({ status: 404, body: { error: { code: 'not_found', message: 'nf', details: null } } });
    wrap(<UpgradeReportPage />);
    expect(
      await screen.findByText(/No upgrade report: this installation was not upgraded from 1.10/),
    ).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

const EV = {
  id: 9,
  time: '2026-12-30T10:00:00Z',
  kind: 'system',
  device_id: null,
  sensor_id: null,
  old_status: null,
  new_status: null,
  message:
    'Upgrade to 1.11: 1 template links (1 device templates, 0 service templates), 0 template sensors stay standalone, 0 links paused. Nothing was started or stopped. Admins: see the upgrade report.',
  message_code: {
    code: 'upgrade_links',
    params: {
      version: '1.11',
      total: 1,
      device_templates: 1,
      service_templates: 0,
      standalone: 0,
      paused: 0,
    },
  },
} as unknown as NmEvent;

function EventRow({ ev }: { ev: NmEvent }) {
  const message = useEventMessage();
  return (
    <p data-testid="ev">
      {message(ev)}
      <UpgradeEventLink ev={ev} />
    </p>
  );
}

describe('[1.11 F] the upgrade events', () => {
  it('shown in Hebrew from their code, with a link to the report for an admin', async () => {
    await i18n.changeLanguage('he');
    routes({ status: 200, body: REPORT }, 'admin', 'he');
    wrap(<EventRow ev={EV} />);
    const link = await screen.findByTestId('upgrade-event-link');
    expect(link).toHaveAttribute('href', '/upgrade-report');
    expect(link).toHaveTextContent('לפתיחת דוח השדרוג');
    expect(screen.getByTestId('ev')).toHaveTextContent('שדרוג לגרסה 1.11: 1 קישורי תבניות');
  });

  it('a viewer sees the text but no link; another event gets no link', async () => {
    routes({ status: 200, body: REPORT }, 'viewer');
    wrap(
      <>
        <EventRow ev={EV} />
        <EventRow ev={{ ...EV, id: 10, kind: 'status_change' } as unknown as NmEvent} />
      </>,
    );
    expect((await screen.findAllByTestId('ev'))[0]).toHaveTextContent(
      'Upgrade to 1.11: 1 template links',
    );
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByTestId('upgrade-event-link')).toBeNull();
  });
});
