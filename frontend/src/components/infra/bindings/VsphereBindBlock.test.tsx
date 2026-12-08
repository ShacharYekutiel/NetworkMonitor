// [infra-S1] S1-F2: the bind dialog's `vsphere` block, contract-mocked (api.md § [infra-S1]
// `BindingPreview.vsphere`, apply body `vsphere`): each privilege state, the explicit accept step
// sends the preview's digest, 409 privileges_changed reads the preview again, host choices → body,
// the cap line, conditions switches with "would flag now" counts, the alarm exclude list as a
// template parameter, he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { BindingPreview } from '../../../api/infra';
import type { HostPreviewItem, PrivilegeReport, VspherePreview } from '../../../api/infraVsphere';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { clickWhenReady } from '../../../test/race';
import { BindingsTab } from './BindingsTab';
import { initialVsphereChoice, vsphereBindBody } from './VsphereBindBlock';

const DIGEST = 'f'.repeat(64);
const DIGEST2 = '1'.repeat(64);
const priv = (extra: Partial<PrivilegeReport> = {}): PrivilegeReport => ({
  state: 'read_only',
  method: 'has_privilege_on_entities',
  excess: [],
  digest: null,
  checked_at: null,
  blocking: false,
  message_l10n: { en: 'Read rights only.', he: 'הרשאות קריאה בלבד.' },
  ...extra,
});
const excess = (digest = DIGEST) =>
  priv({
    state: 'excess',
    blocking: true,
    digest,
    excess: [{ privilege: 'VirtualMachine.Interact.PowerOff', entities: ['DC1'], more: 0 }],
    message_l10n: { en: '1 privilege beyond read.', he: 'הרשאה אחת מעבר לקריאה.' },
  });

const host = (ref: string, extra: Partial<HostPreviewItem> = {}): HostPreviewItem => ({
  object_id: Number(ref.split('-')[1]),
  ref,
  name: `esx${ref.split('-')[1]}.lab.test`,
  cluster: 'Prod',
  connection: 'connected',
  mgmt_ip: `10.1.0.${ref.split('-')[1]}`,
  version: '8.0.3',
  device_id: null,
  match: null,
  ambiguous: false,
  proposed: 'create',
  over_cap: false,
  ...extra,
});
const vsPreview = (extra: Partial<VspherePreview> = {}): VspherePreview => ({
  about: {
    api_type: 'VirtualCenter',
    version: '8.0.3',
    build: '24022515',
    product: 'VMware vCenter Server',
  },
  privileges: priv(),
  hosts: {
    items: [
      host('host-1'),
      host('host-2', {
        match: { device_id: 40, device_name: 'esx2-old', by: 'address' },
        proposed: 'link',
      }),
      host('host-3', { ambiguous: true }),
      host('host-4', { device_id: 44, proposed: 'existing' }),
      host('host-5', { over_cap: true }),
    ],
    total: 5,
    would_create: 2,
    would_link: 1,
    over_cap: 1,
    cap: 4,
  },
  conditions: [
    {
      condition: 'power_off_unexpected',
      name: { en: 'Unexpected power-off', he: 'כיבוי לא צפוי' },
      enabled: true,
      params: { alert_every_power_off: false },
      param_defs: [],
      sensor_id: null,
      objects: { down: 2, warning: 0 },
    },
    {
      condition: 'snapshot_age',
      name: { en: 'Old snapshot', he: 'תמונת מצב ישנה' },
      enabled: false,
      params: { warning_days: 7, down_days: 30 },
      param_defs: [],
      sensor_id: null,
      objects: { down: 0, warning: 0 },
    },
  ],
  tags_available: false,
  inventory: { vm: 812, template: 6, host: 5, cluster: 1, datastore: 6 },
  ...extra,
});
const bindPreview = (vs: VspherePreview): BindingPreview => ({
  template_id: 'vmware_vcenter',
  template_version: 1,
  params: {},
  detected_version: '8.0.3',
  version_status: 'supported',
  infra_kind_change: null,
  queries: [],
  sensors: [],
  sets: [],
  views: [],
  dashboards: [],
  collection_status_sensor: true,
  warnings: [],
  vsphere: vs,
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(over: Over, lang: 'en' | 'he' = 'en') {
  return (m: string, url: string, body: unknown) => {
    const o = over(m, url, body);
    if (o) return o;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_virtualization: true } },
      };
    if (url.startsWith('/api/devices/7/bindings') && m === 'GET')
      return { status: 200, body: { items: [] } };
    if (url === '/api/device-templates/vmware_vcenter')
      return {
        status: 200,
        body: {
          id: 'vmware_vcenter',
          name: { en: 'VMware vCenter', he: 'VMware vCenter' },
          params: [
            {
              key: 'alarm_exclude',
              type: 'string_list',
              label: { en: 'Alarms not alerted', he: 'התראות vCenter שלא מתריעות' },
              default: ['alarm.HostCPUUsageAlarm'],
            },
          ],
          queries: [],
          views: [],
          instance_sets: [],
          sensors: [],
        },
      };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: { items: [{ id: 'vmware_vcenter', name: 'VMware vCenter', schema: 2 }] },
      };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: { groups: [{ id: 5, name: 'ESXi hosts', children: [], devices: [] }], ungrouped: [] },
      };
    return undefined;
  };
}

const applyCalls = (calls: Call[]) =>
  calls.filter(
    (c) =>
      c.method === 'POST' &&
      c.url === '/api/devices/7/bindings' &&
      !(c.body as { dry_run: boolean }).dry_run,
  );
const dryCalls = (calls: Call[]) =>
  calls.filter(
    (c) =>
      c.method === 'POST' &&
      c.url === '/api/devices/7/bindings' &&
      (c.body as { dry_run: boolean }).dry_run,
  );

async function openPreview() {
  fireEvent.click(await screen.findByTestId('bind-open'));
  const dlg = await screen.findByTestId('bind-dialog');
  const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
  await waitFor(() => expect(sel.options.length).toBe(2));
  fireEvent.change(sel, { target: { value: 'vmware_vcenter' } });
  await within(dlg).findByText(/Alarms not alerted/);
  await waitFor(() =>
    expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(false),
  );
  fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
  await within(dlg).findByTestId('vs-bind');
  return dlg;
}

async function render(_lang: 'en' | 'he' = 'en') {
  return rtlRender(
    <DashWrap>
      <BindingsTab deviceId={7} />
    </DashWrap>,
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

describe('[infra-S1] S1-F2 body', () => {
  it('defaults: hosts proposed, nothing overridden, no conditions changed, no acceptance', () => {
    const p = vsPreview();
    const c = { ...initialVsphereChoice(p), groupId: 5 };
    expect(vsphereBindBody(p, c)).toEqual({ hosts: { group_id: 5, auto_add: true } });
    // without a group (or "not now") the hosts are confirmed later
    expect(vsphereBindBody(p, { ...c, hostsNow: false })).toEqual({ hosts: null });
    // standalone ESXi: no hosts key at all
    expect(vsphereBindBody(vsPreview({ hosts: null }), c)).toEqual({});
  });

  it('overrides only where they differ and are allowed; acceptance only for excess with its digest', () => {
    const p = vsPreview({ privileges: excess() });
    const c = {
      ...initialVsphereChoice(p),
      groupId: 5,
      acceptRisk: true,
      overrides: {
        'host-1': 'skip' as const,
        'host-2': 'link' as const, // = proposal
        'host-3': 'link' as const, // ambiguous: link not allowed
      },
      conditions: { snapshot_age: true, power_off_unexpected: true },
    };
    expect(vsphereBindBody(p, c)).toEqual({
      conditions: { snapshot_age: true },
      hosts: { group_id: 5, auto_add: true, overrides: { 'host-1': 'skip' } },
      accept_risk_digest: DIGEST,
    });
    expect(vsphereBindBody(vsPreview(), c).accept_risk_digest).toBeUndefined();
  });
});

describe('[infra-S1] S1-F2 bind dialog', () => {
  it('read-only account: version, inventory, no accept step; host list and choices; cap line; conditions', async () => {
    const calls = mockFetch(
      routes((m, url, body) =>
        m === 'POST' && url === '/api/devices/7/bindings'
          ? (body as { dry_run: boolean }).dry_run
            ? { status: 200, body: bindPreview(vsPreview()) }
            : { status: 201, body: { id: 1 } }
          : undefined,
      ),
    );
    await render();
    const dlg = await openPreview();
    expect(within(dlg).getByTestId('vs-bind-about')).toHaveTextContent(
      'VMware vCenter Server 8.0.3',
    );
    expect(within(dlg).getByTestId('vs-bind-inventory')).toHaveTextContent(
      'Found 812 virtual machines, 6 templates, 5 hosts',
    );
    expect(within(dlg).getByTestId('vs-bind-notags')).toBeInTheDocument();
    expect(within(dlg).getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'read_only');
    expect(within(dlg).queryByTestId('vs-bind-accept')).toBeNull();

    const rows = within(dlg).getAllByTestId('vs-bind-host');
    const choicesOf = (i: number) =>
      [
        ...((within(rows[i]).queryByTestId('vs-bind-host-choice') as HTMLSelectElement | null)
          ?.options ?? []),
      ].map((o) => o.value);
    expect(choicesOf(0)).toEqual(['create', 'skip']);
    expect(choicesOf(1)).toEqual(['link', 'create', 'skip']);
    expect(within(rows[1]).getByRole('combobox')).toHaveDisplayValue('Link to esx2-old');
    expect(within(rows[2]).getByTestId('vs-bind-ambiguous')).toBeInTheDocument();
    expect(choicesOf(2)).toEqual(['create', 'skip']);
    expect(rows[3]).toHaveTextContent('Already a device');
    expect(within(rows[4]).getByTestId('vs-bind-overcap')).toBeInTheDocument();
    expect(within(dlg).getByTestId('vs-bind-cap')).toHaveTextContent(
      '1 hosts are over the limit of 4',
    );
    expect(within(dlg).getByTestId('vs-bind-host-summary')).toHaveTextContent(
      '2 to create, 1 to link, of 5 hosts.',
    );

    const conds = within(dlg).getAllByTestId('vs-bind-condition');
    expect(conds[0]).toHaveTextContent('Would flag now: 2 down, 0 warning');
    expect(conds[1]).toHaveTextContent('Would flag nothing now');

    // a group is required while the hosts are added now
    const apply = within(dlg).getByTestId('bind-apply') as HTMLButtonElement;
    expect(apply.disabled).toBe(true);
    await within(within(dlg).getByTestId('vs-bind-group')).findByRole('option', {
      name: 'ESXi hosts',
    });
    fireEvent.change(within(within(dlg).getByTestId('vs-bind-group')).getByRole('combobox'), {
      target: { value: '5' },
    });
    fireEvent.change(within(rows[0]).getByRole('combobox'), { target: { value: 'skip' } });
    expect(within(dlg).getByTestId('vs-bind-host-summary')).toHaveTextContent(
      '1 to create, 1 to link',
    );
    fireEvent.click(within(conds[1]).getByRole('switch'));
    fireEvent.click(
      within(dlg).getByRole('checkbox', { name: 'Add hosts found later automatically' }),
    );
    await waitFor(() => expect(apply.disabled).toBe(false));
    fireEvent.click(apply);
    await waitFor(() => expect(applyCalls(calls)).toHaveLength(1));
    expect(applyCalls(calls)[0].body).toEqual({
      template_id: 'vmware_vcenter',
      params: { alarm_exclude: ['alarm.HostCPUUsageAlarm'] },
      dry_run: false,
      vsphere: {
        conditions: { snapshot_age: true },
        hosts: { group_id: 5, auto_add: false, overrides: { 'host-1': 'skip' } },
      },
    });
  });

  it('hosts "not now": no group needed, `hosts: null` sent', async () => {
    const calls = mockFetch(
      routes((m, url, body) =>
        m === 'POST' && url === '/api/devices/7/bindings'
          ? (body as { dry_run: boolean }).dry_run
            ? { status: 200, body: bindPreview(vsPreview()) }
            : { status: 201, body: { id: 1 } }
          : undefined,
      ),
    );
    await render();
    const dlg = await openPreview();
    fireEvent.click(within(dlg).getByRole('checkbox', { name: 'Add the hosts as devices now' }));
    expect(within(dlg).getByTestId('vs-bind-hosts-later')).toBeInTheDocument();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(applyCalls(calls)).toHaveLength(1));
    expect((applyCalls(calls)[0].body as { vsphere: unknown }).vsphere).toEqual({ hosts: null });
  });

  it.each([
    ['unknown', priv({ state: 'unknown', method: 'none' })],
    ['not_checked', priv({ state: 'not_checked' })],
  ])('%s privileges: shown, no accept step', async (state, report) => {
    mockFetch(
      routes((m, url) =>
        m === 'POST' && url === '/api/devices/7/bindings'
          ? { status: 200, body: bindPreview(vsPreview({ privileges: report, hosts: null })) }
          : undefined,
      ),
    );
    await render();
    const dlg = await openPreview();
    expect(within(dlg).getByTestId('vs-priv-state')).toHaveAttribute('data-state', state);
    expect(within(dlg).queryByTestId('vs-bind-accept')).toBeNull();
    expect(within(dlg).queryByTestId('vs-bind-hosts')).toBeNull();
  });

  it('excess: blocked unless accepted; acceptance sends the digest; 409 privileges_changed reads the preview again', async () => {
    let dryN = 0;
    let applyN = 0;
    const calls = mockFetch(
      routes((m, url, body) => {
        if (m !== 'POST' || url !== '/api/devices/7/bindings') return undefined;
        if ((body as { dry_run: boolean }).dry_run) {
          dryN++;
          return {
            status: 200,
            body: bindPreview(
              vsPreview({ hosts: null, privileges: excess(dryN === 1 ? DIGEST : DIGEST2) }),
            ),
          };
        }
        applyN++;
        return applyN === 1
          ? {
              status: 409,
              body: {
                error: {
                  code: 'privileges_changed',
                  message: 'changed',
                  details: [{ digest: DIGEST2 }],
                },
              },
            }
          : { status: 201, body: { id: 1 } };
      }),
    );
    await render();
    const dlg = await openPreview();
    const accept = within(dlg).getByTestId('vs-bind-accept');
    expect(accept).toHaveTextContent('This account has more than read rights');
    expect(within(dlg).getByTestId('vs-bind-blocked-note')).toBeInTheDocument();
    expect(within(dlg).getByTestId('vs-priv-blocking')).toBeInTheDocument();
    fireEvent.click(within(accept).getByRole('checkbox'));
    expect(within(dlg).queryByTestId('vs-bind-blocked-note')).toBeNull();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(dryCalls(calls)).toHaveLength(2));
    expect((applyCalls(calls)[0].body as { vsphere: unknown }).vsphere).toEqual({
      accept_risk_digest: DIGEST,
    });
    // read again: the acceptance is cleared and must be given again for the new set
    await within(dlg).findByTestId('vs-bind-priv-changed');
    // the note comes with the 409; the acceptance is reset when the re-read preview has answered
    // (the second dry run is recorded when it starts; Apply stays busy until it answers)
    const again = within(dlg).getByTestId('vs-bind-accept');
    await waitFor(() =>
      expect((within(again).getByRole('checkbox') as HTMLInputElement).checked).toBe(false),
    );
    expect(within(dlg).queryByText(/changed$/)).toBeNull(); // no raw error box
    fireEvent.click(within(again).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(applyCalls(calls)).toHaveLength(2));
    expect((applyCalls(calls)[1].body as { vsphere: unknown }).vsphere).toEqual({
      accept_risk_digest: DIGEST2,
    });
  });

  it('excess not accepted: no digest sent (the binding is created blocked)', async () => {
    const calls = mockFetch(
      routes((m, url, body) =>
        m === 'POST' && url === '/api/devices/7/bindings'
          ? (body as { dry_run: boolean }).dry_run
            ? { status: 200, body: bindPreview(vsPreview({ hosts: null, privileges: excess() })) }
            : { status: 201, body: { id: 1 } }
          : undefined,
      ),
    );
    await render();
    const dlg = await openPreview();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(applyCalls(calls)).toHaveLength(1));
    expect((applyCalls(calls)[0].body as { vsphere: unknown }).vsphere).toEqual({});
  });

  // stale-closure regressions (see src/test/race.ts): clicks right after asynchronous answers
  it('Preview right after the template parameters arrive sends their defaults', async () => {
    const calls = mockFetch(
      routes((m, url, body) =>
        m === 'POST' && url === '/api/devices/7/bindings' && (body as { dry_run: boolean }).dry_run
          ? { status: 200, body: bindPreview(vsPreview()) }
          : undefined,
      ),
    );
    await render();
    fireEvent.click(await screen.findByTestId('bind-open'));
    const dlg = await screen.findByTestId('bind-dialog');
    const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(2));
    const run = () => within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement;
    const clicked = clickWhenReady(() => !run().disabled, run);
    fireEvent.change(sel, { target: { value: 'vmware_vcenter' } });
    await clicked;
    await waitFor(() => expect(dryCalls(calls)).toHaveLength(1));
    expect((dryCalls(calls)[0].body as { params: unknown }).params).toEqual({
      alarm_exclude: ['alarm.HostCPUUsageAlarm'],
    });
  });

  it('Apply right after the preview arrives sends the preview-based body', async () => {
    const calls = mockFetch(
      routes((m, url, body) =>
        m === 'POST' && url === '/api/devices/7/bindings'
          ? (body as { dry_run: boolean }).dry_run
            ? { status: 200, body: bindPreview(vsPreview({ hosts: null })) }
            : { status: 201, body: { id: 1 } }
          : undefined,
      ),
    );
    await render();
    fireEvent.click(await screen.findByTestId('bind-open'));
    const dlg = await screen.findByTestId('bind-dialog');
    const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(2));
    fireEvent.change(sel, { target: { value: 'vmware_vcenter' } });
    await within(dlg).findByText(/Alarms not alerted/);
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    const clicked = clickWhenReady(
      () => !!within(dlg).queryByTestId('bind-apply'),
      () => within(dlg).getByTestId('bind-apply'),
    );
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await clicked;
    await waitFor(() => expect(applyCalls(calls)).toHaveLength(1));
    // the standalone-ESXi preview's body: `vsphere: {}` (no hosts key), from the preview just shown
    expect((applyCalls(calls)[0].body as { vsphere?: unknown }).vsphere).toEqual({});
  });

  it('Hebrew at phone width: the block in Hebrew, addresses isolated', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    mockFetch(
      routes(
        (m, url) =>
          m === 'POST' && url === '/api/devices/7/bindings'
            ? { status: 200, body: bindPreview(vsPreview({ privileges: excess() })) }
            : undefined,
        'he',
      ),
    );
    await render('he');
    fireEvent.click(await screen.findByTestId('bind-open'));
    const dlg = await screen.findByTestId('bind-dialog');
    const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(2));
    fireEvent.change(sel, { target: { value: 'vmware_vcenter' } });
    await within(dlg).findByText(/התראות vCenter שלא מתריעות/);
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await within(dlg).findByTestId('vs-bind');
    expect(within(dlg).getByText('שרתי ESXi')).toBeInTheDocument();
    expect(within(dlg).getByTestId('vs-bind-inventory')).toHaveTextContent(
      'נמצאו 812 מכונות וירטואליות, 6 תבניות, 5 שרתים מארחים',
    );
    expect(within(dlg).getByTestId('vs-bind-accept')).toHaveTextContent(
      'לחשבון הזה יש יותר מהרשאות קריאה',
    );
    expect(within(dlg).getAllByTestId('vs-bind-condition')[0]).toHaveTextContent('כיבוי לא צפוי');
    expect(within(dlg).getByText('10.1.0.1').closest('bdi')).toHaveAttribute('dir', 'ltr');
  });
});
