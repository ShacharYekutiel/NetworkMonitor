// [help] The add / edit sensor forms: every field has its (i) help, the type's config fields included.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n, { setLanguage } from '../i18n';
import type { ConfigField, Sensor, SensorType } from '../api/types';
import { AuthProvider } from '../hooks/auth';
import { authRoutes, mkSensor, mockFetch } from '../test/v13';
import { expectEveryFieldHasHelp, HelpOn } from '../test/help';
import { ToastProvider } from './toast';
import { AddSensorModal, EditSensorModal } from './SensorForms';
import type { Device } from '../api/types';

const f = (key: string, type: ConfigField['type'], extra: Partial<ConfigField> = {}) =>
  ({
    key,
    type,
    required: false,
    default: null,
    min: null,
    max: null,
    options: null,
    ...extra,
  }) as ConfigField;

const FIELDS: Partial<Record<SensorType, ConfigField[]>> = {
  ping: [f('count', 'int'), f('timeout_ms', 'int'), f('packet_size', 'int')],
  http: [
    f('url', 'str', { required: true }),
    f('method', 'enum', { options: ['GET', 'HEAD'] }),
    f('timeout_s', 'int'),
    f('expected_status', 'int_list'),
    f('keyword', 'str_nullable'),
    f('keyword_must_exist', 'bool'),
    f('verify_tls', 'bool'),
    f('follow_redirects', 'bool'),
    f('headers', 'headers'),
  ],
  dns: [
    f('query_name', 'str'),
    f('record_type', 'enum', { options: ['A', 'AAAA'] }),
    f('server', 'str_nullable'),
    f('port', 'int'),
    f('timeout_s', 'int'),
    f('expected', 'str_nullable'),
  ],
  snmp_custom: [
    f('oid', 'str'),
    f('value_type', 'enum', { options: ['gauge', 'counter', 'string', 'enum'] }),
    f('unit', 'str_nullable'),
    f('multiplier', 'float'),
    f('label', 'str_nullable'),
    f('percent_of_oid', 'str_nullable'),
    f('percent_base', 'enum', { options: ['total', 'sum'] }),
    f('expected', 'str_nullable'),
    f('match', 'enum', { options: ['equals', 'contains'] }),
    f('value_map', 'value_map'),
    f('value_map_default', 'enum', { options: ['up', 'warning', 'down'] }),
    f('value_map_ref', 'enum', { options: ['', 'hh3c_error_status'] }),
  ],
  tcp_port: [f('port', 'int'), f('timeout_s', 'int')],
};

let sensor: Sensor;
beforeEach(async () => {
  setLanguage('en', false);
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

function stub(type: SensorType) {
  mockFetch((method, url) => {
    const a = authRoutes(method, url);
    if (a) return a;
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: 'en', features: {} } };
    if (url.startsWith('/api/sensor-types'))
      return {
        status: 200,
        body: {
          items: [
            {
              type,
              requires_snmp: type.startsWith('snmp'),
              primary_channel: 'value',
              config_fields: FIELDS[type],
              channels: [],
            },
          ],
        },
      };
    if (method === 'GET')
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    return undefined;
  });
}

describe('[help] sensor forms', () => {
  for (const type of Object.keys(FIELDS) as SensorType[]) {
    it(`edit a ${type} sensor`, async () => {
      stub(type);
      sensor = mkSensor(3, 'S', { type, config: {} } as Partial<Sensor>);
      render(
        <QueryClientProvider
          client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
        >
          <ToastProvider>
            <MemoryRouter>
              <AuthProvider>
                <HelpOn>
                  <EditSensorModal open onClose={() => undefined} sensor={sensor} />
                </HelpOn>
              </AuthProvider>
            </MemoryRouter>
          </ToastProvider>
        </QueryClientProvider>,
      );
      await waitFor(() => expect(screen.getByRole('button', { name: 'Help: Name' })).toBeTruthy());
      const r = expectEveryFieldHasHelp(screen.getByRole('dialog'));
      expect(r.covered).toBe(r.fields);
      // name, interval, order, 3 impact radios, debounce, flap, polls, min hold + the shown config
      expect(r.fields).toBeGreaterThan(10);
    });
  }

  it('add a sensor (ping): type, name, interval and the config fields', async () => {
    stub('ping');
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>
              <HelpOn>
                <AddSensorModal
                  open
                  onClose={() => undefined}
                  device={{ id: 7, name: 'sw1', host: '10.0.0.7', group_id: 1 } as Device}
                />
              </HelpOn>
            </AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByRole('button', { name: 'Help: Type' })).toBeTruthy());
    expect(expectEveryFieldHasHelp(screen.getByRole('dialog'))).toEqual({ fields: 6, covered: 6 });
  });
});
