// [1.8.1] Marking a port important creates its interface sensor (toast + link); removing the
// mark asks first (dialog built from the server's preview); the Settings switch.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import type { Port, Settings } from '../../api/types';
import { mkPort } from '../../lib/portFixtures';
import type { PortSensorEffect } from '../../lib/portSensor';
import { authRoutes, mockFetch, Wrap, type Call } from '../../test/v13';
import { ImportantPortsCard } from '../settings/NoiseSettings';
import { ImportanceChooser, SensorDeleteConfirm } from './ImportanceChooser';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const NONE: PortSensorEffect = {
  auto_sensor: true,
  dry_run: false,
  sensor_created: null,
  impact_raised: [],
  sensor_deleted: [],
  sensor_kept: [],
};
const URL = '/api/devices/7/ports/3/importance';

function mount(port: Port, effects: { put?: PortSensorEffect; preview?: PortSensorEffect }) {
  const calls = mockFetch((method, url, body) => {
    const a = authRoutes(method, url);
    if (a) return a;
    if (method === 'POST' && url.startsWith(`${URL}/preview`))
      return { status: 200, body: { ...NONE, dry_run: true, ...effects.preview } };
    if (method === 'PUT' && url.startsWith(URL))
      return {
        status: 200,
        body: {
          ...port,
          importance_override: (body as { important: boolean | null }).important,
          sensor_effect: effects.put ?? NONE,
        },
      };
    return undefined;
  });
  const r = render(
    <Wrap auth>
      <ImportanceChooser deviceId={7} port={port} />
    </Wrap>,
  );
  return Object.assign(calls, { r });
}

const sent = (calls: Call[], m: string) =>
  calls.filter((c) => c.method === m && c.url.startsWith(URL));

describe('[1.8.1] port importance: automatic interface sensor', () => {
  it('marking important: toast "Sensor created" and a link to the new sensor, no dialog', async () => {
    const port = mkPort(3, 'GE1/0/3', { importance_override: null, important: false });
    const calls = mount(port, {
      put: {
        ...NONE,
        sensor_created: {
          sensor_id: 42,
          name: 'GE1/0/3',
          impact: 'critical',
          template_id: 'hpe_comware',
          device_template: true,
        },
      },
    });
    fireEvent.click(await screen.findByRole('radio', { name: 'Important' }));
    expect(await screen.findByText('Sensor created for GE1/0/3')).toBeInTheDocument();
    // [1.8.1] the toast carries an action to the new sensor
    expect(screen.getByTestId('toast-action')).toHaveTextContent('Open sensor');
    expect(sent(calls, 'POST')).toEqual([]); // marking never needs the preview
    expect(sent(calls, 'PUT')[0].body).toEqual({ important: true });
    // the refreshed port (marked): the card links the new sensor
    calls.r.rerender(
      <Wrap auth>
        <ImportanceChooser deviceId={7} port={{ ...port, importance_override: true }} />
      </Wrap>,
    );
    const line = await screen.findByTestId('port-sensor-created');
    expect(within(line).getByRole('link', { name: 'GE1/0/3' })).toHaveAttribute(
      'href',
      '/sensors/42',
    );
  });

  it('removing the mark: the dialog says the sensor and its history go; cancel keeps all', async () => {
    const port = mkPort(3, 'GE1/0/3', { importance_override: true, important: true });
    const gone = { ...NONE, sensor_deleted: [{ sensor_id: 42, name: 'GE1/0/3' }] };
    const calls = mount(port, { preview: gone, put: gone });
    fireEvent.click(await screen.findByRole('radio', { name: 'Not important' }));
    const msg = await screen.findByTestId('port-sensor-confirm');
    expect(msg).toHaveTextContent(
      'This deletes the sensor “GE1/0/3” of port GE1/0/3 together with all its history. This cannot be undone.',
    );
    expect(sent(calls, 'POST')[0].body).toEqual({ important: false });
    expect(sent(calls, 'PUT')).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByTestId('port-sensor-confirm')).toBeNull());
    expect(sent(calls, 'PUT')).toEqual([]);
    // again, and confirm
    fireEvent.click(screen.getByRole('radio', { name: 'Not important' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete sensor and save' }));
    expect(await screen.findByText('The sensor of GE1/0/3 was deleted')).toBeInTheDocument();
    expect(sent(calls, 'PUT').map((c) => c.body)).toEqual([{ important: false }]);
  });

  it('back to automatic: no dialog when the sensor stays; the dialog says why when it goes', async () => {
    const port = mkPort(3, 'GE1/0/3', { importance_override: true, important: true });
    const calls = mount(port, {
      preview: { ...NONE, sensor_kept: [{ sensor_id: 42, name: 'GE1/0/3' }] },
    });
    fireEvent.click(await screen.findByRole('radio', { name: 'Automatic' }));
    await waitFor(() =>
      expect(sent(calls, 'PUT').map((c) => c.body)).toEqual([{ important: null }]),
    );
    expect(screen.queryByTestId('port-sensor-confirm')).toBeNull();
  });

  it('the dialog: back to automatic and several sensors', () => {
    render(
      <Wrap>
        <SensorDeleteConfirm
          port="GE1/0/3"
          target={null}
          effect={{
            ...NONE,
            sensor_deleted: [
              { sensor_id: 1, name: 'GE1/0/3' },
              { sensor_id: 2, name: 'GE1/0/3 (old)' },
            ],
          }}
          onConfirm={() => undefined}
          onClose={() => undefined}
        />
      </Wrap>,
    );
    expect(screen.getByTestId('port-sensor-confirm')).toHaveTextContent(
      'This deletes 2 sensors of port GE1/0/3 together with all their history. This cannot be undone. By the settings, this port is not important without the mark.',
    );
    const list = screen.getByTestId('port-sensor-confirm-list');
    expect(
      within(list)
        .getAllByRole('listitem')
        .map((x) => x.textContent),
    ).toEqual(['GE1/0/3', 'GE1/0/3 (old)']);
    expect(screen.getByRole('button', { name: 'Delete sensors and save' })).toBeInTheDocument();
  });

  it('switch OFF on the server: the preview deletes nothing, so no dialog (1.8.0)', async () => {
    const port = mkPort(3, 'GE1/0/3', { importance_override: true, important: true });
    const off = { ...NONE, auto_sensor: false };
    const calls = mount(port, { preview: off, put: off });
    fireEvent.click(await screen.findByRole('radio', { name: 'Not important' }));
    expect(await screen.findByText('Port importance saved')).toBeInTheDocument();
    expect(sent(calls, 'PUT').map((c) => c.body)).toEqual([{ important: false }]);
  });
});

describe('[1.8.1] Settings › Important ports: the switch', () => {
  function card(settings: Partial<Settings> & Record<string, unknown>) {
    const calls = mockFetch(() => ({ status: 200, body: {} }));
    render(
      <Wrap>
        <ImportantPortsCard settings={settings as Settings} />
      </Wrap>,
    );
    return calls;
  }
  const base = {
    important_port_criteria: ['uplink', 'lag', 'trunk', 'irf'],
    important_port_description_pattern: '',
  } as Partial<Settings>;

  it('shows the server value with its help text and saves it', async () => {
    const calls = card({ ...base, important_port_auto_sensor: true });
    const box = within(screen.getByTestId('important-auto-sensor')).getByRole('checkbox');
    expect(box).toBeChecked();
    expect(screen.getByTestId('important-auto-sensor')).toHaveTextContent(
      'Removing the mark deletes that sensor and its history',
    );
    fireEvent.click(box);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.length).toBe(1));
    // [1.9] only the changed key
    expect(calls[0].body).toEqual({ important_port_auto_sensor: false });
  });

  it('a server without the key: no switch, nothing extra sent', () => {
    card(base);
    expect(screen.queryByTestId('important-auto-sensor')).toBeNull();
  });

  it('every new string exists in Hebrew', () => {
    const he = i18n.getFixedT('he');
    for (const k of [
      'importantPorts.autoSensor',
      'importantPorts.autoSensorHint',
      'portSensor.created',
      'portSensor.createdLine',
      'portSensor.raised',
      'portSensor.confirmOne',
      'portSensor.confirmMany',
      'portSensor.confirmAuto',
    ])
      expect(he(k)).not.toBe(k);
    expect(he('portSensor.deleted', { port: 'GE1' })).toBe('החיישן של הפורט GE1 נמחק');
    expect(he('portSensor.confirmButtonMany')).toBe('למחוק את החיישנים ולשמור');
  });
});
