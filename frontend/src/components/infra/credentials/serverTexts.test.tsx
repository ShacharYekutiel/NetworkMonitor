// [infra-F0] IT-X26: collection status reads `error_l10n` / `credential_l10n` (api.md "Server-written
// texts"); null or a missing key (older server) → the plain field; names stay isolated in RTL.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../../../i18n';
import { serverText } from '../../../i18n/infra';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { adminUser, mockFetch } from '../../../test/v13';
import type { CollectionState } from '../../../api/infra';
import { CollectionStatus } from './CollectionStatus';

const failed = (extra: Partial<CollectionState> = {}): CollectionState => ({
  device_id: 3,
  source: 'http',
  state: 'failed',
  last_success_at: null,
  last_attempt_at: '2026-12-02T21:28:26Z',
  error_step: 'query',
  error_class: 'protocol',
  error: 'ConnectError: All connection attempts failed',
  backoff_until: null,
  credential: 'manual (group Racks A)',
  error_l10n: { en: 'Could not connect to the device', he: 'לא ניתן היה להתחבר להתקן' },
  credential_l10n: { en: 'manual (group Racks A)', he: 'ידני (קבוצה Racks A)' },
  ...extra,
});

function show(state: CollectionState | Record<string, unknown>, lang: 'en' | 'he') {
  mockFetch((_m, url) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_applications: true } },
      };
    if (url === '/api/devices/3/infra/collection') return { status: 200, body: { items: [state] } };
    return undefined;
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <AuthProvider>
            <CollectionStatus deviceId={3} />
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-F0] IT-X26 server-written texts', () => {
  it('serverText: the language wins; null / missing / empty → the plain field', () => {
    const v = { en: 'E', he: 'ע' };
    expect(serverText('plain', v, 'he')).toBe('ע');
    expect(serverText('plain', v, 'en')).toBe('E');
    expect(serverText('plain', v, 'en-GB')).toBe('E');
    expect(serverText('plain', null, 'he')).toBe('plain');
    expect(serverText('plain', undefined, 'he')).toBe('plain');
    expect(serverText('plain', { en: 'E', he: '' }, 'he')).toBe('plain');
    expect(serverText(null, null, 'he')).toBe('');
  });

  it('English: the en texts', async () => {
    show(failed(), 'en');
    const c = await screen.findByTestId('collection');
    expect(c.textContent).toContain('Could not connect to the device');
    expect(c.textContent).not.toContain('ConnectError');
    expect(c.textContent).toContain('manual (group Racks A)');
  });

  it('Hebrew: the he texts; the credential name isolated (bdi dir=auto)', async () => {
    await i18n.changeLanguage('he');
    show(failed(), 'he');
    const c = await screen.findByTestId('collection');
    expect(c.textContent).toContain('לא ניתן היה להתחבר להתקן');
    const cred = Array.from(c.querySelectorAll('bdi')).find((b) =>
      b.textContent?.includes('ידני'),
    )!;
    expect(cred.textContent).toBe('ידני (קבוצה Racks A)');
    expect(cred.getAttribute('dir')).toBe('auto');
  });

  it('null (a target’s own message) and an older server without the keys → the plain fields', async () => {
    await i18n.changeLanguage('he');
    const { unmount } = show(failed({ error_l10n: null, credential_l10n: null }), 'he');
    let c = await screen.findByTestId('collection');
    expect(c.textContent).toContain('ConnectError: All connection attempts failed');
    expect(c.textContent).toContain('manual (group Racks A)');
    unmount();
    vi.unstubAllGlobals();
    const old: Record<string, unknown> = { ...failed() };
    delete old.error_l10n;
    delete old.credential_l10n;
    show(old, 'he');
    c = await screen.findByTestId('collection');
    expect(c.textContent).toContain('ConnectError: All connection attempts failed');
  });
});
