// [ש5] The binding card's sync line per instance set: the "new" / "missing" marks and when the next
// sync runs (from GET /api/bindings/{id}/sets; no other request). A set that never synced and has
// no mark shows no line (the card is as before); a set whose next sync is due says "at the next
// collection".
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../../i18n';
import { mockFetch } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { SetCapNotes } from './SetCapNotes';
import { AuthResolved } from '../testAuth';

const set = (id: number, key: string, extra: object) => ({
  id,
  binding_id: 5,
  set_key: key,
  name: { en: key.toUpperCase(), he: `ק-${key}` },
  max_instances: 500,
  capped: false,
  last_sync_at: null,
  last_sync_result: { capped: 0 },
  next_sync_at: null,
  counts: { present: 3, missing: 0, monitored: 3, ignored: 0, new: 0 },
  ...extra,
});

const inAnHour = () => new Date(Date.now() + 3_600_000).toISOString();

function serve(items: object[]) {
  return mockFetch((_m, url) =>
    url === '/api/bindings/5/sets' ? { status: 200, body: { items } } : undefined,
  );
}

function show() {
  render(
    <DashWrap>
      <SetCapNotes bindingId={5} enabled />
      <AuthResolved />
    </DashWrap>,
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

describe('binding card: instance set sync line', () => {
  it('shows new and missing marks and the next sync; a set never synced with no mark shows nothing', async () => {
    const calls = serve([
      set(1, 'disks', {
        last_sync_at: new Date().toISOString(),
        next_sync_at: inAnHour(),
        counts: { present: 4, missing: 1, monitored: 4, ignored: 0, new: 2 },
      }),
      set(2, 'fans', {}),
    ]);
    show();
    const line = await screen.findByTestId('set-sync');
    expect(line).toHaveAttribute('data-set', 'disks');
    expect(screen.getAllByTestId('set-sync')).toHaveLength(1);
    expect(line).toHaveTextContent('DISKS');
    expect(screen.getByTestId('set-new')).toHaveTextContent('2 new');
    expect(screen.getByTestId('set-missing')).toHaveTextContent('1 missing');
    expect(screen.getByTestId('set-next')).toHaveTextContent('next sync in 1 hour');
    expect(calls.filter((c) => c.url.startsWith('/api/bindings')).map((c) => c.url)).toEqual([
      '/api/bindings/5/sets',
    ]);
  });

  it('a set due now says at the next collection; no marks when the counts are 0', async () => {
    serve([
      set(1, 'disks', {
        last_sync_at: '2026-01-01T00:00:00Z',
        next_sync_at: '2026-01-01T01:00:00Z',
      }),
    ]);
    show();
    expect(await screen.findByTestId('set-next')).toHaveTextContent(
      'next sync at the next collection',
    );
    expect(screen.queryByTestId('set-new')).toBeNull();
    expect(screen.queryByTestId('set-missing')).toBeNull();
  });

  it('Hebrew', async () => {
    await i18n.changeLanguage('he');
    serve([
      set(1, 'disks', {
        last_sync_at: new Date().toISOString(),
        next_sync_at: null,
        counts: { present: 4, missing: 2, monitored: 4, ignored: 0, new: 3 },
      }),
    ]);
    show();
    const line = await screen.findByTestId('set-sync');
    expect(line).toHaveTextContent('ק-disks');
    expect(screen.getByTestId('set-new')).toHaveTextContent('3 חדשים');
    expect(screen.getByTestId('set-missing')).toHaveTextContent('2 חסרים');
    expect(screen.getByTestId('set-next')).toHaveTextContent('הסנכרון הבא באיסוף הבא');
  });
});
