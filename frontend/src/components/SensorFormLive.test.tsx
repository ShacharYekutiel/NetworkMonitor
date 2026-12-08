// [1.8.1] An open sensor form (Edit sensor, the sensor's noise quick edit) keeps what the user changed
// when the sensor's data changes in the background (WebSocket: sensor.update patches the cache on
// every check, config.changed refetches it), and its "only what changed" event_noise keys are
// computed against the sensor as it was when the form opened: a value someone else saved meanwhile
// is not sent back with the old value.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { useState } from 'react';
import i18n, { setLanguage } from '../i18n';
import { endpoints, qk } from '../api/endpoints';
import type { Sensor, WsMessage } from '../api/types';
import { AuthProvider } from '../hooks/auth';
import { ThemeProvider } from '../hooks/theme';
import { applyLiveMessage, InvalidationBatcher } from '../lib/liveCache';
import { authRoutes, mkSensor, mockFetch, type Call } from '../test/v13';
import { ToastProvider } from './toast';
import { EditSensorModal } from './SensorForms';
import { SensorNoiseModal } from './noise/NoiseOverride';

const INHERIT = {
  debounce: 'inherit',
  flap: 'inherit',
  debounce_polls: null,
  debounce_min_s: null,
};
const mk = (extra: Partial<Sensor> = {}): Sensor =>
  mkSensor(3, 'Ping', { event_noise: { ...INHERIT }, ...extra } as Partial<Sensor>);

let server: { sensor: Sensor };
let calls: Call[];

beforeEach(async () => {
  setLanguage('en', false);
  await i18n.changeLanguage('en');
  server = { sensor: mk() };
  calls = mockFetch((method, url, body) => {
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
              type: 'ping',
              requires_snmp: false,
              primary_channel: 'value',
              config_fields: [],
              channels: [],
            },
          ],
        },
      };
    if (url === '/api/sensors/3')
      return method === 'GET'
        ? { status: 200, body: server.sensor }
        : { status: 200, body: { ...server.sensor, ...(body as object) } };
    if (method === 'GET')
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    return undefined;
  });
});
afterEach(() => vi.unstubAllGlobals());

/** The sensor page: the forms get the live query data, as SensorPage / WithSensor pass it. */
function SensorPageLike({ form }: { form: 'edit' | 'noise' }) {
  const q = useQuery({ queryKey: qk.sensor(3), queryFn: () => endpoints.sensor(3) });
  const [open, setOpen] = useState(true);
  if (!q.data) return null;
  return form === 'edit' ? (
    <EditSensorModal open={open} onClose={() => setOpen(false)} sensor={q.data} />
  ) : (
    <SensorNoiseModal open={open} onClose={() => setOpen(false)} sensor={q.data} />
  );
}

function renderWith(node: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>{node}</AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
  const batch = new InvalidationBatcher(qc, 0);
  const live = async (msg: WsMessage) => {
    await act(async () => {
      applyLiveMessage(qc, msg, batch);
      batch.flush();
    });
  };
  return { qc, live };
}

const gets = (url: string) => calls.filter((c) => c.method === 'GET' && c.url === url).length;
const patches = (url: string) =>
  calls
    .filter((c) => c.method === 'PATCH' && c.url === url)
    .map((c) => c.body as Record<string, unknown>);

const sensorUpdate = {
  type: 'sensor.update',
  ts: '',
  data: {
    id: 3,
    status: 'down',
    status_message: 'timeout',
    status_changed: true,
    last_check_at: '2026-12-06T10:00:00Z',
    channels: [],
  },
} as unknown as WsMessage;
const sensorChanged = {
  type: 'config.changed',
  ts: '',
  data: { entity: 'sensor', id: 3, action: 'updated' },
} as WsMessage;

describe('edit sensor form: background data updates while the form is open', () => {
  it('sensor.update (cache patch, a new sensor object) keeps the typed name and interval', async () => {
    const { live } = renderWith(<SensorPageLike form="edit" />);
    const dlg = await screen.findByRole('dialog');
    const name = await within(dlg).findByRole('textbox', { name: /^Name/ });
    fireEvent.change(name, { target: { value: 'Ping core' } });
    fireEvent.change(within(dlg).getByRole('spinbutton', { name: /^Interval/ }), {
      target: { value: '120' },
    });
    await live(sensorUpdate);
    expect((within(dlg).getByRole('textbox', { name: /^Name/ }) as HTMLInputElement).value).toBe(
      'Ping core',
    );
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches('/api/sensors/3')).toHaveLength(1));
    const body = patches('/api/sensors/3')[0];
    expect(body.name).toBe('Ping core');
    expect(body.interval_s).toBe(120);
    expect(body).not.toHaveProperty('event_noise');
  });

  it('event_noise changed by someone else (config.changed -> refetch) is not sent back', async () => {
    const { live } = renderWith(<SensorPageLike form="edit" />);
    const dlg = await screen.findByRole('dialog');
    const name = await within(dlg).findByRole('textbox', { name: /^Name/ });
    fireEvent.change(name, { target: { value: 'Ping core' } });
    const before = gets('/api/sensors/3');
    server.sensor = mk({ event_noise: { ...INHERIT, debounce: 'off' } } as Partial<Sensor>);
    await live(sensorChanged);
    await waitFor(() => expect(gets('/api/sensors/3')).toBeGreaterThan(before));
    expect((within(dlg).getByRole('textbox', { name: /^Name/ }) as HTMLInputElement).value).toBe(
      'Ping core',
    );
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches('/api/sensors/3')).toHaveLength(1));
    const body = patches('/api/sensors/3')[0];
    expect(body.name).toBe('Ping core');
    expect(body).not.toHaveProperty('event_noise');
  });
});

describe('sensor noise quick edit: background data updates while the form is open', () => {
  it('keeps the chosen value and sends only it, not the key someone else changed meanwhile', async () => {
    const { live } = renderWith(<SensorPageLike form="noise" />);
    const dlg = await screen.findByRole('dialog');
    fireEvent.change(within(dlg).getByTestId('noise-override-flap'), {
      target: { value: 'off' },
    });
    await live(sensorUpdate);
    const before = gets('/api/sensors/3');
    server.sensor = mk({ event_noise: { ...INHERIT, debounce: 'off' } } as Partial<Sensor>);
    await live(sensorChanged);
    await waitFor(() => expect(gets('/api/sensors/3')).toBeGreaterThan(before));
    expect((within(dlg).getByTestId('noise-override-flap') as HTMLSelectElement).value).toBe('off');
    fireEvent.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches('/api/sensors/3')).toHaveLength(1));
    expect(patches('/api/sensors/3')[0]).toEqual({ event_noise: { flap: 'off' } });
  });
});
