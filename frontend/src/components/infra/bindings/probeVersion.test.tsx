// [infra-S6] QA8 (100d271) item 3: "Re-check version" on a binding of the bindings tab —
// POST /api/bindings/{id}/probe-version (api.md § [infra-F0], admin, `200 Binding`) — then a short
// result toast (the version found and its status word, or "not detected"); a failure said with its
// reason; admins only; en + he.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Binding } from '../../../api/infra';
import { adminUser, mockFetch } from '../../../test/v13';
import { DashWrap, viewerUser } from '../../../test/dash';
import { BindingsTab } from './BindingsTab';

const binding = (extra: Partial<Binding> = {}): Binding =>
  ({
    id: 31,
    device_id: 7,
    template_id: 'mssql_instance',
    template_name: { en: 'SQL Server', he: 'SQL Server' },
    template_version: 3,
    template_source: 'builtin',
    instance_key: '',
    params: {},
    state: 'active',
    feature_on: true,
    detected_version: '16.0',
    detected_facts: null,
    detected_at: '2026-11-30T10:00:00Z',
    version_status: 'supported',
    queries: [],
    upgrade_available: null,
    view_ids: [],
    dashboard_ids: [],
    sensor_count: 4,
    set_count: 0,
    created_at: '2026-11-01T00:00:00Z',
    support: null,
    ...extra,
  }) as unknown as Binding;

function setup(
  o: { viewer?: boolean; lang?: 'en' | 'he'; probe?: { status: number; body?: unknown } } = {},
) {
  return mockFetch((m, url) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: { user: { ...(o.viewer ? viewerUser : adminUser), language: o.lang ?? 'en' } },
      };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: o.lang ?? 'en', features: { infra_applications: true } },
      };
    if (url === '/api/devices/7/bindings') return { status: 200, body: { items: [binding()] } };
    if (m === 'POST' && url === '/api/bindings/31/probe-version')
      return (
        o.probe ?? {
          status: 200,
          body: binding({ detected_version: '16.0.4135.4', version_status: 'supported' }),
        }
      );
    return undefined;
  });
}
const show = () =>
  render(
    <DashWrap>
      <BindingsTab deviceId={7} />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S6] QA8 re-check version', () => {
  it('admin: POST probe-version, then the version and its status in a toast', async () => {
    const calls = setup();
    show();
    const row = await screen.findByTestId('binding-row');
    fireEvent.click(await within(row).findByTestId('probe-version'));
    await waitFor(() =>
      expect(
        calls.some((c) => c.method === 'POST' && c.url === '/api/bindings/31/probe-version'),
      ).toBe(true),
    );
    expect(
      await screen.findByText('Version re-checked: 16.0.4135.4 (Vendor-supported).'),
    ).toBeInTheDocument();
  });

  it('nothing detected: said; a failure: the reason', async () => {
    setup({
      probe: { status: 200, body: binding({ detected_version: null, version_status: 'unknown' }) },
    });
    show();
    fireEvent.click(await screen.findByTestId('probe-version'));
    expect(await screen.findByText('Version re-checked: not detected.')).toBeInTheDocument();
  });

  it('a failure: the reason in an error toast', async () => {
    setup({
      probe: {
        status: 409,
        body: { error: { code: 'feature_disabled', message: 'The feature is off', details: null } },
      },
    });
    show();
    fireEvent.click(await screen.findByTestId('probe-version'));
    expect(await screen.findByText(/^The version could not be re-checked: /)).toBeInTheDocument();
  });

  it('viewer: no button', async () => {
    setup({ viewer: true });
    show();
    await screen.findByTestId('binding-row');
    expect(screen.queryByTestId('probe-version')).toBeNull();
  });

  it('Hebrew', async () => {
    setup({ lang: 'he' });
    show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const b = await screen.findByTestId('probe-version');
    expect(b).toHaveTextContent('בדיקת גרסה מחדש');
    fireEvent.click(b);
    expect(await screen.findByText(/^הגרסה נבדקה מחדש: 16\.0\.4135\.4/)).toBeInTheDocument();
  });
});
