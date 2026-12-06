// Stale-closure race: the run dialog resets "send to recipients" and the period in an effect when
// it opens for a report. "Run now" pressed right away must not use the previous opening's choices
// (it could email a report the operator did not ask to send).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../i18n';
import type { Report } from '../api/types3';
import { useState } from 'react';
import { clickWhenReady, RaceProbe, settle, stubFetch } from '../test/mutationRace';
import { Wrap } from '../test/v13';
import { RunModal } from './ReportsPage';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const report = (id: number, name: string) =>
  ({ id, name, schedule: 'daily', sections: [] }) as unknown as Report;

describe('report run dialog', () => {
  it('Run now right after opening for another report does not send it', async () => {
    const calls = stubFetch((method, url) => {
      if (method === 'POST' && /^\/api\/reports\/\d+\/run$/.test(url))
        return { status: 202, body: { id: 77 } };
      return undefined;
    });
    function Page() {
      const [r, setR] = useState<Report | null>(report(1, 'Weekly A'));
      return (
        <>
          <button type="button" onClick={() => setR(report(2, 'Daily B'))}>
            open-b
          </button>
          <RunModal report={r} onClose={() => setR(null)} />
        </>
      );
    }
    render(
      <Wrap>
        <RaceProbe>
          <Page />
        </RaceProbe>
      </Wrap>,
    );
    const send = () =>
      screen.queryByRole('checkbox', {
        name: i18n.t('reports.sendToRecipients'),
      }) as HTMLInputElement | null;
    // first opening: the operator ticks "send", then cancels
    fireEvent.click(send()!);
    expect(send()!.checked).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.cancel') }));
    await settle();
    const runNow = () => screen.queryByRole('button', { name: i18n.t('reports.runNow') });
    const clicked = clickWhenReady(
      () => send()?.checked === false && !!screen.queryByText(/Daily B/),
      runNow,
    );
    // the operator opens the dialog for another report (a click, as on the page)
    screen.getByRole('button', { name: 'open-b' }).click();
    await clicked;
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    const post = calls.find((c) => c.method === 'POST')!;
    expect(post.url).toBe('/api/reports/2/run');
    expect((post.body as { send: boolean }).send).toBe(false);
  });
});
