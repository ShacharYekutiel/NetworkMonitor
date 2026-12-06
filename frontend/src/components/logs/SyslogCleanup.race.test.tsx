// Stale-closure race: the cleanup offer appears when the preview mutation succeeds (outside a
// click). "Delete" pressed right away must delete with that offer's rule, time and count.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { screen, render, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import type { SyslogCleanupPreview, SyslogFilter } from '../../api/types';
import { clickWhenReady, RaceProbe, stubFetch, swappable } from '../../test/mutationRace';
import { Wrap } from '../../test/v13';
import { CleanupDialog } from './SyslogProtectionView';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const rule = { id: 9, name: 'drop-noise', action: 'drop', keep_n: 0 } as unknown as SyslogFilter;
const preview: SyslogCleanupPreview = {
  rule_id: 9,
  action: 'drop',
  keep_n: 0,
  count: 1234,
  until: '2026-12-01T10:00:00Z',
  running: false,
};

describe('syslog cleanup offer', () => {
  it('Delete right after the offer appears deletes for that rule', async () => {
    const calls = stubFetch((method, url) => {
      if (method === 'POST' && url === '/api/syslog-filters/9/cleanup')
        return { status: 202, body: { state: 'running' } };
      return undefined;
    });
    const { Host, swap } = swappable<{ rule: SyslogFilter | null; p: SyslogCleanupPreview | null }>(
      { rule: null, p: null },
    );
    render(
      <Wrap>
        <RaceProbe>
          <Host
            render={(v) => (
              <CleanupDialog rule={v.rule} preview={v.p} onClose={() => {}} onStarted={() => {}} />
            )}
          />
        </RaceProbe>
      </Wrap>,
    );
    const confirm = () => screen.queryByTestId('cleanup-confirm');
    const clicked = clickWhenReady(() => confirm() !== null, confirm);
    swap({ rule, p: preview });
    await clicked;
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    const post = calls.find((c) => c.method === 'POST')!;
    expect(post.url).toBe('/api/syslog-filters/9/cleanup');
    expect(post.body).toEqual({ until: preview.until, expected: 1234 });
  });
});
