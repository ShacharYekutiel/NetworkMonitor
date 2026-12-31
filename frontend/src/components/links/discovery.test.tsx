// [1.11 stage C] Discovery rules on the device's Templates tab against the mocked contract (api.md
// § [1.11 stage C] Discovery rules): rules per link (kind, on/off, last sync + result, counts, capped,
// legacy), `hidden_rules`, "Add rule" for `available`; PATCH carries only `editable` fields; turning an
// interface rule ON shows the baseline; run (SNMP result, 202 instance set, 409 sync_off); objects
// (paged, present / gone, monitor limited to `monitor_choices`); errors (rule_exists, feature_disabled,
// keep_days_not_available with its message_l10n, no_preview); the read-only settings summary; a viewer;
// Hebrew. A link without rules looks as in stage B; a device without links never asks for rules.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { configure, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../../i18n';
import { AuthProvider } from '../../hooks/auth';
import { ToastProvider } from '../toast';
import { adminUser, mockFetch, type Call } from '../../test/v13';
import { AuthResolved, waitForAuth } from '../infra/testAuth';
import type { Device } from '../../api/types';
import type { TemplateLinks } from '../../api/links';
import type { DeviceRules, DiscoveredObject, Rule } from '../../api/discoveryRules';
import { TemplatesTab } from './TemplatesTab';

configure({ asyncUtilTimeout: 5000 });

const device = { id: 7, name: 'core-sw', host: '10.0.0.7' } as unknown as Device;

const link = (id: number, schema: 1 | 2, en: string) => ({
  link_id: id,
  schema,
  template_id: `t${id}`,
  template_name: { en, he: `${en} (he)` },
  template_available: true,
  template_version: 1,
  latest_version: 1,
  instance_key: null,
  state: 'active',
  feature: schema === 2 ? 'infra_servers' : null,
  parent_link_id: null,
  sensors: [],
  counts: { sensors: 0, linked: 0, overridden: 0, not_linked: 0 },
});

const links = (items = [link(41, 1, 'Cisco IOS switch'), link(42, 2, 'Windows server')]) =>
  ({ device_id: 7, items, standalone_sensors: 0, hidden_links: 0 }) as TemplateLinks;

const rule = (extra: Partial<Rule>): Rule => ({
  rule_id: 1,
  link_id: 41,
  schema: 1,
  device_id: 7,
  template_id: 't41',
  template_name: { en: 'Cisco IOS switch', he: 'מתג Cisco IOS' },
  kind: 'snmp_table',
  item_key: 'snmp_table',
  name: { en: 'Tables', he: 'טבלאות' },
  on: true,
  auto_add: 'rules',
  rules: null,
  exclude: null,
  max_objects: null,
  missing_policy: 'pause',
  missing_days: null,
  sync_interval_s: null,
  keep_days: 0,
  last_sync_at: '2026-12-27T03:00:00Z',
  last_result: { at: '2026-12-27T03:00:00Z', added: 2, missing: 1, back: 0, capped: 0, present: 9 },
  capped: false,
  legacy: 'template_sync',
  set_id: null,
  editable: ['auto_add', 'keep_days'],
  monitor_choices: ['auto', 'ignored'],
  counts: { objects: 10, present: 9, gone: 1, monitored: 8, ignored: 1 },
  ...extra,
});

const tableRule = rule({});
const ifaceRule = rule({
  rule_id: 2,
  kind: 'snmp_interfaces',
  item_key: 'snmp_interfaces',
  name: { en: 'Interfaces', he: 'ממשקים' },
  on: false,
  auto_add: 'off',
  last_sync_at: null,
  last_result: null,
  legacy: null,
  editable: ['auto_add', 'sync_interval_s', 'keep_days'],
  monitor_choices: ['auto', 'on', 'ignored'],
  counts: { objects: 0, present: 0, gone: 0, monitored: 0, ignored: 0 },
});
const setRule = rule({
  rule_id: 3,
  link_id: 42,
  schema: 2,
  template_id: 't42',
  template_name: { en: 'Windows server', he: 'שרת Windows' },
  kind: 'instance_set',
  item_key: 'services',
  name: { en: 'Services', he: 'שירותים' },
  on: true,
  auto_add: 'off',
  max_objects: 50,
  missing_policy: 'alert',
  missing_days: null,
  sync_interval_s: 300,
  capped: true,
  legacy: 'instance_set',
  set_id: 9,
  editable: [
    'auto_add',
    'rules',
    'exclude',
    'max_objects',
    'missing_policy',
    'missing_days',
    'sync_interval_s',
    'keep_days',
  ],
  monitor_choices: ['auto', 'on', 'off'],
  last_result: { at: '2026-12-27T03:00:00Z', added: 0, missing: 0, back: 0, capped: 4 },
});

const deviceRules = (extra: Partial<DeviceRules> = {}): DeviceRules => ({
  device_id: 7,
  rules: [tableRule, ifaceRule, setRule],
  hidden_rules: 0,
  available: [],
  ...extra,
});

const obj = (id: number, extra: Partial<DiscoveredObject> = {}): DiscoveredObject => ({
  id,
  key: ['snmp_custom', `1.3.6.1.4.1.9.9.13.1.3.1.3.${id}`, null],
  label: `Fan ${id}`,
  attributes: {},
  present: true,
  first_seen: '2026-12-01T00:00:00Z',
  last_seen: '2026-12-27T03:00:00Z',
  missing_since: null,
  monitor: 'auto',
  sensor_id: 100 + id,
  sensor_status: 'up',
  sensor_enabled: true,
  ...extra,
});

const err = (status: number, code: string, details: unknown = null) => ({
  status,
  body: { error: { code, message: code, details } },
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;

let calls: Call[] = [];

function setup(
  opts: {
    role?: string;
    lang?: 'en' | 'he';
    over?: Over;
    links?: TemplateLinks;
    rules?: DeviceRules;
  } = {},
) {
  calls = mockFetch((m, url, body) => {
    const o = opts.over?.(m, url, body);
    if (o) return o;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: { user: { ...adminUser, role: opts.role ?? 'admin', language: opts.lang ?? 'en' } },
      };
    if (url === '/api/devices/7/kind')
      return {
        status: 200,
        body: {
          device_id: 7,
          kind: 'switch',
          source: 'discovery',
          detected: 'switch',
          infra_kind: null,
          device_class: 'switch',
          kinds: ['switch'],
        },
      };
    if (url === '/api/devices/7/template-links')
      return { status: 200, body: opts.links ?? links() };
    if (url.startsWith('/api/devices/7/bindings'))
      return { status: 200, body: { device_id: 7, items: [] } };
    if (url === '/api/devices/7/discovery-rules' && m === 'GET')
      return { status: 200, body: opts.rules ?? deviceRules() };
    if (url.startsWith('/api/discovery-rules/1/objects?'))
      return { status: 200, body: { rule_id: 1, items: [], next_cursor: null } };
    return undefined;
  });
}

async function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <AuthProvider>
            <TemplatesTab device={device} />
            <AuthResolved />
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
  await waitForAuth();
}

const ruleRow = async (kind: string) =>
  (await screen.findAllByTestId('discovery-rule')).find((r) => r.dataset.kind === kind)!;

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe('[1.11 stage C] discovery rules on the Templates tab', () => {
  it('lists the rules under their link: kind, on/off, last sync + result, counts, capped, legacy', async () => {
    setup({ rules: deviceRules({ hidden_rules: 2 }) });
    await renderTab();
    const sections = await screen.findAllByTestId('discovery-rules');
    expect(sections).toHaveLength(2);
    const cards = screen.getAllByTestId('template-link');
    expect(
      within(cards[0])
        .getAllByTestId('discovery-rule')
        .map((r) => r.dataset.kind),
    ).toEqual(['snmp_table', 'snmp_interfaces']);
    expect(
      within(cards[1])
        .getAllByTestId('discovery-rule')
        .map((r) => r.dataset.kind),
    ).toEqual(['instance_set']);
    const table = await ruleRow('snmp_table');
    expect(within(table).getByTestId('rule-state')).toHaveTextContent('On');
    expect(within(table).getByTestId('rule-counts')).toHaveTextContent(
      '9 present · 1 gone · 8 monitored · 1 ignored',
    );
    expect(within(table).getByTestId('rule-result')).toHaveTextContent(
      '2 added · 1 no longer present (paused) · 0 present again',
    );
    expect(within(table).getByTestId('rule-legacy')).toHaveTextContent('Keep templates in sync');
    expect(within(table).getByTestId('rule-last-sync')).toHaveTextContent('Last check');
    const iface = await ruleRow('snmp_interfaces');
    expect(within(iface).getByTestId('rule-state')).toHaveTextContent('Off');
    expect(within(iface).getByTestId('rule-last-sync')).toHaveTextContent('Not checked yet');
    expect(within(iface).queryByTestId('rule-run')).toBeNull();
    const set = await ruleRow('instance_set');
    expect(within(set).getByTestId('rule-capped')).toHaveTextContent('Limit reached');
    expect(within(set).getByTestId('rule-state')).toHaveTextContent('Checked at every collection');
    expect(within(set).getByTestId('rule-result')).toHaveTextContent('4 wait for room');
    expect(screen.getByTestId('discovery-hidden')).toHaveTextContent(
      '2 discovery rules are hidden: a feature their links need is off.',
    );
    // the (i) of the new controls
    expect(document.querySelector('[data-helptip="help.discovery.on"]')).not.toBeNull();
    expect(document.querySelector('[data-helptip="help.discovery.autoAdd"]')).not.toBeNull();
  });

  it('a device without links never asks for rules; a link without rules shows nothing new', async () => {
    setup({ links: links([]) });
    await renderTab();
    await screen.findByText('No template is linked to this device.');
    expect(calls.some((c) => c.url.includes('discovery-rules'))).toBe(false);
    vi.unstubAllGlobals();
    document.body.innerHTML = '';
    setup({ rules: deviceRules({ rules: [] }) });
    await renderTab();
    await screen.findAllByTestId('template-link');
    await waitFor(() =>
      expect(calls.some((c) => c.url === '/api/devices/7/discovery-rules')).toBe(true),
    );
    expect(screen.queryByTestId('discovery-rules')).toBeNull();
    expect(screen.queryByTestId('discovery-settings')).toBeNull();
    expect(screen.queryByTestId('discovery-hidden')).toBeNull();
  });

  it('adds a rule for an available kind (201, OFF); 409 rule_exists is explained', async () => {
    let n = 0;
    setup({
      rules: deviceRules({
        rules: [],
        available: [
          {
            link_id: 41,
            template_id: 't41',
            template_name: { en: 'Cisco IOS switch', he: 'מתג' },
            kind: 'snmp_interfaces',
            name: { en: 'Interfaces', he: 'ממשקים' },
          },
        ],
      }),
      over: (m, url) => {
        if (m === 'POST' && url === '/api/devices/7/discovery-rules')
          return n++ === 0 ? { status: 201, body: ifaceRule } : err(409, 'rule_exists');
        return undefined;
      },
    });
    await renderTab();
    const add = await screen.findByTestId('rule-add');
    expect(add).toHaveTextContent('Add rule: Interfaces');
    expect(document.querySelector('[data-helptip="help.discovery.add"]')).not.toBeNull();
    fireEvent.click(add);
    await waitFor(() =>
      expect(calls.find((c) => c.method === 'POST')?.body).toEqual({
        link_id: 41,
        kind: 'snmp_interfaces',
      }),
    );
    await screen.findByText(/It is off until you turn it on/);
    fireEvent.click(screen.getByTestId('rule-add'));
    await screen.findByText('This link already has a rule of this kind.');
  });

  it('turning an interface rule ON sends only auto_add, explains and shows the baseline', async () => {
    setup({
      over: (m, url) => {
        if (m === 'POST' && url === '/api/discovery-rules/2/preview')
          return {
            status: 200,
            body: {
              rule_id: 2,
              kind: 'snmp_interfaces',
              first: true,
              present: 24,
              new: [],
              capped: [],
              missing: [],
              back: [],
            },
          };
        if (m === 'PATCH' && url === '/api/discovery-rules/2')
          return {
            status: 200,
            body: {
              rule: { ...ifaceRule, on: true, auto_add: 'rules' },
              result: {
                at: '2026-12-27T04:00:00Z',
                added: 0,
                missing: 0,
                back: 0,
                present: 24,
                baseline: true,
              },
            },
          };
        return undefined;
      },
    });
    await renderTab();
    const iface = await ruleRow('snmp_interfaces');
    fireEvent.click(within(iface).getByRole('switch', { name: 'Keep in sync' }));
    const dlg = await screen.findByTestId('rule-turn-on');
    expect(within(dlg).getByTestId('rule-baseline-note')).toHaveTextContent('baseline');
    fireEvent.click(within(dlg).getByTestId('rule-turn-on-preview'));
    expect(await within(dlg).findByTestId('rule-preview-baseline')).toBeInTheDocument();
    expect(within(dlg).getByText('24 objects found on the device now.')).toBeInTheDocument();
    fireEvent.click(within(dlg).getByTestId('rule-turn-on-confirm'));
    expect(await within(dlg).findByTestId('rule-turn-on-result')).toHaveTextContent(
      'Baseline recorded: 24 interfaces, nothing added.',
    );
    const patch = calls.find((c) => c.method === 'PATCH');
    expect(patch?.body).toEqual({ auto_add: 'rules' });
  });

  it('turning an SNMP table rule OFF sends {auto_add: off}; run 409 sync_off is explained', async () => {
    setup({
      over: (m, url) => {
        if (m === 'PATCH' && url === '/api/discovery-rules/1')
          return {
            status: 200,
            body: { rule: { ...tableRule, on: false, auto_add: 'off' }, result: null },
          };
        if (m === 'POST' && url === '/api/discovery-rules/1/run') return err(409, 'sync_off');
        return undefined;
      },
    });
    await renderTab();
    const table = await ruleRow('snmp_table');
    fireEvent.click(within(table).getByTestId('rule-run'));
    await within(table).findByText('The rule is off. Turn it on to run it.');
    fireEvent.click(within(table).getByRole('switch', { name: 'Keep in sync' }));
    await waitFor(() =>
      expect(calls.find((c) => c.method === 'PATCH')?.body).toEqual({ auto_add: 'off' }),
    );
    expect(screen.queryByTestId('rule-turn-on')).toBeNull();
  });

  it('run: an SNMP result is shown; an instance set answers 202 queued', async () => {
    setup({
      over: (m, url) => {
        if (m === 'POST' && url === '/api/discovery-rules/1/run')
          return {
            status: 200,
            body: {
              rule_id: 1,
              kind: 'snmp_table',
              added: 3,
              missing: 0,
              back: 1,
              capped: 0,
              present: 12,
            },
          };
        if (m === 'POST' && url === '/api/discovery-rules/3/run')
          return { status: 202, body: { rule_id: 3, queued: true } };
        return undefined;
      },
    });
    await renderTab();
    const table = await ruleRow('snmp_table');
    fireEvent.click(within(table).getByTestId('rule-run'));
    expect(await within(table).findByTestId('rule-run-result')).toHaveTextContent(
      '3 added · 0 no longer present (paused) · 1 present again',
    );
    const set = await ruleRow('instance_set');
    fireEvent.click(within(set).getByTestId('rule-run'));
    expect(await within(set).findByTestId('rule-run-result')).toHaveTextContent(
      'Queued: the list is checked at its next collection.',
    );
  });

  it('objects: paged, present / gone, monitor limited to monitor_choices', async () => {
    setup({
      over: (m, url, body) => {
        if (m === 'GET' && url.startsWith('/api/discovery-rules/1/objects?')) {
          const cursor = new URL(url, 'http://x').searchParams.get('cursor');
          return cursor === 'c2'
            ? { status: 200, body: { rule_id: 1, items: [obj(3)], next_cursor: null } }
            : {
                status: 200,
                body: {
                  rule_id: 1,
                  items: [
                    obj(1),
                    obj(2, {
                      present: false,
                      missing_since: '2026-12-20T00:00:00Z',
                      sensor_status: 'paused',
                      sensor_enabled: false,
                    }),
                  ],
                  next_cursor: 'c2',
                },
              };
        }
        if (m === 'POST' && url === '/api/discovery-rules/1/objects/1/monitor')
          return {
            status: 200,
            body: obj(1, { monitor: (body as { monitor: string }).monitor as 'ignored' }),
          };
        return undefined;
      },
    });
    await renderTab();
    const table = await ruleRow('snmp_table');
    fireEvent.click(within(table).getByTestId('rule-open'));
    const dlg = await screen.findByTestId('rule-dialog');
    const rows = await within(dlg).findAllByTestId('rule-object');
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByTestId('object-state')).toHaveTextContent('Present');
    expect(within(rows[1]).getByTestId('object-state')).toHaveTextContent('Gone');
    expect(within(rows[1]).getByText('paused')).toBeInTheDocument();
    expect(within(rows[0]).getByTestId('object-sensor')).toHaveAttribute('href', '/sensors/101');
    const sel = within(rows[0]).getByTestId('object-monitor') as HTMLSelectElement;
    expect([...sel.options].map((o) => o.value)).toEqual(['auto', 'ignored']);
    fireEvent.change(sel, { target: { value: 'ignored' } });
    await waitFor(() =>
      expect(calls.find((c) => c.url.endsWith('/objects/1/monitor'))?.body).toEqual({
        monitor: 'ignored',
      }),
    );
    fireEvent.click(within(dlg).getByTestId('rule-more'));
    await waitFor(() => expect(within(dlg).getAllByTestId('rule-object')).toHaveLength(3));
    expect(calls.some((c) => c.url.includes('cursor=c2'))).toBe(true);
    // the state filter is a query parameter
    fireEvent.click(within(dlg).getByRole('tab', { name: 'Gone' }));
    await waitFor(() => expect(calls.some((c) => c.url.includes('state=gone'))).toBe(true));
    // [1.11 stage D] keep_days is editable (it is in `editable`): kept forever by default, nothing to save
    expect((within(dlg).getByTestId('rule-keep-mode') as HTMLSelectElement).value).toBe('keep');
    expect(within(dlg).queryByTestId('rule-keep-days')).toBeNull();
    expect(within(dlg).getByTestId('rule-save')).toBeDisabled();
  });

  it('keep_days: remove after N days (1 – discovery_keep_days_max), the warning, PATCH {keep_days}; back to 0', async () => {
    setup({
      over: (m, url, body) => {
        if (m === 'GET' && url === '/api/settings/discovery-rules')
          return {
            status: 200,
            body: {
              items: [
                {
                  key: 'discovery_keep_days_max',
                  value: 90,
                  default: 365,
                  min: 1,
                  max: 3650,
                  applies_to: ['snmp_table', 'snmp_interfaces', 'instance_set'],
                },
              ],
            },
          };
        if (m === 'PATCH' && url === '/api/discovery-rules/1')
          return {
            status: 200,
            body: { rule: { ...tableRule, ...(body as object) }, result: null },
          };
        return undefined;
      },
    });
    await renderTab();
    const table = await ruleRow('snmp_table');
    fireEvent.click(within(table).getByTestId('rule-open'));
    const dlg = await screen.findByTestId('rule-dialog');
    fireEvent.change(within(dlg).getByTestId('rule-keep-mode'), { target: { value: 'remove' } });
    const days = within(dlg).getByTestId('rule-keep-days') as HTMLInputElement;
    expect(days.value).toBe('30');
    expect(within(dlg).getByTestId('rule-keep-warning')).toHaveTextContent(
      "its sensor is deleted. The sensor's history is kept.",
    );
    await waitFor(() => expect(within(dlg).getByText(/1 to 90 days/)).toBeInTheDocument());
    // over the setting: not sent
    fireEvent.change(days, { target: { value: '91' } });
    expect(within(dlg).getByTestId('rule-save')).toBeDisabled();
    fireEvent.change(days, { target: { value: '14' } });
    fireEvent.click(within(dlg).getByTestId('rule-save'));
    await waitFor(() =>
      expect(calls.find((c) => c.method === 'PATCH')?.body).toEqual({ keep_days: 14 }),
    );
  });

  it('due_for_removal in the counts; removed and moved in a run result', async () => {
    setup({
      rules: deviceRules({
        rules: [
          { ...tableRule, keep_days: 7, counts: { ...tableRule.counts, due_for_removal: 2 } },
          { ...ifaceRule, on: true, auto_add: 'rules' },
          setRule,
        ],
      }),
      over: (m, url) => {
        if (m === 'POST' && url === '/api/discovery-rules/2/run')
          return {
            status: 200,
            body: {
              rule_id: 2,
              kind: 'snmp_interfaces',
              added: [],
              missing: [],
              back: [],
              capped: [],
              moved: [{ sensor_id: 61, name: 'Gi0/1', from: 3, to: 5 }],
              removed: [{ key: 9, name: 'Gi0/9', sensor_id: 69 }],
              present: 8,
            },
          };
        return undefined;
      },
    });
    await renderTab();
    const table = await ruleRow('snmp_table');
    expect(within(table).getByTestId('rule-due')).toHaveTextContent(
      '2 will be removed at the next check',
    );
    expect(within(table).getByTestId('rule-keep-line')).toHaveTextContent(
      'Removed after 7 days gone',
    );
    const iface = await ruleRow('snmp_interfaces');
    fireEvent.click(within(iface).getByTestId('rule-run'));
    const res = await within(iface).findByTestId('rule-result-details');
    expect(within(iface).getByTestId('rule-run-result')).toHaveTextContent(
      '1 renumbered by the device, same sensor',
    );
    expect(within(res).getByTestId('rule-moved')).toHaveTextContent('Gi0/1 3 → 5');
    expect(within(res).getByTestId('rule-removed')).toHaveTextContent('Gi0/9');
    expect(within(res).getByTestId('rule-removed')).toHaveTextContent('their history is kept');
  });

  it('instance set settings: PATCH carries only the changed editable fields; 422 shows message_l10n', async () => {
    let n = 0;
    setup({
      over: (m, url) => {
        if (m === 'GET' && url.startsWith('/api/discovery-rules/3/objects?'))
          return { status: 200, body: { rule_id: 3, items: [], next_cursor: null } };
        if (m === 'PATCH' && url === '/api/discovery-rules/3')
          return n++ === 0
            ? { status: 200, body: { rule: { ...setRule, max_objects: 80 }, result: null } }
            : err(422, 'keep_days_not_available', [
                {
                  message_l10n: { en: 'Server: kept forever in 1.11.', he: 'שרת: נשמר לתמיד.' },
                },
              ]);
        return undefined;
      },
    });
    await renderTab();
    const set = await ruleRow('instance_set');
    fireEvent.click(within(set).getByTestId('rule-open'));
    const dlg = await screen.findByTestId('rule-dialog');
    expect(within(dlg).queryByTestId('rule-preview-btn')).toBeNull();
    expect(within(dlg).getByTestId('rule-rules')).toHaveTextContent("The template's rules");
    fireEvent.change(within(dlg).getByTestId('rule-max'), { target: { value: '80' } });
    fireEvent.click(within(dlg).getByTestId('rule-save'));
    await waitFor(() =>
      expect(calls.find((c) => c.method === 'PATCH')?.body).toEqual({ max_objects: 80 }),
    );
    fireEvent.change(within(dlg).getByTestId('rule-policy'), {
      target: { value: 'pause_after_days' },
    });
    fireEvent.change(within(dlg).getByTestId('rule-days'), { target: { value: '7' } });
    fireEvent.click(within(dlg).getByTestId('rule-save'));
    await within(dlg).findByText('Server: kept forever in 1.11.');
    const last = calls.filter((c) => c.method === 'PATCH').at(-1);
    expect(last?.body).toEqual({
      max_objects: 80,
      missing_policy: 'pause_after_days',
      missing_days: 7,
    });
    expect(Object.keys(last?.body as object)).not.toContain('keep_days');
  });

  it('preview 422 no_preview and objects 409 feature_disabled are explained', async () => {
    setup({
      over: (m, url) => {
        if (m === 'POST' && url === '/api/discovery-rules/1/preview') return err(422, 'no_preview');
        if (m === 'GET' && url.startsWith('/api/discovery-rules/1/objects?'))
          return err(409, 'feature_disabled');
        return undefined;
      },
    });
    await renderTab();
    fireEvent.click(within(await ruleRow('snmp_table')).getByTestId('rule-open'));
    const dlg = await screen.findByTestId('rule-dialog');
    await within(dlg).findByText('This feature is turned off.');
    fireEvent.click(within(dlg).getByTestId('rule-preview-btn'));
    await within(dlg).findByText('A preview is not available for this rule.');
  });

  it('the settings summary is read-only, read when opened, with where each key is edited', async () => {
    setup({
      over: (_m, url) => {
        if (url === '/api/settings/discovery-rules')
          return {
            status: 200,
            body: {
              items: [
                {
                  key: 'template_sync_interval_min',
                  value: 60,
                  default: 60,
                  min: 5,
                  max: 1440,
                  reason: null,
                  applies_to: ['snmp_table', 'snmp_interfaces'],
                },
                {
                  key: 'infra_set_max_instances',
                  value: 500,
                  default: 500,
                  min: 1,
                  max: 100000,
                  reason: null,
                  applies_to: ['instance_set'],
                },
              ],
            },
          };
        return undefined;
      },
    });
    await renderTab();
    const box = await screen.findByTestId('discovery-settings');
    expect(calls.some((c) => c.url === '/api/settings/discovery-rules')).toBe(false);
    fireEvent.click(within(box).getByText('Discovery limits'));
    (box as HTMLDetailsElement).open = true;
    fireEvent(box, new Event('toggle'));
    await within(box).findByText('Keep-in-sync interval (minutes)');
    expect(within(box).getByTestId('discovery-setting-api')).toHaveTextContent('settings API');
    expect(within(box).getByTestId('discovery-setting-link')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_set_max_instances',
    );
    expect(within(box).queryByRole('textbox')).toBeNull();
    expect(within(box).queryByRole('spinbutton')).toBeNull();
  });

  it('a viewer sees the rules read-only: no switch, add, run, preview or monitor selector', async () => {
    setup({
      role: 'viewer',
      rules: deviceRules({
        available: [
          {
            link_id: 41,
            template_id: 't41',
            template_name: { en: 'x', he: 'x' },
            kind: 'snmp_interfaces',
            name: { en: 'Interfaces', he: 'ממשקים' },
          },
        ],
      }),
      over: (m, url) => {
        if (m === 'GET' && url.startsWith('/api/discovery-rules/1/objects?'))
          return { status: 200, body: { rule_id: 1, items: [obj(1)], next_cursor: null } };
        return undefined;
      },
    });
    await renderTab();
    await waitForAuth('viewer');
    const table = await ruleRow('snmp_table');
    expect(screen.queryAllByRole('switch')).toHaveLength(0);
    expect(screen.queryByTestId('rule-add')).toBeNull();
    expect(screen.queryByTestId('rule-run')).toBeNull();
    expect(screen.queryByTestId('discovery-settings')).toBeNull();
    fireEvent.click(within(table).getByTestId('rule-open'));
    const dlg = await screen.findByTestId('rule-dialog');
    const row = await within(dlg).findByTestId('rule-object');
    expect(within(row).getByTestId('object-monitor').tagName).toBe('SPAN');
    expect(within(dlg).queryByTestId('rule-preview-btn')).toBeNull();
  });

  it('Hebrew: the rules, counts and the turn-on baseline note are in Hebrew', async () => {
    await i18n.changeLanguage('he');
    setup({ lang: 'he' });
    await renderTab();
    const table = await ruleRow('snmp_table');
    expect(within(table).getByText('טבלאות')).toBeInTheDocument();
    expect(within(table).getByTestId('rule-counts')).toHaveTextContent(
      '9 קיימים · 1 נעלמו · 8 מנוטרים · 1 מתעלמים',
    );
    const iface = await ruleRow('snmp_interfaces');
    fireEvent.click(within(iface).getByRole('switch', { name: 'שמירה מסונכרנת' }));
    const dlg = await screen.findByTestId('rule-turn-on');
    expect(within(dlg).getByTestId('rule-baseline-note')).toHaveTextContent('קו בסיס');
  });
});

describe('[1.11 H7] a rule of a paused link', () => {
  it('says it is paused and why (no "On", no switch, no "Run now"), en and he', async () => {
    setup({
      rules: deviceRules({
        rules: [
          { ...tableRule, link_paused: true, paused_reason: 'not_included' },
          { ...setRule, link_paused: true, paused_reason: 'paused' },
        ],
      }),
    });
    await renderTab();
    const table = await ruleRow('snmp_table');
    const st = within(table).getByTestId('rule-state');
    expect(st).toHaveTextContent('No longer included: paused and kept');
    expect(st).not.toHaveTextContent('On');
    expect(st.dataset.paused).toBe('not_included');
    expect(within(table).queryByRole('switch')).toBeNull();
    expect(within(table).queryByTestId('rule-run')).toBeNull();
    expect(within(table).getByTestId('rule-open')).toBeInTheDocument();
    const set = await ruleRow('instance_set');
    expect(within(set).getByTestId('rule-state')).toHaveTextContent(
      'Paused with its template link: not checked',
    );
    expect(within(set).getByTestId('rule-state')).not.toHaveTextContent('every collection');
    vi.unstubAllGlobals();
    document.body.innerHTML = '';
    setup({
      lang: 'he',
      rules: deviceRules({
        rules: [{ ...tableRule, link_paused: true, paused_reason: 'not_included' }],
      }),
    });
    await i18n.changeLanguage('he');
    await renderTab();
    const he = await ruleRow('snmp_table');
    expect(within(he).getByTestId('rule-state')).toHaveTextContent('כבר לא נכללת: מושהית ונשמרת');
  });
});
