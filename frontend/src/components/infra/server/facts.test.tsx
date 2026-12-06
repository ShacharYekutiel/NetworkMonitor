// [infra-S4] Binding.detected_facts may hold booleans (1547a29, e.g. {"cluster_member": true}):
// the server header never shows "true" / "false"; true → the "Cluster member" label (he / en); an
// absent key = not determined yet (nothing shown); a boolean `product` falls back to the template
// name.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Binding } from '../../../api/infra';
import { adminUser, mockFetch } from '../../../test/v13';
import { DashWrap } from '../../../test/dash';
import { factText, ServerStrips } from './ServerStrips';

const binding = (facts: Binding['detected_facts']): Binding =>
  ({
    id: 5,
    device_id: 21,
    template_id: 'windows_server',
    template_name: { en: 'Windows server', he: 'שרת Windows' },
    template_version: 2,
    template_source: 'builtin',
    instance_key: '',
    params: {},
    state: 'active',
    feature_on: true,
    detected_version: '10.0.20348',
    detected_facts: facts,
    detected_at: null,
    version_status: 'supported',
    queries: [],
    upgrade_available: null,
    sensor_count: 1,
    set_count: 0,
    view_ids: [],
    created_at: '',
    updated_at: '',
  }) as Binding;

function setup(facts: Binding['detected_facts'], lang: 'en' | 'he' = 'en') {
  mockFetch((_m, url) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: lang, features: { infra_servers: true } } };
    if (url.startsWith('/api/devices/21/bindings'))
      return { status: 200, body: { items: [binding(facts)] } };
    if (url.startsWith('/api/devices/21/infra/collection'))
      return { status: 200, body: { items: [] } };
    return undefined;
  });
}
const show = () =>
  render(
    <DashWrap>
      <ServerStrips deviceId={21} kind="server" />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S4] boolean detected facts', () => {
  it('factText: strings as they are, booleans only through yes / no, absent → null', () => {
    const f = { product: 'Windows Server', cluster_member: true };
    expect(factText(f, 'product')).toBe('Windows Server');
    expect(factText(f, 'cluster_member')).toBeNull();
    expect(factText(f, 'cluster_member', (v) => (v ? 'yes' : 'no'))).toBe('yes');
    expect(factText({ cluster_member: false }, 'cluster_member', (v) => (v ? 'yes' : 'no'))).toBe(
      'no',
    );
    expect(factText(f, 'edition')).toBeNull();
    expect(factText(null, 'product')).toBeNull();
  });

  it('true → "Cluster member" (en / he), never "true"', async () => {
    for (const lang of ['en', 'he'] as const) {
      setup({ product: 'Windows Server', cluster_member: true }, lang);
      await i18n.changeLanguage(lang);
      const { unmount } = show();
      const chip = await screen.findByTestId('fact-cluster-member');
      expect(chip).toHaveTextContent(lang === 'en' ? 'Cluster member' : 'חבר באשכול');
      expect(screen.getByTestId('server-header').textContent).not.toMatch(/true|false/);
      unmount();
      vi.unstubAllGlobals();
    }
  });

  it('false or absent: no label; a boolean product falls back to the template name', async () => {
    setup({ product: true as unknown as string, cluster_member: false });
    const { unmount } = show();
    await waitFor(() =>
      expect(screen.getByTestId('server-header')).toHaveTextContent('Windows server'),
    );
    expect(screen.queryByTestId('fact-cluster-member')).toBeNull();
    expect(screen.getByTestId('server-header').textContent).not.toMatch(/true|false/);
    unmount();
    vi.unstubAllGlobals();
    setup({ product: 'Windows Server' });
    show();
    await waitFor(() =>
      expect(screen.getByTestId('server-header')).toHaveTextContent('Windows Server'),
    );
    expect(screen.queryByTestId('fact-cluster-member')).toBeNull();
  });
});
