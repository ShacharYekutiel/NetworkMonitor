// [1.8.0] The alert-rule scope editor on the notifications page: a legacy rule opens as Selected
// with its sensor, the pickers send the scope, the preview (debounced) shows the count and the
// first matches, a scope with no match asks before saving, the list shows a readable summary, and
// a long list never renders every option.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../../i18n';
import type { AlertRule, AlertRuleScope, SensorType, TreeGroup } from '../../api/types';
import { authRoutes, mockFetch, Wrap, type Route } from '../../test/v13';
import { NotificationsPage } from '../../pages/NotificationsPage';
import { SearchMultiPicker } from '../SearchMultiPicker';

const sensor = (id: number, name: string, type: SensorType) => ({
  id,
  name,
  type,
  enabled: true,
  status: 'up',
  status_message: '',
  primary_channel: 'value',
  primary_value: null,
  primary_unit: '',
  last_check_at: null,
  acknowledged: false,
});
const device = (id: number, name: string, sensors: ReturnType<typeof sensor>[]) => ({
  id,
  name,
  host: `10.0.0.${id}`,
  enabled: true,
  status: 'up',
  status_counts: {},
  in_maintenance: false,
  parent_device_id: null,
  sensors,
});
const TREE: { groups: TreeGroup[] } = {
  groups: [
    {
      id: 1,
      name: 'Switches',
      parent_id: null,
      status: 'up',
      status_counts: {} as never,
      devices: [
        device(10, 'sw-core', [
          sensor(100, 'Ping', 'ping'),
          sensor(101, 'Backup', 'config_backup'),
        ]),
      ] as never,
      children: [
        {
          id: 2,
          name: 'Access',
          parent_id: 1,
          status: 'up',
          status_counts: {} as never,
          children: [],
          devices: [
            device(11, 'sw-a1', [
              sensor(110, 'Ping', 'ping'),
              sensor(111, 'Backup', 'config_backup'),
            ]),
          ] as never,
        },
      ],
    },
    {
      id: 3,
      name: 'Routers',
      parent_id: null,
      status: 'up',
      status_counts: {} as never,
      children: [],
      devices: [device(12, 'rt1', [sensor(120, 'Ping', 'ping')])] as never,
    },
  ],
};

const rule = (over: Partial<AlertRule>): AlertRule => ({
  id: 1,
  name: 'R',
  sensor_id: null,
  sensor_name: null,
  on_statuses: ['down', 'up'],
  delay_s: 0,
  enabled: true,
  channel_ids: [5],
  escalation_after_s: null,
  escalation_channel_ids: [],
  repeat_every_s: null,
  created_at: '',
  updated_at: '',
  ...over,
});

const CHANNEL = {
  id: 5,
  name: 'ops',
  type: 'webhook',
  enabled: true,
  config: { url: 'https://x' },
  created_at: '',
  updated_at: '',
};

function routes(rules: AlertRule[], preview: (scope: AlertRuleScope) => number): Route {
  return (method, url, body) => {
    const a = authRoutes(method, url);
    if (a) return a;
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: 'en', features: {} } };
    if (url.startsWith('/api/tree')) return { status: 200, body: TREE };
    if (url.startsWith('/api/notification-channels'))
      return { status: 200, body: { items: [CHANNEL], total: 1, page: 1, page_size: 1000 } };
    if (method === 'POST' && url.startsWith('/api/alert-rules/scope-preview')) {
      const scope = (body as { scope: AlertRuleScope }).scope;
      const n = preview(scope);
      return {
        status: 200,
        body: {
          matched_sensor_count: n,
          scope_empty: !n,
          truncated: n > 1,
          sensors: n
            ? [
                {
                  sensor_id: 101,
                  sensor_name: 'Backup',
                  sensor_type: 'config_backup',
                  status: 'up',
                  device_id: 10,
                  device_name: 'sw-core',
                  group_id: 1,
                  group_name: 'Switches',
                },
              ]
            : [],
        },
      };
    }
    if (method === 'GET' && url.startsWith('/api/alert-rules'))
      return { status: 200, body: { items: rules, total: rules.length, page: 1, page_size: 1000 } };
    if (method === 'POST' && url === '/api/alert-rules')
      return { status: 201, body: rule({ id: 9, ...(body as object) }) };
    if (method === 'PATCH' && url.startsWith('/api/alert-rules/'))
      return { status: 200, body: rule({ ...(body as object) }) };
    return undefined;
  };
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => {
  vi.unstubAllGlobals();
});

/** The page, on its Rules tab ([1.8.0] the page is tabbed; Channels is the default). */
const page = async () => {
  render(
    <Wrap auth>
      <NotificationsPage />
    </Wrap>,
  );
  fireEvent.click(await screen.findByRole('tab', { name: 'Rules' }));
};

describe('[1.8.0] rule scope on the notifications page', () => {
  it('the list shows a readable summary with the count, and a warning for an empty scope', async () => {
    mockFetch(
      routes(
        [
          rule({
            id: 1,
            name: 'Backups',
            scope: {
              mode: 'selected',
              sensor_ids: [],
              sensor_types: ['config_backup'],
              group_ids: [1],
              device_ids: [],
            },
            matched_sensor_count: 2,
          }),
          rule({
            id: 2,
            name: 'Gone',
            scope: {
              mode: 'selected',
              sensor_ids: [999],
              sensor_types: [],
              group_ids: [],
              device_ids: [],
            },
            matched_sensor_count: 0,
            scope_empty: true,
          }),
          rule({ id: 3, name: 'Everything', scope: undefined, matched_sensor_count: 5 }),
        ],
        () => 1,
      ),
    );
    await page();
    const rows = await screen.findAllByTestId('rule-row');
    await waitFor(() =>
      expect(within(rows[0]).getByTestId('rule-scope').textContent).toBe(
        'Configuration backup sensors in Switches(2 sensors)',
      ),
    );
    expect(within(rows[1]).getByTestId('rule-scope-empty').textContent).toBe('Matches no sensors');
    expect(within(rows[2]).getByTestId('rule-scope').textContent).toBe('All sensors(5 sensors)');
  });

  it('a legacy one-sensor rule opens as Selected with that sensor, and saves as a scope', async () => {
    const calls = mockFetch(
      routes([rule({ id: 4, name: 'Old', sensor_id: 120, sensor_name: 'Ping' })], () => 1),
    );
    await page();
    const row = await screen.findByTestId('rule-row');
    fireEvent.click(within(row).getByRole('button', { name: 'Edit' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('radio', { name: 'Selected sensors' })).toBeChecked();
    const sensors = within(dialog).getByTestId('scope-sensors');
    await waitFor(() =>
      expect(within(sensors).getByTestId('scope-sensors-chip').textContent).toBe('rt1 / Ping'),
    );
    await waitFor(() =>
      expect(within(dialog).getByTestId('scope-count').textContent).toBe('Applies to 1 sensor'),
    );
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    // (the tab choice may also be saved to the account: a PATCH of the preferences)
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'PATCH' && c.url.startsWith('/api/alert-rules/'))).toBe(
        true,
      ),
    );
    const patch = calls.find((c) => c.method === 'PATCH' && c.url.startsWith('/api/alert-rules/'))!;
    expect((patch.body as { scope: AlertRuleScope }).scope).toEqual({
      mode: 'selected',
      sensor_ids: [120],
      sensor_types: [],
      group_ids: [],
      device_ids: [],
    });
    expect(patch.body).not.toHaveProperty('sensor_id');
  });

  it('types + groups: the preview is asked for, shows the count and the first matches', async () => {
    const calls = mockFetch(
      routes([], (s) => (s.sensor_types.length && s.group_ids.length ? 2 : 0)),
    );
    await page();
    fireEvent.click(await screen.findByRole('button', { name: /Add rule/ }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('radio', { name: 'Selected sensors' }));
    expect(within(dialog).getByTestId('scope-explain').textContent).toMatch(
      /Specific sensors are always included/,
    );
    // nothing chosen: the warning at once, without a request
    expect(within(dialog).getByTestId('scope-empty')).toBeInTheDocument();
    const types = await within(dialog).findByTestId('scope-types');
    fireEvent.click(within(types).getByRole('checkbox', { name: /Configuration backup/ }));
    fireEvent.click(
      within(within(dialog).getByTestId('scope-groups')).getByRole('checkbox', {
        name: /Switches/,
      }),
    );
    // the nested group is shown as covered by its parent
    expect(
      within(within(dialog).getByTestId('scope-groups')).getByRole('checkbox', { name: /Access/ }),
    ).toBeDisabled();
    await waitFor(
      () =>
        expect(within(dialog).getByTestId('scope-count').textContent).toBe('Applies to 2 sensors'),
      { timeout: 3000 },
    );
    const asked = calls.filter((c) => c.url.startsWith('/api/alert-rules/scope-preview'));
    expect(asked.at(-1)!.body).toEqual({
      scope: {
        mode: 'selected',
        sensor_ids: [],
        sensor_types: ['config_backup'],
        group_ids: [1],
        device_ids: [],
      },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Show sensors' }));
    expect(within(dialog).getByTestId('scope-preview-list').textContent).toMatch(
      'sw-core / Backup',
    );
    expect(within(dialog).getByText('and 1 more')).toBeInTheDocument();
  });

  it('saving a selected scope that matches nothing asks first', async () => {
    const calls = mockFetch(routes([], () => 0));
    await page();
    fireEvent.click(await screen.findByRole('button', { name: /Add rule/ }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.change(within(dialog).getByRole('textbox', { name: /Name/ }), {
      target: { value: 'Nothing' },
    });
    fireEvent.click(within(dialog).getByRole('checkbox', { name: /ops/ }));
    fireEvent.click(within(dialog).getByRole('radio', { name: 'Selected sensors' }));
    // nothing chosen: the server would refuse it, the form says why and sends nothing
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect((await within(dialog).findByTestId('scope-no-choice')).textContent).toMatch(
      'Choose at least one sensor type, group, device or sensor',
    );
    // a choice the server says matches nothing: a confirmation first
    fireEvent.click(
      within(await within(dialog).findByTestId('scope-types')).getByRole('checkbox', {
        name: /Ping/,
      }),
    );
    await waitFor(
      () =>
        expect(
          calls.some(
            (c) =>
              c.url.startsWith('/api/alert-rules/scope-preview') &&
              (c.body as { scope: AlertRuleScope }).scope.sensor_types.includes('ping'),
          ),
        ).toBe(true),
      { timeout: 3000 },
    );
    await within(dialog).findByTestId('scope-empty');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    const confirm = await screen.findByTestId('scope-confirm');
    expect(confirm.textContent).toMatch('Save a rule that matches no sensors?');
    expect(calls.some((c) => c.method === 'POST' && c.url === '/api/alert-rules')).toBe(false);
    fireEvent.click(within(confirm).getByRole('button', { name: 'Save anyway' }));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url === '/api/alert-rules')).toBe(true),
    );
  });

  it('editing the scope of an enabled rule previews existing problems with rule_id', async () => {
    const calls = mockFetch(
      routes([rule({ id: 4, name: 'Old', sensor_id: 120, sensor_name: 'Ping' })], () => 2),
    );
    await page();
    const row = await screen.findByTestId('rule-row');
    fireEvent.click(within(row).getByRole('button', { name: 'Edit' }));
    const dialog = await screen.findByRole('dialog');
    const types = await within(dialog).findByTestId('scope-types');
    fireEvent.click(within(types).getByRole('checkbox', { name: /Configuration backup/ }));
    await waitFor(
      () =>
        expect(
          calls.some((c) => c.url.startsWith('/api/alert-rules/existing-problems/preview')),
        ).toBe(true),
      { timeout: 3000 },
    );
    const body = calls.find((c) => c.url.startsWith('/api/alert-rules/existing-problems/preview'))!
      .body as { rule_id: number; scope: AlertRuleScope };
    expect(body.rule_id).toBe(4);
    expect(body.scope).toEqual({
      mode: 'selected',
      sensor_ids: [120],
      sensor_types: ['config_backup'],
      group_ids: [],
      device_ids: [],
    });
  });

  it('Hebrew: the scope section reads in Hebrew', async () => {
    mockFetch(routes([], () => 3));
    await page();
    fireEvent.click(await screen.findByRole('button', { name: /Add rule/ }));
    const dialog = await screen.findByRole('dialog');
    await act(() => i18n.changeLanguage('he'));
    fireEvent.click(within(dialog).getByRole('radio', { name: 'חיישנים נבחרים' }));
    expect(within(dialog).getByRole('group', { name: 'סוגי חיישנים' })).toBeInTheDocument();
    expect(within(dialog).getByRole('combobox', { name: 'התקנים' })).toBeInTheDocument();
    expect(within(dialog).getByRole('combobox', { name: 'חיישנים מסוימים' })).toBeInTheDocument();
    await waitFor(() =>
      expect(within(dialog).getByTestId('scope-empty').textContent).toMatch(
        'הבחירה הזו לא כוללת אף חיישן',
      ),
    );
  });
});

describe('[1.8.0] SearchMultiPicker', () => {
  function Harness({ n }: { n: number }) {
    const [v, setV] = useState<number[]>([]);
    const options = Array.from({ length: n }, (_, i) => ({ id: i + 1, label: `dev-${i + 1}` }));
    return (
      <SearchMultiPicker
        label="Devices"
        options={options}
        value={v}
        onChange={setV}
        placeholder="Search"
        testId="p"
      />
    );
  }

  it('renders at most 50 of thousands, narrows by search and toggles with the keyboard', () => {
    render(
      <Wrap>
        <Harness n={5000} />
      </Wrap>,
    );
    const box = screen.getByRole('combobox', { name: 'Devices' });
    fireEvent.focus(box);
    expect(screen.getAllByRole('option')).toHaveLength(50);
    expect(screen.getByText('Showing 50 of 5000. Type to narrow the list.')).toBeInTheDocument();
    fireEvent.change(box, { target: { value: 'dev-4999' } });
    expect(screen.getAllByRole('option')).toHaveLength(1);
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(screen.getByRole('option', { name: 'dev-4999' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(screen.getByTestId('p-chip').textContent).toBe('dev-4999');
    fireEvent.click(screen.getByRole('button', { name: 'Remove dev-4999' }));
    expect(screen.queryByTestId('p-chip')).toBeNull();
    fireEvent.keyDown(box, { key: 'Escape' });
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('[1.8.0] Configuration backup with Down + Up: a warning about Warning, fixed in one click', async () => {
    const base = routes([], () => 2);
    mockFetch((m, url, body) =>
      url === '/api/settings'
        ? { status: 200, body: { config_backup_fail_threshold: 3, config_backup_run_report: true } }
        : base(m, url, body),
    );
    await page();
    fireEvent.click(await screen.findByRole('button', { name: /Add rule/ }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('radio', { name: 'Selected sensors' }));
    expect(within(dialog).queryByTestId('rule-missed-status')).toBeNull();
    const types = await within(dialog).findByTestId('scope-types');
    fireEvent.click(within(types).getByRole('checkbox', { name: /Configuration backup/ }));
    const warn = await within(dialog).findByTestId('rule-missed-status');
    expect(warn.textContent).toContain(
      'Failed backups and configuration changes put this sensor in Warning. This rule does not notify on Warning.',
    );
    await waitFor(() =>
      expect(within(dialog).getByTestId('rule-backup-hint').textContent).toContain(
        'only after 3 failed attempts in a row',
      ),
    );
    // [backup-report] the run report is on: one short sentence about it
    expect(within(dialog).getByTestId('rule-backup-hint').textContent).toContain(
      'Failures of the same backup run arrive as one report.',
    );
    // nothing is ticked automatically
    expect(within(dialog).getByRole('checkbox', { name: 'Warning' })).not.toBeChecked();
    fireEvent.click(within(warn).getByTestId('rule-add-status'));
    expect(within(dialog).getByRole('checkbox', { name: 'Warning' })).toBeChecked();
    expect(within(dialog).queryByTestId('rule-missed-status')).toBeNull();
  });
});
