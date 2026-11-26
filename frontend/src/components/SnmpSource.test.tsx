// [1.7.0] The device page's SNMP source line after the 1.6.0 merge: the noise package's group link and
// built-in-default warning, with the connection profiles' origin (profile / manual) and SNMP version.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n, { setLanguage } from '../i18n';
import type { CredentialOrigin, Device, Sensor } from '../api/types';
import { SnmpSourceLine } from './SnmpSource';

const counts = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
const TREE = {
  groups: [
    {
      id: 7,
      name: 'Site',
      parent_id: null,
      status: 'up',
      status_counts: counts,
      children: [],
      devices: [],
    },
  ],
};
const TYPES = [
  { type: 'ping', requires_snmp: false },
  { type: 'snmp_system', requires_snmp: true },
];

beforeEach(async () => {
  setLanguage('en', false);
  await i18n.changeLanguage('en');
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      const body = url.startsWith('/api/tree') ? TREE : { items: TYPES };
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }),
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
});

const origin = (o: Partial<CredentialOrigin>): CredentialOrigin => ({
  source: 'self',
  group_id: null,
  group_name: null,
  mode: null,
  profile_id: null,
  profile_name: null,
  ...o,
});

function device(
  source: Device['effective_snmp_source'],
  eff: CredentialOrigin,
  groupId: number | null = null,
): Device {
  return {
    id: 1,
    snmp_credentials: null,
    effective_snmp_source: source,
    effective_snmp_group_id: groupId,
    effective_snmp: eff,
  } as unknown as Device;
}

function show(
  d: Device,
  sensors: Pick<Sensor, 'type'>[] = [],
  version: 'v2c' | 'v3' | null = null,
) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <SnmpSourceLine device={d} sensors={sensors as Sensor[]} version={version} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return screen.getByTestId('snmp-source');
}

describe('[1.7.0] SNMP source line: group link, profile origin, version', () => {
  it('inherited through a group profile: link to the group, the profile name and the version', async () => {
    const el = show(
      device(
        'group',
        origin({
          source: 'group',
          group_id: 7,
          group_name: 'Site',
          mode: 'profile',
          profile_id: 3,
          profile_name: 'Core',
        }),
        7,
      ),
      [],
      'v3',
    );
    expect(el).toHaveTextContent('SNMP: Inherited from group Site · profile Core (v3)');
    expect(screen.getByTestId('snmp-source-group')).toHaveAttribute('href', '/groups/7');
    expect(screen.getByTestId('snmp-source-group')).toHaveTextContent(/^Site$/);
  });

  it("inherited from a group's manual credentials", () => {
    const el = show(
      device(
        'group',
        origin({ source: 'group', group_id: 7, group_name: 'Site', mode: 'manual' }),
        7,
      ),
      [],
      'v2c',
    );
    expect(el).toHaveTextContent('SNMP: Inherited from group Site · manual (v2c)');
  });

  it('own profile and own manual credentials use the origin text', () => {
    const el = show(
      device('device', origin({ mode: 'profile', profile_id: 3, profile_name: 'Core' })),
      [],
      'v2c',
    );
    expect(el).toHaveTextContent('SNMP: Profile Core (v2c)');
    expect(screen.queryByTestId('snmp-source-group')).toBeNull();
  });

  it('the built-in default with SNMP sensors still warns', async () => {
    show(device('default', origin({ source: 'default' })), [{ type: 'snmp_system' }]);
    await waitFor(() => expect(screen.getByTestId('snmp-source')).toHaveAttribute('role', 'note'));
    expect(screen.getByTestId('snmp-source')).toHaveTextContent(i18n.t('snmp.defaultWarning'));
  });

  it('the built-in default without SNMP sensors is a plain line', async () => {
    const el = show(device('default', origin({ source: 'default' })), [{ type: 'ping' }]);
    expect(el).toHaveTextContent('SNMP: Built-in default (v2c, public)');
    expect(el).not.toHaveAttribute('role');
  });
});
