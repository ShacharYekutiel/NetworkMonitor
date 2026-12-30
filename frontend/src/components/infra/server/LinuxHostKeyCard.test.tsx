// [1.11 stage E] The pinned SSH host key on the device page for the Linux collector: nothing (and no
// request) while the collector is OFF or config backup is ON (its Config tab has the card); with the
// collector ON a changed key is shown with "Accept the new key", which posts the presented fingerprint.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../../../i18n';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { adminUser, mockFetch } from '../../../test/v13';
import type { Device } from '../../../api/types';
import { LinuxHostKeyCard } from './LinuxHostKeyCard';

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const HK = {
  algorithm: 'ssh-ed25519',
  fingerprint: 'SHA256:old',
  state: 'changed',
  pinned_at: '2026-12-01T00:00:00Z',
  presented_algorithm: 'ssh-ed25519',
  presented_fingerprint: 'SHA256:new',
  changed_at: '2026-12-30T00:00:00Z',
  accepted_by: null,
};

function setup(features: Record<string, boolean>) {
  return mockFetch((m: string, url: string) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: 'en' } } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: 'en', features } };
    if (url === '/api/devices/8/ssh-host-key') return { status: 200, body: { host_key: HK } };
    if (url === '/api/devices/8/config/host-key/accept' && m === 'POST')
      return { status: 200, body: { ...HK, state: 'pinned', fingerprint: 'SHA256:new' } };
    return undefined;
  });
}
function wrap() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <AuthProvider>
            <LinuxHostKeyCard device={{ id: 8, name: 'linux-1' } as unknown as Device} />
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

describe('[1.11 stage E] LinuxHostKeyCard', () => {
  it('OFF: nothing shown and the key is never asked for', async () => {
    const calls = setup({ server_collectors: false, linux_ssh: false });
    wrap();
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    expect(screen.queryByTestId('linux-host-key')).toBeNull();
    expect(calls.some((c) => c.url.includes('ssh-host-key'))).toBe(false);
  });

  it('config backup ON: its Config tab has the card, so nothing here', async () => {
    const calls = setup({ server_collectors: true, linux_ssh: true, config_backup: true });
    wrap();
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    expect(screen.queryByTestId('linux-host-key')).toBeNull();
  });

  it('Linux ON: a changed key with "Accept" posting the presented fingerprint', async () => {
    const calls = setup({ server_collectors: true, linux_ssh: true });
    wrap();
    expect(await screen.findByTestId('linux-host-key')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(i18n.t('hostKey.changedTextLinux'));
    fireEvent.click(await screen.findByRole('button', { name: i18n.t('hostKey.accept') }));
    await waitFor(() =>
      expect(calls.find((c) => c.url.endsWith('/host-key/accept'))?.body).toEqual({
        fingerprint: 'SHA256:new',
      }),
    );
  });
});
