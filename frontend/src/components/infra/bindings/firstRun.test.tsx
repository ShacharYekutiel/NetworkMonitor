// [infra-S6] f6edc6b: `Binding.first_run` (api.md Binding) on the bindings tab — "waiting" while a new
// binding's first version check and collection are queued behind `infra_first_run_concurrency`,
// "running" while they run, nothing when null or absent (older server); the list is re-read while one
// is set; en + he.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Binding } from '../../../api/infra';
import { adminUser, mockFetch } from '../../../test/v13';
import { DashWrap } from '../../../test/dash';
import { BindingsTab } from './BindingsTab';

const binding = (id: number, extra: Partial<Binding> = {}): Binding =>
  ({
    id,
    device_id: 7,
    template_id: 'exchange_server',
    template_name: { en: 'Exchange server', he: 'שרת Exchange' },
    template_version: 1,
    template_source: 'builtin',
    instance_key: '',
    params: {},
    state: 'active',
    feature_on: true,
    detected_version: null,
    detected_facts: null,
    detected_at: null,
    version_status: null,
    queries: [],
    upgrade_available: null,
    view_ids: [],
    sensor_count: 0,
    set_count: 0,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    support: null,
    ...extra,
  }) as Binding;

function setup(items: () => Binding[], lang: 'en' | 'he' = 'en') {
  return mockFetch((_m, url) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_applications: true } },
      };
    if (url === '/api/devices/7/bindings') return { status: 200, body: { items: items() } };
    return undefined;
  });
}
const show = () =>
  render(
    <DashWrap>
      <BindingsTab deviceId={7} />
    </DashWrap>,
  );
const labels = () =>
  screen.queryAllByTestId('binding-first-run').map((e) => [e.dataset.state, e.textContent?.trim()]);

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S6] Binding.first_run', () => {
  it('en: waiting / running labelled with a glyph; null and absent show nothing', async () => {
    setup(() => [
      binding(1, { first_run: 'waiting' }),
      binding(2, { first_run: 'running' }),
      binding(3, { first_run: null }),
      binding(4),
    ]);
    show();
    await waitFor(() => expect(screen.getAllByTestId('binding-row')).toHaveLength(4));
    expect(labels()).toEqual([
      ['waiting', '○ Waiting for its first collection'],
      ['running', '◐ First version check and collection running'],
    ]);
    const rows = screen.getAllByTestId('binding-row');
    expect(within(rows[2]).queryByTestId('binding-first-run')).toBeNull();
    expect(within(rows[3]).queryByTestId('binding-first-run')).toBeNull();
  });

  it('he: both labels', async () => {
    await i18n.changeLanguage('he');
    setup(() => [binding(1, { first_run: 'waiting' }), binding(2, { first_run: 'running' })], 'he');
    show();
    await waitFor(() => expect(screen.getAllByTestId('binding-first-run')).toHaveLength(2));
    expect(labels()).toEqual([
      ['waiting', '○ ממתין לאיסוף הראשון'],
      ['running', '◐ בדיקת הגרסה והאיסוף הראשון מתבצעים'],
    ]);
  });

  it('re-read while one is set, until its first run is done; then no more polling', async () => {
    let n = 0;
    const calls = setup(() => {
      n += 1;
      return [binding(1, { first_run: n === 1 ? 'waiting' : n === 2 ? 'running' : null })];
    });
    const reads = () => calls.filter((c) => c.url === '/api/devices/7/bindings').length;
    show();
    expect(
      await screen.findByText('Waiting for its first collection', { exact: false }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(
        'First version check and collection running',
        { exact: false },
        { timeout: 7000 },
      ),
    ).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId('binding-first-run')).toBeNull(), {
      timeout: 7000,
    });
    const after = reads();
    await new Promise((r) => setTimeout(r, 5500));
    expect(reads()).toBe(after);
  }, 25_000);
});
