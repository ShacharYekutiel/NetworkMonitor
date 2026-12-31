// [infra-S3] S3-F2: the bind dialog's `winrm` block, contract-mocked (api.md § [infra-S3]
// `BindingPreview.winrm`, apply body `winrm: {accept_risk_digest?}`): about with the support badge
// (a workstation said to be best effort), the reason when nothing could be read, the explicit
// accept step sends the preview's digest, 409 privileges_changed reads the preview again, the
// services picker of `windows_app_generic` (filter, multi-select → the `services` parameter of the
// apply body, capped line naming the setting), set caps, he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { BindingPreview } from '../../../api/infra';
import type { WinrmPreview } from '../../../api/infraServers';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { clickWhenReady } from '../../../test/race';
import { BindingsTab } from './BindingsTab';
import {
  filterServices,
  initialWinrmChoice,
  servicesCap,
  servicesOf,
  winrmBindBody,
} from './WinrmBindBlock';

const DIGEST = 'f'.repeat(64);
const DIGEST2 = '2'.repeat(64);
const priv = (extra: Partial<PrivilegeReport> = {}): PrivilegeReport => ({
  state: 'read_only',
  method: 'check_access',
  excess: [],
  digest: null,
  checked_at: '2026-12-04T09:00:00Z',
  blocking: false,
  message_l10n: { en: 'Read rights only.', he: 'הרשאות קריאה בלבד.' },
  notes: [],
  ...extra,
});
const excess = (digest = DIGEST, blocking = true) =>
  priv({
    state: 'excess',
    blocking,
    digest,
    excess: [{ privilege: 'member of Administrators', entities: [], more: 0 }],
    message_l10n: { en: 'The account can change this server.', he: 'החשבון יכול לשנות את השרת.' },
    notes: ['uac_filtered'],
  });
const SERVICES = [
  {
    name: 'W3SVC',
    display_name: 'World Wide Web Publishing Service',
    start_mode: 'Auto',
    state: 'Running',
  },
  {
    name: 'MSSQLSERVER',
    display_name: 'SQL Server (MSSQLSERVER)',
    start_mode: 'Auto',
    state: 'Running',
  },
  { name: 'Spooler', display_name: 'Print Spooler', start_mode: 'Manual', state: 'Stopped' },
];
const winPreview = (extra: Partial<WinrmPreview> = {}): WinrmPreview => ({
  about: {
    caption: 'Microsoft Windows Server 2022 Standard',
    version: '10.0.20348',
    product_type: 3,
  },
  about_error: null,
  privileges: priv(),
  services: null,
  counts: {
    volumes: { rows: 3, with_sensor: 3, capped: false, cap: null },
    services: {
      rows: 180,
      with_sensor: 64,
      capped: true,
      cap: {
        set: 'services',
        set_id: null,
        limit: 'set_max',
        matching: 90,
        max_instances: 64,
        ceiling: 500,
        setting: 'infra_set_max_instances',
      },
    },
    nics: { rows: 2, with_sensor: 2, capped: false, cap: null },
  },
  ...extra,
});
const bindPreview = (
  w: WinrmPreview | null,
  extra: Partial<BindingPreview> = {},
): BindingPreview => ({
  template_id: 'windows_server',
  template_version: 1,
  params: {},
  detected_version: '10.0.20348',
  version_status: 'supported',
  infra_kind_change: null,
  queries: [],
  sensors: [],
  sets: [],
  views: [],
  dashboards: [],
  collection_status_sensor: true,
  warnings: [],
  support: {
    range: '>=10.0.20348,<10.0.20349',
    phase: 'extended',
    phase_ends: '2031-10-14',
    support_ends: '2031-10-14',
    ended: false,
    days_left: 1775,
    notice: false,
  },
  vsphere: null,
  storage: null,
  winrm: w,
  ...extra,
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
const TEMPLATES = {
  windows_server: { params: [] },
  windows_app_generic: {
    params: [
      {
        key: 'services',
        type: 'string_list',
        label: { en: 'Services', he: 'שירותים' },
        required: false,
        default: [],
      },
    ],
  },
};
function routes(over: Over, lang: 'en' | 'he' = 'en') {
  return (m: string, url: string, body: unknown) => {
    const o = over(m, url, body);
    if (o) return o;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: lang, features: { infra_servers: true } } };
    if (url.startsWith('/api/devices/8/bindings') && m === 'GET')
      return { status: 200, body: { items: [] } };
    for (const [id, t] of Object.entries(TEMPLATES))
      if (url === `/api/device-templates/${id}`)
        return {
          status: 200,
          body: {
            id,
            name: id,
            params: t.params,
            queries: [],
            views: [],
            instance_sets: [],
            sensors: [],
          },
        };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: {
          items: [
            { id: 'windows_server', name: 'Windows server', schema: 2 },
            { id: 'windows_app_generic', name: 'Service on Windows', schema: 2 },
          ],
        },
      };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [], ungrouped: [] } };
    return undefined;
  };
}
const isApply = (c: Call) =>
  c.method === 'POST' &&
  c.url === '/api/devices/8/bindings' &&
  !(c.body as { dry_run: boolean }).dry_run;
const isDry = (c: Call) =>
  c.method === 'POST' &&
  c.url === '/api/devices/8/bindings' &&
  (c.body as { dry_run: boolean }).dry_run;

async function openPreview(template = 'windows_server') {
  fireEvent.click(await screen.findByTestId('bind-open'));
  const dlg = await screen.findByTestId('bind-dialog');
  const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
  await waitFor(() => expect(sel.options.length).toBe(3));
  fireEvent.change(sel, { target: { value: template } });
  await waitFor(() =>
    expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(false),
  );
  fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
  await within(dlg).findByTestId('bind-preview');
  return dlg;
}
const render = () =>
  rtlRender(
    <DashWrap>
      <BindingsTab deviceId={8} />
    </DashWrap>,
  );
function flow(
  previews: BindingPreview[],
  apply: { status: number; body?: unknown }[],
  lang?: 'en' | 'he',
) {
  let d = 0;
  let a = 0;
  return mockFetch(
    routes((m, url, body) => {
      if (m !== 'POST' || url !== '/api/devices/8/bindings') return undefined;
      if ((body as { dry_run: boolean }).dry_run)
        return { status: 200, body: previews[Math.min(d++, previews.length - 1)] };
      return apply[Math.min(a++, apply.length - 1)];
    }, lang),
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

describe('[infra-S3] S3-F2 pure', () => {
  it('the digest only for an excess account the user accepted', () => {
    const c = initialWinrmChoice();
    expect(winrmBindBody(winPreview(), { acceptRisk: true })).toEqual({});
    const p = winPreview({ privileges: excess() });
    expect(winrmBindBody(p, c)).toEqual({});
    expect(winrmBindBody(p, { acceptRisk: true })).toEqual({ accept_risk_digest: DIGEST });
  });
  it('the services list cap is the S2 SetCap with limit query_rows only', () => {
    // set_max limits sensors only: the list itself is whole
    expect(servicesCap(winPreview())).toBeNull();
    const cap = {
      set: 'services',
      set_id: null,
      limit: 'query_rows' as const,
      matching: null,
      max_instances: 3,
      ceiling: 3,
      setting: 'infra_query_max_rows' as const,
    };
    expect(
      servicesCap(
        winPreview({ counts: { services: { rows: 3, with_sensor: 0, capped: true, cap } } }),
      ),
    ).toEqual(cap);
  });
  it('services: lines → names; filter by name or display name', () => {
    expect(servicesOf(' W3SVC \n\nSpooler')).toEqual(['W3SVC', 'Spooler']);
    expect(filterServices(SERVICES, 'sql').map((s) => s.name)).toEqual(['MSSQLSERVER']);
    expect(filterServices(SERVICES, 'w3s').map((s) => s.name)).toEqual(['W3SVC']);
    expect(filterServices(SERVICES, ' ')).toHaveLength(3);
  });
});

describe('[infra-S3] S3-F2 bind dialog winrm block', () => {
  it('read-only: about with product type and support, sets with caps, no accept step; apply body', async () => {
    const calls = flow([bindPreview(winPreview())], [{ status: 201, body: { id: 1 } }]);
    render();
    const dlg = await openPreview();
    const blk = await within(dlg).findByTestId('winrm-bind');
    expect(within(blk).getByTestId('winrm-bind-about')).toHaveTextContent(
      'Microsoft Windows Server 2022 Standard · 10.0.20348 · server',
    );
    expect(within(blk).getByTestId('version-badge')).toHaveAttribute('data-status', 'supported');
    expect(within(blk).getByTestId('support-text')).toBeInTheDocument();
    expect(within(blk).queryByTestId('winrm-bind-workstation')).toBeNull();
    expect(within(blk).queryByTestId('winrm-bind-accept')).toBeNull();
    expect(within(blk).queryByTestId('winrm-bind-services')).toBeNull();
    const sets = within(blk).getAllByTestId('winrm-bind-set');
    expect(sets.map((s) => s.dataset.set)).toEqual(['nics', 'services', 'volumes']);
    expect(sets[1]).toHaveTextContent('Services: 180 found — 64 get their own sensor');
    const cap = within(sets[1]).getByTestId('winrm-bind-capped');
    expect(within(cap).getByTestId('winrm-bind-capped-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_set_max_instances',
    );
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect(calls.find(isApply)!.body).toEqual({
      template_id: 'windows_server',
      params: {},
      winrm: {},
      dry_run: false,
    });
  });

  it('a workstation (ProductType 1) is said to be best effort', async () => {
    flow(
      [
        bindPreview(
          winPreview({
            about: { caption: 'Windows 11 Pro', version: '10.0.26100', product_type: 1 },
          }),
          { version_status: 'best_effort' },
        ),
      ],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const dlg = await openPreview();
    expect(await within(dlg).findByTestId('winrm-bind-workstation')).toHaveTextContent(
      'best-effort',
    );
    expect(within(dlg).getByTestId('winrm-bind-about')).toHaveAttribute('data-product-type', '1');
  });

  it('nothing read: the reason of the sign-in failure', async () => {
    flow(
      [
        bindPreview(
          winPreview({
            about: null,
            about_error: { step: 'auth', reason: 'clock_skew', message_l10n: null as never },
          }),
        ),
      ],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const dlg = await openPreview();
    const e = await within(dlg).findByTestId('winrm-bind-about-error');
    expect(e).toHaveAttribute('data-reason', 'clock_skew');
    expect(e).toHaveTextContent('The clocks of this server and the domain differ');
  });

  it('excess: blocked note without acceptance; the explicit accept sends the digest', async () => {
    const calls = flow(
      [bindPreview(winPreview({ privileges: excess() }))],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const dlg = await openPreview();
    const acc = await within(dlg).findByTestId('winrm-bind-accept');
    expect(within(acc).getByTestId('winrm-bind-blocked-note')).toHaveTextContent(
      'Not accepted: the template link is created blocked.',
    );
    expect(within(dlg).getByTestId('priv-note')).toHaveAttribute('data-note', 'uac_filtered');
    fireEvent.click(
      within(acc).getByLabelText('I accept the risk: collect with this account anyway'),
    );
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect((calls.find(isApply)!.body as { winrm: unknown }).winrm).toEqual({
      accept_risk_digest: DIGEST,
    });
  });

  it('409 privileges_changed: the preview is read again, the acceptance reset, the new digest sent', async () => {
    const calls = flow(
      [
        bindPreview(winPreview({ privileges: excess(DIGEST) })),
        bindPreview(winPreview({ privileges: excess(DIGEST2) })),
      ],
      [
        {
          status: 409,
          body: { error: { code: 'privileges_changed', message: 'changed', details: null } },
        },
        { status: 201, body: { id: 1 } },
      ],
    );
    render();
    const dlg = await openPreview();
    const check = () =>
      within(dlg).getByLabelText(
        'I accept the risk: collect with this account anyway',
      ) as HTMLInputElement;
    fireEvent.click(check());
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await within(dlg).findByTestId('winrm-bind-priv-changed');
    await waitFor(() => expect(calls.filter(isDry)).toHaveLength(2));
    await waitFor(() => expect(check().checked).toBe(false));
    fireEvent.click(check());
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.filter(isApply)).toHaveLength(2));
    expect((calls.filter(isApply)[1].body as { winrm: unknown }).winrm).toEqual({
      accept_risk_digest: DIGEST2,
    });
  });

  it('windows_app_generic: the picker filters, picks into the services parameter, capped line names the setting', async () => {
    const calls = flow(
      [
        bindPreview(
          winPreview({
            services: SERVICES,
            counts: {
              services: {
                rows: 3,
                with_sensor: 0,
                capped: true,
                cap: {
                  set: 'services',
                  set_id: null,
                  limit: 'query_rows',
                  matching: null,
                  max_instances: 3,
                  ceiling: 3,
                  setting: 'infra_query_max_rows',
                },
              },
            },
          }),
          { template_id: 'windows_app_generic' },
        ),
      ],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const dlg = await openPreview('windows_app_generic');
    const picker = await within(dlg).findByTestId('winrm-bind-services');
    expect(within(picker).getAllByTestId('winrm-bind-service')).toHaveLength(3);
    const capped = within(picker).getByTestId('winrm-bind-services-capped');
    expect(capped).toHaveTextContent('Only the first 3 services were read');
    expect(within(capped).getByTestId('winrm-bind-services-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_query_max_rows',
    );
    fireEvent.change(within(picker).getByTestId('winrm-bind-services-filter'), {
      target: { value: 'sql' },
    });
    expect(
      within(picker)
        .getAllByTestId('winrm-bind-service')
        .map((x) => x.dataset.name),
    ).toEqual(['MSSQLSERVER']);
    fireEvent.click(within(picker).getByLabelText('SQL Server (MSSQLSERVER)'));
    fireEvent.change(within(picker).getByTestId('winrm-bind-services-filter'), {
      target: { value: '' },
    });
    fireEvent.click(within(picker).getByLabelText('World Wide Web Publishing Service'));
    expect(within(picker).getByTestId('winrm-bind-services-count')).toHaveTextContent(
      '2 of 3 chosen',
    );
    // picking does not throw the preview away
    expect(within(dlg).getByTestId('bind-preview')).toBeInTheDocument();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect(calls.find(isApply)!.body).toMatchObject({
      template_id: 'windows_app_generic',
      params: { services: ['MSSQLSERVER', 'W3SVC'] },
      winrm: {},
    });
  });

  it('Apply right after the preview arrives sends the accepted-free body built at the click (clickWhenReady)', async () => {
    const calls = flow(
      [bindPreview(winPreview({ privileges: excess() }))],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    fireEvent.click(await screen.findByTestId('bind-open'));
    const dlg = await screen.findByTestId('bind-dialog');
    const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(3));
    fireEvent.change(sel, { target: { value: 'windows_server' } });
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    const done = clickWhenReady(
      () => !!within(dlg).queryByTestId('winrm-bind'),
      () => within(dlg).getByTestId('bind-apply'),
    );
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await done;
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect(calls.find(isApply)!.body).toMatchObject({ template_id: 'windows_server', winrm: {} });
  });

  it('Hebrew at phone width: the block in Hebrew, the caption LTR', async () => {
    stubViewport(390);
    flow(
      [bindPreview(winPreview({ privileges: excess() }))],
      [{ status: 201, body: { id: 1 } }],
      'he',
    );
    render();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const dlg = await openPreview();
    const blk = await within(dlg).findByTestId('winrm-bind');
    expect(blk).toHaveTextContent('שרת Windows');
    expect(within(blk).getByTestId('winrm-bind-accept')).toHaveTextContent(
      'החשבון הזה יכול לשנות את השרת',
    );
    expect(within(blk).getByTestId('winrm-about').querySelector('bdi')).toHaveAttribute(
      'dir',
      'ltr',
    );
  });
});
