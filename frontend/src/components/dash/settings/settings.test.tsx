// [dash-D1] D1-F8: widget settings forms and the pickers editor — every type configurable without
// typing ids; messages from reason codes.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { mkWidget } from '../../../test/dashFixtures';
import type { DashVariable, DashWidget } from '../../../api/dashboards';
import { newWidget } from '../palette/defaults';
import { WidgetSettings } from './WidgetSettings';
import { checkVariables, VariablesEditor, widgetsUsing } from './VariablesEditor';

const TREE = {
  groups: [
    {
      id: 1,
      name: 'HQ',
      parent_id: null,
      status: 'up',
      children: [{ id: 2, name: 'Lab', parent_id: 1, status: 'up', children: [], devices: [] }],
      devices: [
        {
          id: 7,
          name: 'core-sw1',
          sensors: [
            { id: 812, name: 'Latency' },
            { id: 813, name: 'Traffic' },
          ],
        },
        { id: 8, name: 'edge-fw', sensors: [{ id: 900, name: 'CPU' }] },
      ],
    },
  ],
};

beforeEach(async () => {
  await i18n.changeLanguage('en');
  mockFetch(
    dashRoutes({}, (_m, url) => {
      if (url.startsWith('/api/tree')) return { status: 200, body: TREE };
      if (url === '/api/sensors/813')
        return {
          status: 200,
          body: {
            id: 813,
            channels: [
              { key: 'in_bps', unit: 'bit/s' },
              { key: 'out_bps', unit: 'bit/s' },
            ],
          },
        };
      if (url.startsWith('/api/sensor-types'))
        return {
          status: 200,
          body: {
            items: [
              {
                type: 'ping',
                primary_channel: 'latency_ms',
                channels: [{ key: 'latency_ms', unit: 'ms' }],
                config_fields: [],
              },
              {
                type: 'snmp_if',
                primary_channel: 'in_bps',
                channels: [{ key: 'in_bps', unit: 'bit/s' }],
                config_fields: [],
              },
            ],
          },
        };
      return undefined;
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

function open(w: DashWidget, o: { serverErrors?: string[]; variables?: DashVariable[] } = {}) {
  const onApply = vi.fn();
  render(
    <DashWrap>
      <WidgetSettings
        widget={w}
        name="X"
        variables={o.variables ?? []}
        serverErrors={o.serverErrors}
        onApply={onApply}
        onClose={vi.fn()}
      />
    </DashWrap>,
  );
  return onApply;
}
const apply = () => fireEvent.click(screen.getByTestId('settings-apply'));
const choose = async (testId: string, value: string) => {
  const el = (await screen.findByTestId(testId)) as HTMLSelectElement;
  await waitFor(() => expect([...el.options].some((o) => o.value === value)).toBe(true));
  fireEvent.change(el, { target: { value } });
};

describe('[dash-D1] widget settings', () => {
  it('value: device → sensor → channel; a title; Apply puts it into the draft', async () => {
    const onApply = open(newWidget('value', []));
    apply();
    expect(screen.getByTestId('settings-errors')).toHaveTextContent('Choose a sensor.');
    expect(onApply).not.toHaveBeenCalled();
    await choose('set-device', '7');
    await choose('set-sensor', '813');
    await choose('set-channel', 'out_bps');
    fireEvent.change(screen.getByTestId('set-title'), { target: { value: 'Uplink out' } });
    await choose('set-decimals', '1');
    apply();
    expect(onApply.mock.calls[0][0]).toMatchObject({
      title: 'Uplink out',
      bind: { sensor: { sensor_id: 813, channel: 'out_bps' } },
      options: { sparkline: true, decimals: 1 },
    });
  });

  it('gauge: min below max', async () => {
    const onApply = open({
      ...newWidget('gauge', []),
      bind: { sensor: { sensor_id: 812, channel: null } },
    });
    fireEvent.change(screen.getByTestId('set-min'), { target: { value: '50' } });
    fireEvent.change(screen.getByTestId('set-max'), { target: { value: '10' } });
    apply();
    expect(screen.getByTestId('settings-errors')).toHaveTextContent(
      'The minimum must be lower than the maximum.',
    );
    fireEvent.change(screen.getByTestId('set-max'), { target: { value: '100' } });
    apply();
    expect(onApply.mock.calls[0][0].options).toEqual({ min: 50, max: 100 });
  });

  it('selector: of, scope from a picker, types, a regex checked as typed, statuses, channel', async () => {
    const vars: DashVariable[] = [
      { key: 'site', type: 'group', label: { en: 'Site', he: 'אתר' }, default: null, filter: {} },
    ];
    const onApply = open(newWidget('top_n', []), { variables: vars });
    await choose('sel-scope', 'var:site');
    fireEvent.change(screen.getByTestId('sel-regex'), { target: { value: '(core' } });
    expect(screen.getByRole('alert')).toHaveTextContent('The regular expression is not valid.');
    fireEvent.change(screen.getByTestId('sel-regex'), { target: { value: '^core' } });
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Ping' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Down' }));
    apply();
    expect(screen.getByTestId('settings-errors')).toHaveTextContent('Choose a channel.');
    await choose('sel-channel', 'latency_ms');
    apply();
    expect(onApply.mock.calls[0][0].bind).toEqual({
      selector: {
        of: 'sensors',
        scope: { var: 'site' },
        sensor_types: ['ping'],
        name_regex: '^core',
        status: ['down'],
        channel: 'latency_ms',
        template: null,
      },
    });
  });

  it('status grid of devices in a group; table columns', async () => {
    const onApply = open(newWidget('status_grid', []));
    await choose('sel-of', 'devices');
    expect(screen.queryByTestId('sel-channel')).toBeNull();
    await choose('sel-scope', 'group');
    await choose('sel-scope-group', '2');
    apply();
    expect(onApply.mock.calls[0][0].bind.selector).toMatchObject({
      of: 'devices',
      scope: { group_id: 2 },
    });
  });

  it('status list: problems only for a new one, "all" stays a choice', async () => {
    const onApply = open(newWidget('status_list', []));
    expect(((await screen.findByTestId('set-show')) as HTMLSelectElement).value).toBe('problems');
    await choose('set-show', 'all');
    apply();
    expect(onApply.mock.calls[0][0].options.show).toBe('all');
  });

  it('status list stored before the option: shown as "all"', async () => {
    open({ ...newWidget('status_list', []), options: { limit: 50 } });
    expect(((await screen.findByTestId('set-show')) as HTMLSelectElement).value).toBe('all');
  });

  it('table: at least one column', async () => {
    const onApply = open(newWidget('table', []));
    for (const c of ['Name', 'Device', 'Status', 'Value', 'Since'])
      fireEvent.click(screen.getByRole('checkbox', { name: c }));
    apply();
    expect(screen.getByTestId('settings-errors')).toHaveTextContent('Choose 1 to 9 columns.');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Address' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Name' }));
    apply();
    expect(onApply.mock.calls[0][0].options.columns).toEqual(['name', 'address']);
  });

  it('chart: chosen sensors with channels, or the top of a selection', async () => {
    const onApply = open(newWidget('chart', []));
    fireEvent.click(screen.getByTestId('add-series'));
    await choose('series-0-device', '7');
    await choose('series-0-sensor', '813');
    await choose('series-0-channel', 'in_bps');
    await choose('set-range', '7d');
    apply();
    expect(onApply.mock.calls[0][0]).toMatchObject({
      bind: { series: [{ sensor_id: 813, channel: 'in_bps' }] },
      options: { range: '7d' },
    });
  });

  it('text: the byte counter; builtin: the scope only for blocks that take one', async () => {
    const onApply = open(newWidget('text', []));
    fireEvent.change(screen.getByTestId('set-markdown'), { target: { value: 'שלום' } });
    expect(screen.getByText(/8 of 4096 bytes/)).toBeInTheDocument();
    apply();
    expect(onApply.mock.calls[0][0].options.markdown).toBe('שלום');
  });

  it('builtin: block list; a group scope where supported', async () => {
    const onApply = open(newWidget('builtin', [], 'quick_actions'));
    expect(screen.queryByTestId('set-block-scope')).toBeNull();
    await choose('set-block', 'problems');
    await choose('set-block-scope', '1');
    apply();
    expect(onApply.mock.calls[0][0].bind).toEqual({
      builtin: { block: 'problems', scope: { group_id: 1 } },
    });
  });

  it('server reason codes from the last save are worded on top', () => {
    open(mkWidget('t', 'text', 0, 0, 3, 2), { serverErrors: ['text_too_long', 'some new code'] });
    const box = screen.getByTestId('settings-errors');
    expect(box).toHaveTextContent('The text is longer than 4096 bytes.');
    expect(box).toHaveTextContent('some new code');
  });
});

describe('[dash-D1] pickers editor', () => {
  it('checks keys and labels; counts the widgets using a picker', () => {
    const v = (key: string, label = 'L'): DashVariable => ({
      key,
      type: 'device',
      label,
      default: null,
      filter: {},
    });
    expect(checkVariables([v('dev'), v('dev'), v('Bad'), v('ok', '')])).toEqual({
      1: ['variable_key_duplicate'],
      2: ['key_invalid'],
      3: ['label_required'],
    });
    const w = {
      ...mkWidget('g', 'status_grid', 0, 0, 3, 2),
      bind: {
        selector: {
          of: 'sensors' as const,
          scope: { var: 'dev' },
          sensor_types: [],
          name_regex: null,
          status: [],
          channel: null,
          template: null,
        },
      },
    };
    expect(widgetsUsing([w], 'dev')).toBe(1);
    expect(widgetsUsing([w], 'de')).toBe(0);
  });

  it('adds a group picker with a default from the tree', async () => {
    const onApply = vi.fn();
    render(
      <DashWrap>
        <VariablesEditor variables={[]} widgets={[]} onApply={onApply} onClose={vi.fn()} />
      </DashWrap>,
    );
    fireEvent.click(screen.getByTestId('var-add'));
    const row = screen.getByTestId('var-row');
    fireEvent.change(within(row).getByTestId('var-key'), { target: { value: 'site' } });
    fireEvent.change(within(row).getByTestId('var-label'), { target: { value: 'Site' } });
    fireEvent.change(within(row).getByTestId('var-type'), { target: { value: 'group' } });
    await choose('var-default', '2');
    fireEvent.click(screen.getByTestId('vars-apply'));
    expect(onApply).toHaveBeenCalledWith([
      { key: 'site', type: 'group', label: 'Site', default: 2, filter: { parent_group_id: null } },
    ]);
  });
});
