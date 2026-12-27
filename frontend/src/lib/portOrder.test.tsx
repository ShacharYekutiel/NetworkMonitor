// [1.10 fix] Natural port-name order: the shared comparator and the three lists that use it
// (port list, "Add sensor" interface picker, apply-template interface list).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../i18n';
import type { ApplyInterface, Device, DeviceTemplate, SnmpInterface } from '../api/types';
import { comparePortNames, sortByPortName } from './portOrder';
import { mkPort } from './portFixtures';
import { authRoutes, mockFetch, Wrap } from '../test/v13';
import { PortList } from '../components/ports/PortList';
import { AddSensorModal } from '../components/SensorForms';
import { ApplyTemplateModal } from '../components/Templates';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const names = (xs: { name?: string | null }[]) => xs.map((x) => x.name);
const it_ = (if_index: number, name: string, descr = name) => ({ if_index, name, descr });

describe('comparePortNames', () => {
  it('stack member / module / port, numeric (not text, not ifIndex)', () => {
    const shuffled = [
      it_(101, '2/2/1'),
      it_(1, '1/1/1'),
      it_(97, '1/2/1'),
      it_(49, '2/1/1'),
      it_(48, '1/1/48'),
      it_(10, '1/1/10'),
      it_(2, '1/1/2'),
      it_(105, '1/3/1'),
      it_(96, '2/1/48'),
    ];
    expect(names(sortByPortName(shuffled))).toEqual([
      '1/1/1',
      '1/1/2',
      '1/1/10',
      '1/1/48',
      '1/2/1',
      '1/3/1',
      '2/1/1',
      '2/1/48',
      '2/2/1',
    ]);
  });

  it('prefixed names sort by their slot path first (Gi / Te of one member stay together)', () => {
    const xs = [
      it_(60, 'Te2/1/1'),
      it_(1, 'Gi1/0/1'),
      it_(53, 'Te1/1/1'),
      it_(10, 'Gi1/0/10'),
      it_(54, 'TwentyFiveGigE1/1/2'),
      it_(30, 'Gi2/0/1'),
      it_(70, 'Fo1/2/1'),
    ];
    expect(names(sortByPortName(xs))).toEqual([
      'Gi1/0/1',
      'Gi1/0/10',
      'Te1/1/1',
      'TwentyFiveGigE1/1/2',
      'Fo1/2/1',
      'Gi2/0/1',
      'Te2/1/1',
    ]);
  });

  it('names without slot: ethernet1/1, 2/14, letters, plain numbers and logical interfaces', () => {
    const xs = [
      it_(9, 'Vlan10'),
      it_(8, 'Vlan2'),
      it_(7, 'lag1'),
      it_(6, 'ethernet1/10'),
      it_(5, 'ethernet1/2'),
      it_(4, '2/14'),
      it_(3, '1/A2'),
      it_(2, '10'),
      it_(1, '9'),
      it_(11, 'Gi1/0/1.100'),
      it_(10, 'Gi1/0/1'),
      it_(12, 'Gi1/0/2'),
    ];
    expect(names(sortByPortName(xs))).toEqual([
      'Gi1/0/1',
      'Gi1/0/1.100',
      'Gi1/0/2',
      '1/A2',
      'ethernet1/2',
      'ethernet1/10',
      '2/14',
      '9',
      '10',
      'lag1',
      'Vlan2',
      'Vlan10',
    ]);
  });

  it('ifDescr when ifName is empty; ifIndex breaks ties; input left untouched', () => {
    const xs = [it_(3, '', 'eth1'), it_(2, 'eth0'), it_(5, 'dup'), it_(4, 'dup')];
    const copy = [...xs];
    expect(sortByPortName(xs).map((x) => x.if_index)).toEqual([4, 5, 2, 3]);
    expect(xs).toEqual(copy);
    expect(comparePortNames(it_(4, 'dup'), it_(5, 'dup'))).toBeLessThan(0);
    expect(comparePortNames(it_(1, '1/1/2'), it_(1, '1/1/2'))).toBe(0);
  });
});

// A stacked switch with extra modules, in the ifIndex order such a device reports after the
// modules were added: the API order (ifIndex) is not the name order.
const STACK: [number, string][] = [
  [1, '1/1/1'],
  [2, '1/1/2'],
  [49, '2/1/1'],
  [50, '2/1/2'],
  [97, '1/2/1'],
  [101, '2/2/1'],
  [105, '1/3/1'],
];
const NAME_ORDER = ['1/1/1', '1/1/2', '1/2/1', '1/3/1', '2/1/1', '2/1/2', '2/2/1'];

describe('lists sorted by port name', () => {
  it('port list', () => {
    render(
      <Wrap>
        <PortList
          ports={STACK.map(([i, n]) => mkPort(i, n))}
          selected={null}
          onSelect={() => undefined}
        />
      </Wrap>,
    );
    const rows = within(screen.getByTestId('port-list')).getAllByRole('row').slice(1);
    expect(rows.map((r) => r.querySelector('bdi')?.textContent)).toEqual(NAME_ORDER);
  });

  it('"Add sensor" SNMP interface picker', async () => {
    const items: SnmpInterface[] = STACK.map(([i, n]) => ({
      if_index: i,
      name: n,
      descr: n,
      alias: '',
      type: 6,
      speed_bps: 1e9,
      admin_status: 'up',
      oper_status: 'up',
      mac: null,
      existing_sensor_id: null,
    }));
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
                type: 'ping',
                requires_snmp: false,
                primary_channel: 'rtt_ms',
                config_fields: [],
                channels: [],
              },
              {
                type: 'snmp_interface',
                requires_snmp: true,
                primary_channel: 'in_bps',
                config_fields: [],
                channels: [],
              },
            ],
          },
        };
      if (url.startsWith('/api/devices/7/snmp/interfaces')) return { status: 200, body: { items } };
      if (method === 'GET')
        return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
      return undefined;
    });
    render(
      <Wrap>
        <AddSensorModal
          open
          onClose={() => undefined}
          device={
            {
              id: 7,
              name: 'sw',
              host: '10.0.0.7',
              group_id: 1,
              effective_snmp_source: 'device',
            } as Device
          }
        />
      </Wrap>,
    );
    const dlg = await screen.findByRole('dialog');
    const type = await within(dlg).findByLabelText(/^Type/);
    fireEvent.change(type, { target: { value: 'snmp_interface' } });
    await waitFor(() => expect(within(dlg).getAllByRole('row').length).toBe(STACK.length + 1));
    const rows = within(dlg).getAllByRole('row').slice(1);
    expect(rows.map((r) => r.querySelector('.font-medium')?.textContent)).toEqual(NAME_ORDER);
  });

  it('apply-template interface list', async () => {
    const tpl: DeviceTemplate = {
      id: 'sw',
      name: { en: 'sw', he: 'sw' },
      description: { en: 'sw', he: 'sw' },
      requires_snmp: true,
      priority: 10,
      match: [],
      entries: [
        {
          kind: 'snmp_interfaces',
          oper_up_only: true,
          exclude_if_types: [],
          include_name_regex: null,
          exclude_name_regex: null,
          max: 64,
          channels: [],
        },
      ],
    };
    const items: ApplyInterface[] = STACK.map(([i, n]) => ({
      if_index: i,
      name: n,
      alias: '',
      oper_status: 'up',
      speed_bps: 1e9,
      kind: 'physical',
      important: false,
      reasons: [],
      has_sensor: false,
      sensor_id: null,
    }));
    mockFetch((method, url) => {
      if (url.startsWith('/api/device-templates')) return { status: 200, body: { items: [tpl] } };
      if (url.startsWith('/api/devices/7/apply-template/interfaces'))
        return { status: 200, body: { items, inventory: 'ok' } };
      if (method === 'GET') return { status: 200, body: { items: [] } };
      return undefined;
    });
    render(
      <Wrap>
        <ApplyTemplateModal
          open
          onClose={() => undefined}
          device={{ id: 7, name: 'sw', effective_snmp_source: 'device' } as unknown as Device}
          initialTemplate="sw"
        />
      </Wrap>,
    );
    const section = await screen.findByTestId('apply-ports');
    fireEvent.click(within(section).getByLabelText('Choose ports'));
    await screen.findByTestId('apply-ports-list');
    const rows = screen.getAllByTestId('apply-port-row');
    expect(rows.map((r) => STACK.find(([, n]) => r.textContent?.includes(n))?.[1])).toEqual(
      NAME_ORDER,
    );
  });
});
