// Stale-closure race: the report dialog copies the report into its form in an effect when it
// opens. "Preview" pressed right away must preview that report, not the previous (empty) form.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../i18n';
import type { Report } from '../api/types3';
import { clickWhenReady, RaceProbe, settle, stubFetch, valueOf } from '../test/mutationRace';
import { authRoutes, Wrap } from '../test/v13';
import { ReportModal } from './ReportsPage';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const report: Report = {
  id: 4,
  name: 'Core weekly',
  enabled: true,
  language: 'en',
  scope_group_ids: [3],
  scope_device_ids: [],
  sections: ['availability'] as Report['sections'],
  schedule: 'weekly',
  weekday: 1,
  month_day: null,
  send_time: '07:00',
  email_to: ['noc@example.com'],
  channel_ids: [],
  next_run_at: null,
  last_run: null,
  created_at: '',
  updated_at: '',
};

describe('report dialog', () => {
  it('Preview right after opening a report previews that report', async () => {
    const calls = stubFetch((method, url) => {
      if (method === 'POST' && url === '/api/reports/preview')
        return { status: 202, body: { id: 90 } };
      if (url.startsWith('/api/notification-channels') || url.startsWith('/api/channels'))
        return { status: 200, body: { items: [] } };
      return authRoutes(method, url);
    });
    function Page() {
      const [r, setR] = useState<Report | undefined>(undefined);
      return (
        <>
          <button type="button" onClick={() => setR(report)}>
            edit
          </button>
          <ReportModal open={r !== undefined} report={r ?? null} onClose={() => setR(undefined)} />
        </>
      );
    }
    render(
      <Wrap auth>
        <RaceProbe>
          <Page />
        </RaceProbe>
      </Wrap>,
    );
    await settle();
    const name = () => screen.queryByDisplayValue('Core weekly');
    const preview = () => screen.queryByRole('button', { name: i18n.t('reports.preview') });
    const clicked = clickWhenReady(() => valueOf(name()) === 'Core weekly', preview);
    screen.getByRole('button', { name: 'edit' }).click();
    await clicked;
    await waitFor(() => expect(calls.some((c) => c.url === '/api/reports/preview')).toBe(true));
    const body = calls.find((c) => c.url === '/api/reports/preview')!.body as {
      report: { name: string; scope_group_ids: number[] };
    };
    expect(body.report.name).toBe('Core weekly');
    expect(body.report.scope_group_ids).toEqual([3]);
  });
});
