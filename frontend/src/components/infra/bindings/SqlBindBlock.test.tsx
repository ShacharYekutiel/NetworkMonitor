// [infra-S5] S5-F2: the bind dialog's `sql` block, contract-mocked (api.md § [infra-S5]
// `BindingPreview.sql`, apply body `sql: {accept_risk_digest?}`): about with the support badge
// (Express: no Agent; Azure: best effort), the reason when nothing could be read, each topology
// text (standalone, named, FCI with the owner node from the cluster, AG replica with its AGs and
// device links, FCI + AG), the explicit accept step sends the preview's digest, 409
// privileges_changed reads the preview again, set counts and caps, the `instance` parameter goes in
// the body, he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { BindingPreview } from '../../../api/infra';
import type { SqlPreview } from '../../../api/infraSql';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { clickWhenReady } from '../../../test/race';
import { BindingsTab } from './BindingsTab';
import { initialSqlChoice, sqlBindBody, topologyKey } from './SqlBindBlock';

const DIGEST = 'f'.repeat(64);
const DIGEST2 = '2'.repeat(64);
const priv = (extra: Partial<PrivilegeReport> = {}): PrivilegeReport => ({
  state: 'read_only',
  method: 'sql_permissions',
  excess: [],
  digest: null,
  checked_at: '2026-12-04T09:00:00Z',
  blocking: false,
  message_l10n: { en: 'Read grants only.', he: 'הרשאות קריאה בלבד.' },
  notes: [],
  ...extra,
});
const excess = (digest = DIGEST, blocking = true) =>
  priv({
    state: 'excess',
    blocking,
    digest,
    excess: [{ privilege: 'sysadmin', entities: [], more: 0 }],
    message_l10n: { en: 'The login can change this server.', he: 'הכניסה יכולה לשנות את השרת.' },
  });
const about = (extra: Partial<NonNullable<SqlPreview['about']>> = {}) => ({
  product_version: '16.0.4135.4',
  product_level: 'CU12',
  edition: 'Standard Edition (64-bit)',
  engine_edition: 2,
  host_os: 'Windows' as const,
  instance_name: null,
  clustered: false,
  hadr: false,
  encryption: 'mandatory' as const,
  ...extra,
});
const sqlPreview = (extra: Partial<SqlPreview> = {}): SqlPreview => ({
  about: about(),
  about_error: null,
  topology: 'standalone',
  privileges: priv(),
  ag_offers: [],
  counts: {
    databases: {
      rows: 900,
      with_sensor: 500,
      capped: true,
      cap: {
        set: 'databases',
        set_id: null,
        limit: 'set_max',
        matching: 900,
        max_instances: 500,
        ceiling: 5000,
        setting: 'infra_set_max_instances',
      },
    },
    jobs: { rows: 12, with_sensor: 0, capped: false, cap: null },
  },
  ...extra,
});
const bindPreview = (
  s: SqlPreview | null,
  extra: Partial<BindingPreview> = {},
): BindingPreview => ({
  template_id: 'mssql_instance',
  template_version: 1,
  params: {},
  detected_version: '16.0.4135.4',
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
    range: '>=16.0,<17.0',
    phase: 'mainstream',
    phase_ends: '2028-01-11',
    support_ends: '2033-01-11',
    ended: false,
    days_left: 2230,
    notice: false,
  },
  vsphere: null,
  storage: null,
  winrm: null,
  sql: s,
  ...extra,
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
        body: { default_language: lang, features: { infra_applications: true } },
      };
    if (url.startsWith('/api/devices/8/bindings') && m === 'GET')
      return { status: 200, body: { items: [] } };
    if (url === '/api/device-templates/mssql_instance')
      return {
        status: 200,
        body: {
          id: 'mssql_instance',
          name: 'SQL Server instance',
          params: [
            {
              key: 'instance',
              type: 'string',
              label: { en: 'Instance', he: 'מופע' },
              required: false,
              default: '',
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
        body: { items: [{ id: 'mssql_instance', name: 'SQL Server instance', schema: 2 }] },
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

async function openPreview(instance?: string) {
  fireEvent.click(await screen.findByTestId('bind-open'));
  const dlg = await screen.findByTestId('bind-dialog');
  const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
  await waitFor(() => expect(sel.options.length).toBe(2));
  fireEvent.change(sel, { target: { value: 'mssql_instance' } });
  await waitFor(() =>
    expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(false),
  );
  if (instance !== undefined)
    fireEvent.change(within(dlg).getByRole('textbox', { name: /Instance/ }), {
      target: { value: instance },
    });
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

describe('[infra-S5] S5-F2 pure', () => {
  it('the digest only for an excess login the user accepted', () => {
    expect(sqlBindBody(sqlPreview(), { acceptRisk: true })).toEqual({});
    expect(sqlBindBody(sqlPreview({ privileges: excess() }), initialSqlChoice())).toEqual({});
    expect(sqlBindBody(sqlPreview({ privileges: excess() }), { acceptRisk: true })).toEqual({
      accept_risk_digest: DIGEST,
    });
  });

  it('topology keys: a standalone instance with a name is "named"', () => {
    expect(topologyKey('standalone', null)).toBe('standalone');
    expect(topologyKey('standalone', 'BI')).toBe('named');
    expect(topologyKey('fci', 'X')).toBe('fci');
    expect(topologyKey(null, null)).toBe('unknown');
  });
});

describe('[infra-S5] S5-F2 sql bind block', () => {
  it('read-only: about with support, standalone, sets with caps, no accept; apply body with the instance', async () => {
    const calls = flow([bindPreview(sqlPreview())], [{ status: 201, body: { id: 1 } }]);
    render();
    const dlg = await openPreview('BI');
    const dry = calls.find(isDry)!.body as { params: Record<string, unknown> };
    expect(dry.params).toEqual({ instance: 'BI' });
    const blk = await within(dlg).findByTestId('sql-bind');
    expect(within(blk).getByTestId('sql-about')).toHaveTextContent(
      'Standard Edition (64-bit) · 16.0.4135.4 CU12 · Windows',
    );
    expect(within(blk).getByTestId('version-badge')).toHaveAttribute('data-status', 'supported');
    expect(within(blk).getByTestId('support-text')).toBeInTheDocument();
    expect(within(blk).getByTestId('sql-bind-topology')).toHaveTextContent(
      'Standalone, default instance.',
    );
    expect(within(blk).queryByTestId('sql-bind-express')).toBeNull();
    expect(within(blk).queryByTestId('sql-bind-accept')).toBeNull();
    const sets = within(blk).getAllByTestId('sql-bind-set');
    expect(sets.map((s) => s.dataset.set)).toEqual(['databases', 'jobs']);
    expect(sets[0]).toHaveTextContent('Databases: 900 found — 500 get their own sensor');
    expect(within(sets[0]).getByTestId('sql-bind-capped-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_set_max_instances',
    );
    expect(sets[1]).toHaveTextContent('SQL Server Agent jobs: 12 found');
    // no statement text anywhere (queries are named by id)
    expect(blk.textContent).not.toMatch(/SELECT|FROM sys\./i);
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect(calls.find(isApply)!.body).toEqual({
      template_id: 'mssql_instance',
      params: { instance: 'BI' },
      sql: {},
      dry_run: false,
    });
  });

  it.each([
    [
      'named',
      { topology: 'standalone' as const, about: about({ instance_name: 'BI' }) },
      'Standalone, named instance BI.',
    ],
    ['fci', { topology: 'fci' as const }, 'the owner node comes from the cluster template link'],
    [
      'ag_replica',
      { topology: 'ag_replica' as const },
      'Replica of an Always On availability group',
    ],
    ['fci_ag', { topology: 'fci_ag' as const }, 'Failover cluster instance and replica'],
    ['unknown', { topology: null }, 'Not read yet.'],
  ])('topology %s has its own text', async (key, extra, text) => {
    flow([bindPreview(sqlPreview(extra))], [{ status: 201, body: { id: 1 } }]);
    render();
    const dlg = await openPreview();
    const t = await within(dlg).findByTestId('sql-bind-topology');
    expect(t).toHaveAttribute('data-topology', key);
    expect(t).toHaveTextContent(text);
  });

  it('AG replica: each AG with its listener; a device link when one exists', async () => {
    flow(
      [
        bindPreview(
          sqlPreview({
            topology: 'ag_replica',
            ag_offers: [
              { ag: 'AG-Sales', listener: 'sales-lsn.example.test', device_id: 41 },
              { ag: 'AG-HR', listener: null, device_id: null },
            ],
          }),
        ),
      ],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const dlg = await openPreview();
    const items = await within(dlg).findAllByTestId('sql-bind-ag-item');
    expect(items.map((i) => i.dataset.ag)).toEqual(['AG-Sales', 'AG-HR']);
    expect(within(items[0]).getByRole('link', { name: 'AG-Sales' })).toHaveAttribute(
      'href',
      '/devices/41',
    );
    expect(items[0]).toHaveTextContent('listener sales-lsn.example.test');
    expect(within(items[1]).queryByRole('link')).toBeNull();
    expect(items[1]).toHaveTextContent('no device yet');
  });

  it('Express: no Agent, no jobs read; Azure: best effort', async () => {
    flow(
      [
        bindPreview(
          sqlPreview({ about: about({ engine_edition: 4, edition: 'Express Edition' }) }),
        ),
      ],
      [{ status: 201, body: { id: 1 } }],
    );
    const v = render();
    const dlg = await openPreview();
    expect(await within(dlg).findByTestId('sql-bind-express')).toHaveTextContent(
      'there is no SQL Server Agent, so no jobs are read',
    );
    v.unmount();
    vi.unstubAllGlobals();
    flow(
      [bindPreview(sqlPreview({ about: about({ engine_edition: 5 }) }))],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const d2 = await openPreview();
    expect(await within(d2).findByTestId('sql-bind-azure')).toHaveTextContent('best-effort');
  });

  it('nothing read: the reason of the sign-in failure', async () => {
    flow(
      [
        bindPreview(
          sqlPreview({
            about: null,
            topology: null,
            about_error: { step: 'login', reason: 'login_failed', message_l10n: null as never },
          }),
        ),
      ],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const dlg = await openPreview();
    const e = await within(dlg).findByTestId('sql-bind-about-error');
    expect(e).toHaveAttribute('data-reason', 'login_failed');
    expect(e).toHaveTextContent('Sign-in failed: wrong login name or password');
  });

  it('excess: blocked note without acceptance; the explicit accept sends the digest', async () => {
    const calls = flow(
      [bindPreview(sqlPreview({ privileges: excess() }))],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const dlg = await openPreview();
    const acc = await within(dlg).findByTestId('sql-bind-accept');
    expect(within(acc).getByTestId('sql-bind-blocked-note')).toHaveTextContent(
      'Not accepted: the template link is created blocked.',
    );
    expect(within(dlg).getByTestId('vs-priv-excess')).toHaveTextContent('sysadmin');
    fireEvent.click(
      within(acc).getByLabelText('I accept the risk: collect with this login anyway'),
    );
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect((calls.find(isApply)!.body as { sql: unknown }).sql).toEqual({
      accept_risk_digest: DIGEST,
    });
  });

  it('protection off: the warn note', async () => {
    flow(
      [bindPreview(sqlPreview({ privileges: excess(DIGEST, false) }))],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const dlg = await openPreview();
    expect(await within(dlg).findByTestId('sql-bind-blocked-note')).toHaveTextContent(
      'the template link collects (the protection is off)',
    );
  });

  it('409 privileges_changed: the preview is read again, the acceptance reset, the new digest sent', async () => {
    const calls = flow(
      [
        bindPreview(sqlPreview({ privileges: excess(DIGEST) })),
        bindPreview(sqlPreview({ privileges: excess(DIGEST2) })),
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
        'I accept the risk: collect with this login anyway',
      ) as HTMLInputElement;
    fireEvent.click(check());
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await within(dlg).findByTestId('sql-bind-priv-changed');
    await waitFor(() => expect(calls.filter(isDry)).toHaveLength(2));
    await waitFor(() => expect(check().checked).toBe(false));
    fireEvent.click(check());
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.filter(isApply)).toHaveLength(2));
    expect((calls.filter(isApply)[1].body as { sql: unknown }).sql).toEqual({
      accept_risk_digest: DIGEST2,
    });
  });

  it('Apply right after the preview arrives sends the body built at the click (clickWhenReady)', async () => {
    const calls = flow(
      [bindPreview(sqlPreview({ privileges: excess() }))],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    fireEvent.click(await screen.findByTestId('bind-open'));
    const dlg = await screen.findByTestId('bind-dialog');
    const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
    await waitFor(() => expect(sel.options.length).toBe(2));
    fireEvent.change(sel, { target: { value: 'mssql_instance' } });
    await waitFor(() =>
      expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(
        false,
      ),
    );
    const done = clickWhenReady(
      () => !!within(dlg).queryByTestId('sql-bind'),
      () => within(dlg).getByTestId('bind-apply'),
    );
    fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
    await done;
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect(calls.find(isApply)!.body).toMatchObject({ template_id: 'mssql_instance', sql: {} });
  });

  it('Hebrew at phone width: the block in Hebrew, the version LTR', async () => {
    stubViewport(390);
    flow(
      [bindPreview(sqlPreview({ privileges: excess(), topology: 'fci' }))],
      [{ status: 201, body: { id: 1 } }],
      'he',
    );
    render();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const dlg = await openPreview();
    const blk = await within(dlg).findByTestId('sql-bind');
    expect(blk).toHaveTextContent('מופע SQL Server');
    expect(within(blk).getByTestId('sql-bind-topology')).toHaveTextContent('מופע אשכול כשל');
    expect(within(blk).getByTestId('sql-bind-accept')).toHaveTextContent(
      'הכניסה הזו יכולה לשנות את השרת',
    );
    expect(within(blk).getByTestId('sql-about').querySelector('bdi')).toHaveAttribute('dir', 'ltr');
  });
});
