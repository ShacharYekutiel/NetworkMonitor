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
  cloud_connections: [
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
  cloud_accounts: [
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
              cloud_connections: [],
              cloud_accounts: [],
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

  it('[1.11 stage G] SNMP and SSH rows with the credential in effect by name', async () => {
    const body: ConnectionHealth = {
      ...DATA,
      snmp: [
        {
          device_id: 11,
          device_name: 'core-sw-1',
          host: '10.0.0.1',
          health: 'ok',
          sensors: 3,
          last_check_at: '2026-12-10T09:59:00Z',
          up_since: '2026-12-09T09:00:00Z',
          error: null,
          credential: { kind: 'profile', name: 'Core v2c', group_name: null },
        },
        {
          device_id: 12,
          device_name: 'edge-rtr',
          host: '10.0.0.2',
          health: 'failing',
          sensors: 1,
          last_check_at: '2026-12-10T09:59:00Z',
          up_since: null,
          error: 'No SNMP response (timeout)',
          credential: { kind: 'group', name: null, group_name: 'Branches' },
        },
        {
          device_id: 13,
          device_name: 'ap-1',
          host: '10.0.0.3',
          health: 'unknown',
          sensors: 1,
          last_check_at: null,
          up_since: null,
          error: null,
          credential: { kind: 'default', name: null, group_name: null },
        },
      ],
      ssh: [
        {
          device_id: 12,
          device_name: 'edge-rtr',
          host: '10.0.0.2',
          health: 'failing',
          last_attempt_at: '2026-12-10T09:00:00Z',
          last_result: 'failed',
          error_code: 'auth_failed',
          error: 'Authentication failed',
          last_success_at: null,
          consecutive_failures: 3,
          credential: { kind: 'device', name: null, group_name: null },
        },
      ],
    };
    mockFetch((_m, url) => (url === '/api/connection-health' ? { status: 200, body } : undefined));
    wrap();
    const sw = await screen.findByTestId('ch-snmp-11');
    expect(within(sw).getByText('OK')).toBeInTheDocument();
    expect(within(sw).getByText('Profile: Core v2c')).toBeInTheDocument();
    expect(within(sw).getByRole('link', { name: 'core-sw-1' })).toHaveAttribute(
      'href',
      '/devices/11',
    );
    const rtr = screen.getByTestId('ch-snmp-12');
    expect(within(rtr).getByText('No SNMP response (timeout)')).toBeInTheDocument();
    expect(within(rtr).getByText('From group Branches')).toBeInTheDocument();
    expect(
      within(screen.getByTestId('ch-snmp-13')).getByText('Built-in default'),
    ).toBeInTheDocument();
    const ssh = screen.getByTestId('ch-ssh-12');
    expect(within(ssh).getByText('Sign-in refused')).toBeInTheDocument();
    expect(within(ssh).getByText('Set on the device')).toBeInTheDocument();
    expect(ssh).toHaveTextContent('Failures in a row: 3');
    expect(screen.getByText('SSH (configuration backup)')).toBeInTheDocument();
  });

  it('[1.11 stage G] he: the SNMP / SSH parts', async () => {
    await i18n.changeLanguage('he');
    const body: ConnectionHealth = {
      ...DATA,
      snmp: [],
      ssh: [
        {
          device_id: 12,
          device_name: 'edge-rtr',
          host: '10.0.0.2',
          health: 'failing',
          last_attempt_at: null,
          last_result: 'failed',
          error_code: 'auth_failed',
          error: null,
          last_success_at: null,
          consecutive_failures: 1,
          credential: { kind: 'none', name: null, group_name: null },
        },
      ],
    };
    mockFetch((_m, url) => (url === '/api/connection-health' ? { status: 200, body } : undefined));
    wrap();
    expect(await screen.findByText('SSH (גיבוי תצורה)')).toBeInTheDocument();
    expect(screen.getByText('ההתחברות נדחתה')).toBeInTheDocument();
    expect(screen.queryByTestId('ch-snmp')).toBeNull();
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
