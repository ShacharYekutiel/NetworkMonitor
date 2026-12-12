// [idea-S4] Connection health, contract-mocked: the summary, each part with its health, the
// certificate's expiry, the credential named by its profile or "manual", paused credentials, the
// menu entry only while `connection_health` is ON; he / en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../i18n';
import { mockFetch } from '../test/v13';
import { stubViewport } from '../test/dash';
import { menuSections } from '../lib/menu';
import type { ConnectionHealth } from '../api/connHealth';
import { ConnectionHealthPage } from './ConnectionHealthPage';

const DATA: ConnectionHealth = {
  generated_at: '2026-12-10T10:00:00Z',
  summary: { ok: 1, failing: 2, paused: 1, disabled: 0, unknown: 0 },
  aws_connections: [
    {
      id: 1,
      name: 'main',
      auth_mode: 'roles_anywhere',
      region: 'eu-west-1',
      health: 'failing',
      last_test: { ok: false, at: '2026-12-10T09:00:00Z', error_code: 'ExpiredToken' },
      certificate: {
        subject: 'CN=netmon',
        not_after: '2026-12-20T00:00:00Z',
        days_left: 9.6,
        expiring: true,
      },
      password_expires_at: null,
    },
  ],
  aws_accounts: [
    {
      id: 5,
      account_id: '111122223333',
      name: 'Prod',
      health: 'ok',
      last_refresh: '2026-12-10T09:30:00Z',
      error_code: null,
      last_test: null,
    },
  ],
  infra: [
    {
      device_id: 7,
      device_name: 'srv2',
      host: 'srv2.example.test',
      source: 'winrm',
      health: 'failing',
      state: 'failed',
      last_success_at: null,
      last_attempt_at: '2026-12-10T09:50:00Z',
      error_step: 'auth',
      error_class: 'auth',
      error: 'Access is denied',
      auth_failures: 2,
      backoff_until: null,
      credential: { kind: 'profile', name: 'svc-win' },
      password_expires_at: null,
    },
    {
      device_id: 8,
      device_name: 'vc01',
      host: 'vc01.example.test',
      source: 'vsphere',
      health: 'paused',
      state: 'backoff',
      last_success_at: '2026-12-09T09:50:00Z',
      last_attempt_at: '2026-12-10T09:50:00Z',
      error_step: null,
      error_class: 'auth',
      error: 'InvalidLogin',
      auth_failures: 5,
      backoff_until: '2026-12-10T11:00:00Z',
      credential: { kind: 'manual', name: null },
      password_expires_at: null,
    },
  ],
  paused_credentials: [
    {
      credential: { kind: 'profile', name: 'svc-win', profile_kind: 'winrm' },
      paused_until: '2026-12-10T11:00:00Z',
      since: '2026-12-10T09:00:00Z',
      failed_targets: 3,
    },
  ],
};

function wrap() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ConnectionHealthPage />
      </MemoryRouter>
    </QueryClientProvider>,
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

describe('[idea-S4] connection health page', () => {
  it('every part with its health, the certificate and the credential', async () => {
    mockFetch((_m, url) =>
      url === '/api/connection-health' ? { status: 200, body: DATA } : undefined,
    );
    wrap();
    const summary = await screen.findByTestId('ch-summary');
    expect(summary.textContent).toContain('Failing: 2');
    const aws = screen.getByTestId('ch-aws-1');
    expect(within(aws).getByText('Failing')).toBeInTheDocument();
    expect(within(aws).getByText('ExpiredToken')).toBeInTheDocument();
    expect(within(aws).getByTestId('ch-cert')).toHaveTextContent('expires in 9 days');
    expect(within(aws).getByTestId('ch-cert').className).toContain('text-status-down');
    expect(within(screen.getByTestId('ch-account-5')).getByText('OK')).toBeInTheDocument();
    const win = screen.getByTestId('ch-infra-7-winrm');
    expect(within(win).getByText('svc-win')).toBeInTheDocument();
    expect(within(win).getByText('2 failed sign-ins')).toBeInTheDocument();
    expect(within(win).getByText('Access is denied')).toBeInTheDocument();
    expect(within(win).getByRole('link', { name: 'srv2' })).toHaveAttribute('href', '/devices/7');
    expect(within(win).getByTestId('ch-pw-expiry')).toHaveTextContent('Unknown');
    const vc = screen.getByTestId('ch-infra-8-vsphere');
    expect(within(vc).getByText('Paused')).toBeInTheDocument();
    expect(within(vc).getByText('manual')).toBeInTheDocument();
    expect(within(vc).getByText('vCenter / ESXi')).toBeInTheDocument();
    expect(screen.getByTestId('ch-paused')).toHaveTextContent('svc-win');
  });

  it('nothing configured: an empty note, no tables', async () => {
    mockFetch((_m, url) =>
      url === '/api/connection-health'
        ? {
            status: 200,
            body: {
              ...DATA,
              aws_connections: [],
              aws_accounts: [],
              infra: [],
              paused_credentials: [],
            },
          }
        : undefined,
    );
    wrap();
    expect(await screen.findByText('Nothing to show yet.')).toBeInTheDocument();
    expect(screen.queryByRole('table')).toBeNull();
  });

  it('he', async () => {
    await i18n.changeLanguage('he');
    mockFetch((_m, url) =>
      url === '/api/connection-health' ? { status: 200, body: DATA } : undefined,
    );
    wrap();
    expect(await screen.findByText('חיבורי AWS')).toBeInTheDocument();
    expect(screen.getAllByText('בריאות החיבורים').length).toBeGreaterThan(0);
  });

  it('the menu entry only while an infra area or the AWS inventory is ON (no toggle of its own)', () => {
    const keys = (on: boolean) =>
      menuSections({ isAdmin: false, features: {}, connHealth: on }).flatMap((s) =>
        s.items.map((i) => i.key),
      );
    expect(keys(false)).not.toContain('connHealth');
    expect(keys(true)).toContain('connHealth');
  });
});
