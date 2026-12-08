// [infra-S1] S1-F3: the vCenter "VMware" card, contract-mocked (api.md § [infra-S1]): privilege
// state with check / accept (explicit step, digest + confirm literal, 409 privileges_changed) /
// withdraw (confirm), the permanent warning mark, hosts summary and confirm dialog, conditions
// settings with parameter ranges (and "alert on every power-off"), promotion rules (enable only after
// a preview of the current definition, 409 preview_required, RE2 errors, editing an enabled rule),
// feature OFF → no card and no request; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type {
  ConditionInfo,
  PromotionRule,
  PrivilegeReport,
  VsphereSource,
} from '../../../api/infraVsphere';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport, viewerUser } from '../../../test/dash';
import { AuthResolved, waitForAuth } from '../testAuth';
import { clickWhenReady } from '../../../test/race';
import { mkSource } from './__fixtures__/vms';
import { sourceWarning, VcenterCard, VcenterCards } from './VcenterCard';
import { conditionErrors } from './ConditionsSettings';
import { ruleBody, draftOf } from './PromotionRules';

const D1 = 'a'.repeat(64);
const D2 = 'b'.repeat(64);
const excess = (digest = D1, blocking = true): PrivilegeReport => ({
  state: 'excess',
  method: 'has_privilege_on_entities',
  excess: [{ privilege: 'Host.Config.Maintenance', entities: ['esx1'], more: 0 }],
  digest,
  checked_at: '2026-12-03T08:00:00Z',
  blocking,
  message_l10n: { en: '1 privilege beyond read.', he: 'הרשאה אחת מעבר לקריאה.' },
});
const src = (extra: Partial<VsphereSource> = {}): VsphereSource => ({
  ...mkSource(7, 'vc1.lab.test'),
  device_id: 70,
  ...extra,
});

const conditions: ConditionInfo[] = [
  {
    condition: 'power_off_unexpected',
    name: { en: 'Unexpected power-off', he: 'כיבוי לא צפוי' },
    enabled: true,
    params: { alert_every_power_off: false },
    param_defs: [
      {
        key: 'alert_every_power_off',
        type: 'boolean',
        min: null,
        max: null,
        unit: null,
        label: { en: 'Alert on every power-off', he: 'התראה על כל כיבוי' },
      },
    ],
    sensor_id: 900,
    objects: { down: 1, warning: 0 },
  },
  {
    condition: 'snapshot_age',
    name: { en: 'Old snapshot', he: 'תמונת מצב ישנה' },
    enabled: true,
    params: { warning_days: 3, down_days: 14 },
    param_defs: [
      {
        key: 'warning_days',
        type: 'integer',
        min: 1,
        max: 3650,
        unit: 'days',
        label: { en: 'Warning after', he: 'אזהרה אחרי' },
      },
      {
        key: 'down_days',
        type: 'integer',
        min: 1,
        max: 3650,
        unit: 'days',
        label: { en: 'Down after', he: 'תקול אחרי' },
      },
    ],
    sensor_id: 901,
    objects: { down: 0, warning: 4 },
  },
];

const rule = (extra: Partial<PromotionRule> = {}): PromotionRule => ({
  id: 3,
  binding_id: 7,
  name: 'Web servers',
  enabled: false,
  match: { folder: ['/Prod/Web'], power: ['on'] },
  group_id: 5,
  group_name: 'Web',
  templates: [],
  add_ping: true,
  sort_order: 0,
  definition_digest: D1,
  previewed: false,
  last_run_at: null,
  last_result: null,
  created_at: '2026-12-03T00:00:00Z',
  updated_at: '2026-12-03T00:00:00Z',
  ...extra,
});
const rulePreview = (digest = D1) => ({
  digest,
  matched: 12,
  already_devices: 2,
  would_promote: 9,
  over_cap: 1,
  cap: 200,
  claimed_by_earlier_rules: 0,
  tags_available: true,
  sample: [{ object_id: 1, name: 'web01', folder_path: '/Prod/Web', power: 'on' }],
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(
  o: {
    on?: boolean;
    role?: 'admin' | 'viewer';
    lang?: 'en' | 'he';
    source?: VsphereSource;
    rules?: PromotionRule[];
  },
  over?: Over,
) {
  return (m: string, url: string, body: unknown) => {
    const x = over?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: {
          user: { ...(o.role === 'viewer' ? viewerUser : adminUser), language: o.lang ?? 'en' },
        },
      };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: {
          default_language: o.lang ?? 'en',
          features: { infra_virtualization: o.on ?? true },
        },
      };
    if (url === '/api/infra/vsphere') return { status: 200, body: { items: [o.source ?? src()] } };
    if (url === '/api/infra/vsphere/7' && m === 'GET')
      return { status: 200, body: o.source ?? src() };
    if (url === '/api/infra/vsphere/7/conditions')
      return { status: 200, body: { items: conditions } };
    if (url === '/api/infra/vsphere/7/promotion-rules' && m === 'GET')
      return { status: 200, body: { items: o.rules ?? [] } };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: { items: [{ id: 'linux_ssh', name: 'Linux (SSH)', schema: 2 }] },
      };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: { groups: [{ id: 5, name: 'Web', children: [], devices: [] }], ungrouped: [] },
      };
    return undefined;
  };
}
const posts = (calls: Call[], path: string, method = 'POST') =>
  calls.filter((c) => c.method === method && c.url === path);

/**
 * The card renders at once from `initial`, but every admin control (check / accept / withdraw,
 * confirm hosts, conditions, rule actions) waits for `isAdmin`: wait until the session is known
 * (../testAuth.tsx). Root cause of a one-off "Unable to find vc-accept" (2026-12-06), see
 * docs/dev/infra-team.md "Open test issues".
 */
async function renderCard(source = src()) {
  const r = render(
    <DashWrap>
      <VcenterCard initial={source} />
      <AuthResolved />
    </DashWrap>,
  );
  await waitForAuth();
  return r;
}

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S1] S1-F3 pure parts', () => {
  it('warning mark from the source', () => {
    expect(sourceWarning(src())).toBeNull();
    expect(sourceWarning(src({ privileges: excess() }))).toBeNull(); // blocked: not collecting, no mark yet
    expect(
      sourceWarning(
        src({
          privileges: excess(),
          risk: {
            accepted: true,
            accepted_at: 'x',
            accepted_by: 'admin',
            digest: D1,
            current: true,
          },
        }),
      ),
    ).toBe('excess_privileges_accepted');
    expect(sourceWarning(src({ privileges: excess(D1, false) }))).toBe('excess_privileges');
    expect(sourceWarning(src({ privileges: { ...excess(), state: 'unknown', excess: [] } }))).toBe(
      'privileges_unknown',
    );
  });

  it('condition parameter ranges and down ≥ warning', () => {
    const c = conditions[1];
    expect(conditionErrors(c, { warning_days: '3', down_days: '14' })).toEqual({});
    expect(Object.keys(conditionErrors(c, { warning_days: '0', down_days: '14' }))).toEqual([
      'warning_days',
    ]);
    expect(Object.keys(conditionErrors(c, { warning_days: '3', down_days: '3651' }))).toEqual([
      'down_days',
    ]);
    expect(conditionErrors(c, { warning_days: '10', down_days: '5' }).down_days.key).toBe(
      's1.condset.orderErr',
    );
  });

  it('rule body: at least one condition, a group, lists split by line', () => {
    expect(ruleBody({ ...draftOf(null), name: 'x', groupId: 5 })).toBeNull();
    expect(
      ruleBody({
        ...draftOf(null),
        name: 'x',
        groupId: 5,
        folders: '/A\n\n /B ',
        power: ['off', 'on'],
      }),
    ).toEqual({
      name: 'x',
      match: { folder: ['/A', '/B'], power: ['on', 'off'] },
      group_id: 5,
      templates: [],
      add_ping: true,
      sort_order: 0,
    });
  });
});

describe('[infra-S1] S1-F3 card: status and privileges', () => {
  it('feature OFF: no card and no vSphere request', async () => {
    const calls = mockFetch(routes({ on: false }));
    render(
      <DashWrap>
        <VcenterCards deviceId={70} />
      </DashWrap>,
    );
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('vc-card')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/infra/'))).toBe(false);
  });

  it('ON: only the sources of this device; version, counts, link to the filtered VM list', async () => {
    mockFetch(routes({}));
    render(
      <DashWrap>
        <VcenterCards deviceId={70} />
      </DashWrap>,
    );
    const card = await screen.findByTestId('vc-card');
    expect(card).toHaveTextContent('vCenter Server');
    expect(within(card).getByTestId('vc-counts')).toHaveTextContent(
      '10 VMs (0 promoted, 0 removed), 0 templates (0 removed), 3 hosts',
    );
    expect(screen.getByTestId('vc-open-list')).toHaveAttribute('href', '/infra/vms?source=7');
  });

  it('excess: accept needs the explicit step and sends the digest + confirm literal; the mark stays', async () => {
    const accepted = src({
      privileges: excess(D1, false),
      risk: {
        accepted: true,
        accepted_at: '2026-12-03T09:00:00Z',
        accepted_by: 'admin',
        digest: D1,
        current: true,
      },
    });
    const calls = mockFetch(
      routes({ source: src({ privileges: excess() }) }, (m, url) =>
        m === 'POST' && url === '/api/infra/vsphere/7/privileges/accept'
          ? { status: 200, body: accepted }
          : undefined,
      ),
    );
    await renderCard(src({ privileges: excess() }));
    expect(await screen.findByTestId('vs-priv-blocking')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('vc-accept'));
    const dlg = await screen.findByTestId('vc-accept-dialog');
    const go = within(dlg).getByTestId('vc-accept-do') as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    fireEvent.click(
      within(dlg).getByRole('checkbox', { name: 'I accept the risk for exactly these privileges' }),
    );
    expect(go.disabled).toBe(false);
    fireEvent.click(go);
    await waitFor(() => expect(screen.queryByTestId('vc-accept-dialog')).toBeNull());
    expect(posts(calls, '/api/infra/vsphere/7/privileges/accept')[0].body).toEqual({
      digest: D1,
      confirm: 'accept_risk',
    });
    const mark = await screen.findByTestId('vc-mark');
    expect(mark).toHaveAttribute('data-mark', 'excess_privileges_accepted');
    expect(
      screen.getByText('Account with more than read rights (risk accepted)'),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('vc-accept')).toBeNull();
    expect(screen.getByTestId('vc-withdraw')).toBeInTheDocument();
  });

  it('accept answered 409 privileges_changed: the source is read again, the step must be given again', async () => {
    let reads = 0;
    const calls = mockFetch(
      routes({}, (m, url) => {
        if (m === 'POST' && url === '/api/infra/vsphere/7/privileges/accept')
          return {
            status: 409,
            body: {
              error: { code: 'privileges_changed', message: 'x', details: [{ digest: D2 }] },
            },
          };
        if (m === 'GET' && url === '/api/infra/vsphere/7') {
          reads++;
          return { status: 200, body: src({ privileges: excess(reads > 0 ? D2 : D1) }) };
        }
        return undefined;
      }),
    );
    await renderCard(src({ privileges: excess() }));
    fireEvent.click(await screen.findByTestId('vc-accept'));
    const dlg = await screen.findByTestId('vc-accept-dialog');
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('vc-accept-do'));
    expect(await within(dlg).findByTestId('vc-accept-changed')).toBeInTheDocument();
    expect((within(dlg).getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
    await waitFor(() => expect(reads).toBeGreaterThan(0));
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('vc-accept-do'));
    await waitFor(() =>
      expect(posts(calls, '/api/infra/vsphere/7/privileges/accept')).toHaveLength(2),
    );
    expect(posts(calls, '/api/infra/vsphere/7/privileges/accept')[1].body).toEqual({
      digest: D2,
      confirm: 'accept_risk',
    });
  });

  it('withdraw asks first, then DELETE', async () => {
    const accepted = src({
      privileges: excess(D1, false),
      risk: {
        accepted: true,
        accepted_at: '2026-12-03T09:00:00Z',
        accepted_by: 'admin',
        digest: D1,
        current: true,
      },
    });
    const calls = mockFetch(
      routes({ source: accepted }, (m, url) =>
        m === 'DELETE' && url === '/api/infra/vsphere/7/privileges/accept'
          ? { status: 200, body: src({ privileges: excess() }) }
          : undefined,
      ),
    );
    await renderCard(accepted);
    fireEvent.click(await screen.findByTestId('vc-withdraw'));
    const dlg = await screen.findByTestId('vc-withdraw-dialog');
    expect(posts(calls, '/api/infra/vsphere/7/privileges/accept', 'DELETE')).toHaveLength(0);
    fireEvent.click(within(dlg).getByTestId('vc-withdraw-do'));
    await waitFor(() =>
      expect(posts(calls, '/api/infra/vsphere/7/privileges/accept', 'DELETE')).toHaveLength(1),
    );
    expect(await screen.findByTestId('vc-accept')).toBeInTheDocument();
  });

  it('viewers: no check / accept / withdraw / confirm hosts / rule actions', async () => {
    mockFetch(routes({ role: 'viewer', rules: [rule()] }));
    await renderCard(src({ privileges: excess() }));
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    await screen.findByTestId('vc-rule');
    expect(screen.queryByTestId('vc-check')).toBeNull();
    expect(screen.queryByTestId('vc-accept')).toBeNull();
    expect(screen.queryByTestId('vc-hosts-confirm')).toBeNull();
    expect(screen.queryByTestId('vc-rule-enable')).toBeNull();
    expect(screen.queryByTestId('vc-rule-add')).toBeNull();
  });
});

describe('[1.9] owner round §4: templates counted apart on the card', () => {
  const withTpl = () =>
    src({
      counts: {
        vm: 205,
        template: 6,
        host: 3,
        cluster: 1,
        datastore: 2,
        removed_vm: 1,
        removed_template: 2,
        promoted_vm: 4,
      },
    });

  it('en: VMs without templates, the templates and their removed count beside them', async () => {
    mockFetch(routes({ source: withTpl() }));
    render(
      <DashWrap>
        <VcenterCards deviceId={70} />
      </DashWrap>,
    );
    const counts = await screen.findByTestId('vc-counts');
    expect(counts).toHaveTextContent(
      '205 VMs (4 promoted, 1 removed), 6 templates (2 removed), 3 hosts, 1 clusters, 2 datastores',
    );
  });

  it('he: תבניות beside the VM count', async () => {
    await i18n.changeLanguage('he');
    mockFetch(routes({ source: withTpl(), lang: 'he' }));
    render(
      <DashWrap>
        <VcenterCards deviceId={70} />
      </DashWrap>,
    );
    const counts = await screen.findByTestId('vc-counts');
    await waitFor(() =>
      expect(counts).toHaveTextContent(
        '205 מכונות וירטואליות (4 הפכו להתקן, 1 הוסרו), 6 תבניות (2 הוסרו), 3 שרתים מארחים',
      ),
    );
  });

  it('an older server without the template keys: 0 templates', async () => {
    mockFetch(routes({}));
    render(
      <DashWrap>
        <VcenterCards deviceId={70} />
      </DashWrap>,
    );
    expect(await screen.findByTestId('vc-counts')).toHaveTextContent('0 templates (0 removed)');
  });
});

describe('[infra-S1] S1-F3 hosts and conditions', () => {
  it('hosts: summary and limit; confirm dialog sends group, auto-add and overrides', async () => {
    const calls = mockFetch(
      routes({}, (m, url) => {
        if (url === '/api/infra/vsphere/7/hosts/preview')
          return {
            status: 200,
            body: {
              items: [
                {
                  object_id: 1,
                  ref: 'host-1',
                  name: 'esx1',
                  cluster: 'C',
                  connection: 'connected',
                  mgmt_ip: '10.0.0.1',
                  version: '8.0.3',
                  device_id: null,
                  match: null,
                  ambiguous: false,
                  proposed: 'create',
                  over_cap: false,
                },
              ],
              total: 1,
              would_create: 1,
              would_link: 0,
              over_cap: 0,
              cap: 200,
            },
          };
        if (m === 'POST' && url === '/api/infra/vsphere/7/hosts/confirm')
          return {
            status: 200,
            body: { created: 0, linked: 0, skipped: 1, over_cap: 0, source: src() },
          };
        return undefined;
      }),
    );
    const s = src({ hosts: { ...src().hosts, not_added_limit: 2, cap: 3 } });
    await renderCard(s);
    expect(await screen.findByTestId('vc-hosts-summary')).toHaveTextContent(
      '3 host devices in ESXi',
    );
    expect(screen.getByTestId('vc-hosts-limit')).toHaveTextContent('2 hosts not added (limit 3).');
    fireEvent.click(screen.getByTestId('vc-hosts-confirm'));
    const dlg = await screen.findByTestId('vc-hosts-dialog');
    const row = await within(dlg).findByTestId('vs-bind-host');
    fireEvent.change(within(row).getByRole('combobox'), { target: { value: 'skip' } });
    await within(within(dlg).getByTestId('vs-bind-group')).findByRole('option', { name: 'Web' });
    fireEvent.change(within(within(dlg).getByTestId('vs-bind-group')).getByRole('combobox'), {
      target: { value: '5' },
    });
    fireEvent.click(within(dlg).getByTestId('vc-hosts-do'));
    await waitFor(() => expect(posts(calls, '/api/infra/vsphere/7/hosts/confirm')).toHaveLength(1));
    expect(posts(calls, '/api/infra/vsphere/7/hosts/confirm')[0].body).toEqual({
      group_id: 5,
      auto_add: true,
      overrides: { 'host-1': 'skip' },
    });
  });

  it('conditions: switch, "alert on every power-off", ranges block saving, server 422 on its field', async () => {
    const calls = mockFetch(
      routes({}, (m, url, body) => {
        if (m !== 'PUT') return undefined;
        if (url === '/api/infra/vsphere/7/conditions/snapshot_age')
          return {
            status: 422,
            body: {
              error: {
                code: 'validation_error',
                message: 'x',
                details: [
                  { loc: ['body', 'params', 'down_days'], msg: 'down_days must be ≥ warning_days' },
                ],
              },
            },
          };
        if (url === '/api/infra/vsphere/7/conditions/power_off_unexpected') {
          const b = body as { enabled?: boolean; params?: Record<string, boolean> };
          return {
            status: 200,
            body: {
              ...conditions[0],
              enabled: b.enabled ?? true,
              params: b.params ?? conditions[0].params,
            },
          };
        }
        return undefined;
      }),
    );
    await renderCard();
    const rows = await screen.findAllByTestId('vc-cond');
    // the owner's switch: alert on every power-off (decision 3)
    fireEvent.click(within(rows[0]).getByRole('checkbox', { name: 'Alert on every power-off' }));
    fireEvent.click(within(rows[0]).getByTestId('vc-cond-save'));
    await waitFor(() =>
      expect(
        posts(calls, '/api/infra/vsphere/7/conditions/power_off_unexpected', 'PUT')[0]?.body,
      ).toEqual({
        params: { alert_every_power_off: true },
      }),
    );
    // the switch is disabled while that save is in flight (the PUT is recorded when it starts):
    // click it once the save has answered, as a user can
    await waitFor(() => expect(within(rows[0]).getByRole('switch')).toBeEnabled());
    fireEvent.click(within(rows[0]).getByRole('switch'));
    await waitFor(() =>
      expect(
        posts(calls, '/api/infra/vsphere/7/conditions/power_off_unexpected', 'PUT')[1]?.body,
      ).toEqual({
        enabled: false,
      }),
    );
    // ranges
    const inputs = within(rows[1]).getAllByRole('spinbutton');
    fireEvent.change(inputs[0], { target: { value: '0' } });
    expect(within(rows[1]).getByTestId('vc-cond-error')).toHaveTextContent(
      'Must be from 1 to 3650.',
    );
    expect((within(rows[1]).getByTestId('vc-cond-save') as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(inputs[0], { target: { value: '20' } });
    expect(within(rows[1]).getByTestId('vc-cond-error')).toHaveTextContent(
      'Must not be below “Warning after”.',
    );
    fireEvent.change(inputs[1], { target: { value: '30' } });
    expect(within(rows[1]).queryByTestId('vc-cond-error')).toBeNull();
    fireEvent.click(within(rows[1]).getByTestId('vc-cond-save'));
    expect(
      await within(rows[1]).findByText('down_days must be ≥ warning_days'),
    ).toBeInTheDocument();
  });
});

describe('[infra-S1] S1-F3 promotion rules', () => {
  it('enable is disabled until a preview of the current definition; then sends its digest', async () => {
    const calls = mockFetch(
      routes({ rules: [rule()] }, (m, url) => {
        if (m === 'POST' && url === '/api/infra/vsphere/7/promotion-rules/3/preview')
          return { status: 200, body: rulePreview(D1) };
        if (m === 'PATCH' && url === '/api/infra/vsphere/7/promotion-rules/3')
          return { status: 200, body: rule({ enabled: true }) };
        return undefined;
      }),
    );
    await renderCard();
    const row = await screen.findByTestId('vc-rule');
    const enable = within(row).getByTestId('vc-rule-enable') as HTMLButtonElement;
    expect(enable.disabled).toBe(true);
    fireEvent.click(within(row).getByTestId('vc-rule-preview-run'));
    const pv = await within(row).findByTestId('vc-rule-preview');
    expect(pv).toHaveTextContent('12 VMs match: 9 would become devices, 2 already are');
    expect(within(row).getByTestId('vc-rule-preview-cap')).toHaveTextContent(
      '1 are over the limit of 200',
    );
    expect(enable.disabled).toBe(false);
    fireEvent.click(enable);
    await waitFor(() =>
      expect(posts(calls, '/api/infra/vsphere/7/promotion-rules/3', 'PATCH')).toHaveLength(1),
    );
    expect(posts(calls, '/api/infra/vsphere/7/promotion-rules/3', 'PATCH')[0].body).toEqual({
      enabled: true,
      preview_digest: D1,
    });
  });

  it('a preview of another definition (changed meanwhile) does not enable; 409 preview_required is said', async () => {
    let patched = 0;
    mockFetch(
      routes({ rules: [rule()] }, (m, url) => {
        if (m === 'POST' && url === '/api/infra/vsphere/7/promotion-rules/3/preview')
          return { status: 200, body: rulePreview(D2) };
        if (m === 'PATCH') {
          patched++;
          return {
            status: 409,
            body: { error: { code: 'preview_required', message: 'x', details: null } },
          };
        }
        return undefined;
      }),
    );
    await renderCard();
    const row = await screen.findByTestId('vc-rule');
    fireEvent.click(within(row).getByTestId('vc-rule-preview-run'));
    await within(row).findByTestId('vc-rule-preview');
    // the preview's digest is not the stored definition's: still not allowed
    expect((within(row).getByTestId('vc-rule-enable') as HTMLButtonElement).disabled).toBe(true);
    expect(patched).toBe(0);
  });

  it('409 preview_required on enable: the note, the preview cleared', async () => {
    mockFetch(
      routes({ rules: [rule()] }, (m, url) => {
        if (m === 'POST' && url === '/api/infra/vsphere/7/promotion-rules/3/preview')
          return { status: 200, body: rulePreview(D1) };
        if (m === 'PATCH')
          return {
            status: 409,
            body: { error: { code: 'preview_required', message: 'x', details: null } },
          };
        return undefined;
      }),
    );
    await renderCard();
    const row = await screen.findByTestId('vc-rule');
    fireEvent.click(within(row).getByTestId('vc-rule-preview-run'));
    await within(row).findByTestId('vc-rule-preview');
    fireEvent.click(within(row).getByTestId('vc-rule-enable'));
    expect(await within(row).findByTestId('vc-rule-preview-required')).toBeInTheDocument();
    expect(within(row).queryByTestId('vc-rule-preview')).toBeNull();
    expect((within(row).getByTestId('vc-rule-enable') as HTMLButtonElement).disabled).toBe(true);
  });

  it('new rule: saved off; RE2 error from the server shown on the pattern', async () => {
    let n = 0;
    const calls = mockFetch(
      routes({}, (m, url) => {
        if (m === 'POST' && url === '/api/infra/vsphere/7/promotion-rules') {
          n++;
          return n === 1
            ? {
                status: 422,
                body: {
                  error: {
                    code: 'validation_error',
                    message: 'x',
                    details: [
                      { loc: ['body', 'match', 'name_regex'], msg: 'invalid regex: missing )' },
                    ],
                  },
                },
              }
            : { status: 201, body: rule() };
        }
        return undefined;
      }),
    );
    await renderCard();
    fireEvent.click(await screen.findByTestId('vc-rule-add'));
    const dlg = await screen.findByTestId('vc-rule-form');
    const save = within(dlg).getByTestId('vc-rule-form-save') as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(within(dlg).getByTestId('vc-rule-name'), { target: { value: 'Web' } });
    expect(within(dlg).getByTestId('vc-rule-nocond')).toBeInTheDocument();
    fireEvent.change(within(dlg).getByTestId('vc-rule-regex'), { target: { value: '^web(' } });
    await within(within(dlg).getByTestId('vc-rule-group')).findByRole('option', { name: 'Web' });
    fireEvent.change(within(within(dlg).getByTestId('vc-rule-group')).getByRole('combobox'), {
      target: { value: '5' },
    });
    fireEvent.click(await within(dlg).findByRole('checkbox', { name: 'Linux (SSH)' }));
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    expect(await within(dlg).findByTestId('vc-rule-err-name_regex')).toHaveTextContent(
      'invalid regex: missing )',
    );
    fireEvent.change(within(dlg).getByTestId('vc-rule-regex'), { target: { value: '^web' } });
    fireEvent.click(save);
    await waitFor(() => expect(screen.queryByTestId('vc-rule-form')).toBeNull());
    expect(posts(calls, '/api/infra/vsphere/7/promotion-rules')[1].body).toEqual({
      name: 'Web',
      match: { name_regex: '^web' },
      group_id: 5,
      templates: ['linux_ssh'],
      add_ping: true,
      sort_order: 0,
    });
  });

  it('editing an enabled rule’s definition needs a preview of the new definition, whose digest is sent', async () => {
    const calls = mockFetch(
      routes({ rules: [rule({ enabled: true, previewed: true })] }, (m, url) => {
        if (m === 'POST' && url === '/api/infra/vsphere/7/promotion-rules/preview')
          return { status: 200, body: rulePreview(D2) };
        if (m === 'PATCH') return { status: 200, body: rule({ enabled: true }) };
        return undefined;
      }),
    );
    await renderCard();
    fireEvent.click(await screen.findByTestId('vc-rule-edit'));
    const dlg = await screen.findByTestId('vc-rule-form');
    const save = within(dlg).getByTestId('vc-rule-form-save') as HTMLButtonElement;
    // the name alone is not part of the definition: no preview needed
    fireEvent.change(within(dlg).getByTestId('vc-rule-name'), { target: { value: 'Web 2' } });
    expect(save.disabled).toBe(false);
    fireEvent.change(within(dlg).getByTestId('vc-rule-folders'), {
      target: { value: '/Prod/Web\n/Prod/App' },
    });
    expect(save.disabled).toBe(true);
    expect(within(dlg).getByTestId('vc-rule-needs-preview')).toBeInTheDocument();
    fireEvent.click(within(dlg).getByTestId('vc-rule-form-preview'));
    await within(dlg).findByTestId('vc-rule-preview');
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    await waitFor(() =>
      expect(posts(calls, '/api/infra/vsphere/7/promotion-rules/3', 'PATCH')).toHaveLength(1),
    );
    expect(posts(calls, '/api/infra/vsphere/7/promotion-rules/3', 'PATCH')[0].body).toMatchObject({
      name: 'Web 2',
      match: { folder: ['/Prod/Web', '/Prod/App'], power: ['on'] },
      preview_digest: D2,
    });
  });

  // stale-closure regressions (see src/test/race.ts): a click right after the preview arrives
  it('Enable right after the rule preview arrives sends that preview digest', async () => {
    const calls = mockFetch(
      routes({ rules: [rule()] }, (m, url) => {
        if (m === 'POST' && url === '/api/infra/vsphere/7/promotion-rules/3/preview')
          return { status: 200, body: rulePreview(D1) };
        if (m === 'PATCH' && url === '/api/infra/vsphere/7/promotion-rules/3')
          return { status: 200, body: rule({ enabled: true }) };
        return undefined;
      }),
    );
    await renderCard();
    const row = await screen.findByTestId('vc-rule');
    const enable = () => within(row).getByTestId('vc-rule-enable') as HTMLButtonElement;
    const clicked = clickWhenReady(() => !enable().disabled, enable);
    fireEvent.click(within(row).getByTestId('vc-rule-preview-run'));
    await clicked;
    await waitFor(() =>
      expect(posts(calls, '/api/infra/vsphere/7/promotion-rules/3', 'PATCH')).toHaveLength(1),
    );
    expect(posts(calls, '/api/infra/vsphere/7/promotion-rules/3', 'PATCH')[0].body).toEqual({
      enabled: true,
      preview_digest: D1,
    });
  });

  it('Save right after the edited definition’s preview arrives sends its digest', async () => {
    const calls = mockFetch(
      routes({ rules: [rule({ enabled: true, previewed: true })] }, (m, url) => {
        if (m === 'POST' && url === '/api/infra/vsphere/7/promotion-rules/preview')
          return { status: 200, body: rulePreview(D2) };
        if (m === 'PATCH') return { status: 200, body: rule({ enabled: true }) };
        return undefined;
      }),
    );
    await renderCard();
    fireEvent.click(await screen.findByTestId('vc-rule-edit'));
    const dlg = await screen.findByTestId('vc-rule-form');
    fireEvent.change(within(dlg).getByTestId('vc-rule-folders'), {
      target: { value: '/Prod/Web\n/Prod/App' },
    });
    const save = () => within(dlg).getByTestId('vc-rule-form-save') as HTMLButtonElement;
    expect(save().disabled).toBe(true);
    const clicked = clickWhenReady(() => !save().disabled, save);
    fireEvent.click(within(dlg).getByTestId('vc-rule-form-preview'));
    await clicked;
    await waitFor(() =>
      expect(posts(calls, '/api/infra/vsphere/7/promotion-rules/3', 'PATCH')).toHaveLength(1),
    );
    expect(posts(calls, '/api/infra/vsphere/7/promotion-rules/3', 'PATCH')[0].body).toMatchObject({
      preview_digest: D2,
    });
  });

  it('delete asks first and says devices are kept', async () => {
    const calls = mockFetch(
      routes({ rules: [rule()] }, (m, url) =>
        m === 'DELETE' && url === '/api/infra/vsphere/7/promotion-rules/3'
          ? { status: 204 }
          : undefined,
      ),
    );
    await renderCard();
    fireEvent.click(await screen.findByTestId('vc-rule-delete'));
    expect(await screen.findByText('Devices the rule created are kept.')).toBeInTheDocument();
    expect(posts(calls, '/api/infra/vsphere/7/promotion-rules/3', 'DELETE')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() =>
      expect(posts(calls, '/api/infra/vsphere/7/promotion-rules/3', 'DELETE')).toHaveLength(1),
    );
  });
});

describe('[infra-S1] S1-F3 Hebrew, phone', () => {
  it('the card in Hebrew at 390 px', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    mockFetch(routes({ lang: 'he', rules: [rule()] }));
    await renderCard(src({ privileges: excess() }));
    expect(await screen.findByText('כללי הפיכה להתקן')).toBeInTheDocument();
    expect(screen.getByTestId('vs-priv-state')).toHaveTextContent('יותר מהרשאות קריאה');
    expect(screen.getByTestId('vc-accept')).toHaveTextContent('אישור הסיכון');
    expect(await screen.findByText('תמונת מצב ישנה')).toBeInTheDocument();
  });
});
