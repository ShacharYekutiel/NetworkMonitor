// [infra-S5] S5-F3: the SQL Server instance card, contract-mocked (api.md § [infra-S5] SqlSource,
// `…/privileges/{check,accept}`): one card per `mssql_instance` binding, version and support, Express
// (no Agent) text, FCI owner node from the cluster binding (or "unknown"), AG membership linked to
// its device, blocked / failed / stale lines, the summary from the binding's own sensors (overdue
// backups linked to their database sensors, failed jobs and blocked sessions linked to their rollup
// sensors, "not read yet" — never 0 — without data), the accept dialog with the explicit step and
// the digest sent, withdraw, 409 → read again; viewers no actions; OFF no request; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import { databasesSkippedOf, type SqlSource } from '../../../api/infraSql';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { adminUser, mockFetch } from '../../../test/v13';
import { DashWrap, stubViewport, viewerUser } from '../../../test/dash';
import { InstanceCards, sqlSummaryOf } from './InstanceCard';
import { AuthResolved, waitForAuth } from '../testAuth';

const DIGEST = 'e'.repeat(64);
const DIGEST2 = '3'.repeat(64);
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
const excess = (digest = DIGEST) =>
  priv({
    state: 'excess',
    blocking: true,
    digest,
    excess: [{ privilege: 'sysadmin', entities: [], more: 0 }],
    message_l10n: { en: 'The login can change this server.', he: 'הכניסה יכולה לשנות את השרת.' },
  });
const src = (extra: Partial<SqlSource> = {}): SqlSource => ({
  binding_id: 5,
  device_id: 8,
  device_name: 'sql01',
  about: {
    product_version: '16.0.4135.4',
    product_level: 'CU12',
    edition: 'Enterprise Edition (64-bit)',
    engine_edition: 3,
    host_os: 'Windows',
    instance_name: null,
    clustered: false,
    hadr: false,
    encryption: 'mandatory',
  },
  version_status: 'supported',
  support: null,
  topology: 'standalone',
  fci_owner_node: null,
  privileges: priv(),
  risk: { accepted: false, accepted_at: null, accepted_by: null, digest: null, current: false },
  ag: [],
  stale: false,
  collection: null,
  ...extra,
});
let sid = 100;
const sensor = (
  binding: object,
  channels: { key: string; last_value: number | null; status: string }[],
  extra: object = {},
) => ({
  id: sid++,
  device_id: 8,
  device_name: 'sql01',
  group_id: 1,
  name: 'x',
  type: 'infra',
  config: {},
  interval_s: 60,
  enabled: true,
  status: 'up',
  status_message: '',
  last_check_at: '2026-12-04T09:00:00Z',
  last_status_change_at: null,
  primary_channel: channels[0]?.key ?? 'value',
  channels: channels.map((c) => ({
    unit: '',
    warning_min: null,
    warning_max: null,
    down_min: null,
    down_max: null,
    ...c,
  })),
  sort_order: 0,
  acknowledgement: null,
  in_maintenance: false,
  created_at: '',
  updated_at: '',
  binding: { id: 5, template_id: 'mssql_instance', ...binding },
  ...extra,
});
const db = (name: string, full: number | null, fullSt: string, log: number | null = 1) =>
  sensor({ kind: 'instance', sensor_key: 'databases', instance_key: name }, [
    { key: 'state', last_value: 0, status: 'up' },
    { key: 'full_backup_age_h', last_value: full, status: fullSt },
    { key: 'log_backup_age_h', last_value: log, status: 'up' },
  ]);
const rollup = (key: string, v: number | null, extra: object = {}) =>
  sensor(
    { kind: 'rollup', sensor_key: key },
    [{ key: 'count', last_value: v, status: 'up' }],
    extra,
  );
const SENSORS = () => [
  db('Sales', 200, 'warning'),
  db('HR', 20, 'up'),
  rollup('jobs_failed', 2),
  rollup('blocked_sessions', 0),
  // another binding's rollup: never counted
  sensor({ id: 6, kind: 'rollup', sensor_key: 'jobs_failed' }, [
    { key: 'count', last_value: 9, status: 'up' },
  ]),
];

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function setup(
  o: {
    on?: boolean;
    viewer?: boolean;
    lang?: 'en' | 'he';
    source?: SqlSource;
    sensors?: unknown[];
  } = {},
  over?: Over,
) {
  const s = o.source ?? src();
  return mockFetch((m, url, body) => {
    const x = over?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: { user: { ...(o.viewer ? viewerUser : adminUser), language: o.lang ?? 'en' } },
      };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: {
          default_language: o.lang ?? 'en',
          features: { infra_applications: o.on ?? true },
        },
      };
    if (url === '/api/devices/8/bindings')
      return {
        status: 200,
        body: {
          items: [
            { id: 5, template_id: 'mssql_instance' },
            { id: 3, template_id: 'windows_server' },
          ],
        },
      };
    if (url === '/api/infra/sql/5' && m === 'GET') return { status: 200, body: s };
    if (url.startsWith('/api/sensors?'))
      return {
        status: 200,
        body: { items: o.sensors ?? SENSORS(), total: 0, page: 1, page_size: 1000 },
      };
    return undefined;
  });
}
const show = async () => {
  const r = render(
    <DashWrap>
      <InstanceCards deviceId={8} />
      <AuthResolved />
    </DashWrap>,
  );
  // admin controls appear once the session is known (see ../testAuth.tsx)
  await waitForAuth();
  return r;
};

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S5] S5-F3 summary (pure)', () => {
  it('only this binding; overdue = a backup channel warning / down; null without any backup age', () => {
    const list = SENSORS() as never[];
    const s = sqlSummaryOf(list, 5);
    expect(s.overdue!.map((x) => x.binding?.instance_key)).toEqual(['Sales']);
    expect(s.jobs!.value).toBe(2);
    expect(s.blocked!.value).toBe(0);
    const none = sqlSummaryOf(
      [db('A', null, 'unknown', null), rollup('jobs_failed', null)] as never[],
      5,
    );
    expect(none.overdue).toBeNull();
    expect(none.jobs!.value).toBeNull();
    expect(none.blocked).toBeNull();
  });
});

describe('[infra-S5] S5-F3 instance card', () => {
  it('OFF: no card, no request', async () => {
    const calls = setup({ on: false });
    await show();
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    await act(async () => {});
    expect(screen.queryByTestId('sql-card')).toBeNull();
    expect(
      calls.some((c) => c.url.includes('/bindings') || c.url.startsWith('/api/infra/sql')),
    ).toBe(false);
  });

  it('version and support, standalone; the summary linked to its sensors; read-only: no accept', async () => {
    setup();
    await show();
    const card = await screen.findByTestId('sql-card');
    expect(
      screen.getByRole('heading', { name: 'SQL Server (default instance)' }),
    ).toBeInTheDocument();
    expect(within(card).getByTestId('sql-about')).toHaveTextContent(
      'Enterprise Edition (64-bit) · 16.0.4135.4 CU12 · Windows',
    );
    expect(within(card).getByTestId('version-badge')).toHaveAttribute('data-status', 'supported');
    expect(within(card).getByTestId('sql-topology')).toHaveTextContent(
      'Standalone, default instance.',
    );
    const backups = await within(card).findByTestId('sql-sum-backups');
    expect(backups).toHaveTextContent('Overdue backups: Sales');
    expect(within(backups).getByRole('link', { name: 'Sales' }).getAttribute('href')).toMatch(
      /^\/sensors\/\d+$/,
    );
    const jobs = within(card).getByTestId('sql-sum-jobs');
    expect(jobs).toHaveTextContent('Failed jobs: 2 jobs whose last run failed');
    expect(within(jobs).getByRole('link')).toHaveAttribute(
      'href',
      expect.stringMatching(/^\/sensors\//),
    );
    expect(within(card).getByTestId('sql-sum-blocked')).toHaveTextContent(
      'Blocked sessions: 0 sessions',
    );
    expect(within(card).queryByTestId('sql-accept')).toBeNull();
    expect(within(card).getByTestId('sql-check')).toBeInTheDocument();
  });

  it('no data yet: "not read yet", never 0', async () => {
    setup({
      sensors: [
        db('A', null, 'unknown', null),
        rollup('jobs_failed', null),
        rollup('blocked_sessions', null, { last_check_at: null }),
      ],
    });
    await show();
    const card = await screen.findByTestId('sql-card');
    for (const id of ['backups', 'jobs', 'blocked']) {
      const r = await within(card).findByTestId(`sql-sum-${id}`);
      expect(r).toHaveTextContent('not read yet');
      expect(r.textContent).not.toMatch(/\b0\b/);
    }
  });

  it('Express: the no-Agent text, jobs not read', async () => {
    setup({
      source: src({
        about: {
          ...src().about!,
          engine_edition: 4,
          edition: 'Express Edition',
          instance_name: 'SQLEXPRESS',
        },
      }),
    });
    await show();
    const card = await screen.findByTestId('sql-card');
    expect(
      screen.getByRole('heading', { name: 'SQL Server instance SQLEXPRESS' }),
    ).toBeInTheDocument();
    expect(within(card).getByTestId('sql-express')).toHaveTextContent(
      'Express edition (no SQL Server Agent): no jobs are read.',
    );
    expect(await within(card).findByTestId('sql-sum-jobs')).toHaveTextContent(
      'Express has no SQL Server Agent',
    );
  });

  it('FCI: owner node from the cluster binding, or unknown without one', async () => {
    setup({ source: src({ topology: 'fci', fci_owner_node: 'NODE2' }) });
    const v = await show();
    expect(await screen.findByTestId('sql-fci-owner')).toHaveTextContent('Owner node: NODE2');
    v.unmount();
    vi.unstubAllGlobals();
    setup({ source: src({ topology: 'fci', fci_owner_node: null }) });
    await show();
    expect(await screen.findByTestId('sql-fci-owner')).toHaveTextContent(
      'Owner node unknown: monitor the Windows cluster',
    );
  });

  it('AG membership: each AG linked to its device', async () => {
    setup({
      source: src({
        topology: 'ag_replica',
        ag: [{ ag: 'AG-Sales', device_id: 41, listener: 'sales-lsn.example.test' }],
      }),
    });
    await show();
    const item = await screen.findByTestId('sql-ag-item');
    expect(within(item).getByRole('link', { name: 'AG-Sales' })).toHaveAttribute(
      'href',
      '/devices/41',
    );
  });

  it('blocked: the line; accept with the explicit step sends the digest; 409 reads again', async () => {
    let accepts = 0;
    const calls = setup({ source: src({ privileges: excess() }) }, (m, url, body) => {
      if (url === '/api/infra/sql/5/privileges/accept' && m === 'POST') {
        accepts++;
        return accepts === 1
          ? {
              status: 409,
              body: { error: { code: 'privileges_changed', message: 'x', details: null } },
            }
          : {
              status: 200,
              body: src({
                privileges: excess((body as { digest: string }).digest),
                risk: {
                  accepted: true,
                  accepted_at: '2026-12-04T10:00:00Z',
                  accepted_by: 'admin',
                  digest: DIGEST,
                  current: true,
                },
              }),
            };
      }
      return undefined;
    });
    await show();
    const card = await screen.findByTestId('sql-card');
    expect(within(card).getByTestId('sql-blocked')).toHaveTextContent('Collection waits');
    fireEvent.click(within(card).getByTestId('sql-accept'));
    const dlg = await screen.findByTestId('sql-accept-dialog');
    const doBtn = within(dlg).getByTestId('sql-accept-do');
    expect(doBtn).toBeDisabled();
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(doBtn);
    await within(dlg).findByTestId('sql-accept-changed');
    const posts = () => calls.filter((c) => c.url === '/api/infra/sql/5/privileges/accept');
    expect(posts()[0].body).toEqual({ digest: DIGEST, confirm: 'accept_risk' });
    expect((within(dlg).getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('sql-accept-do'));
    await waitFor(() => expect(posts()).toHaveLength(2));
    await waitFor(() => expect(screen.queryByTestId('sql-accept-dialog')).toBeNull());
    expect(await within(card).findByTestId('sql-accepted')).toHaveTextContent('admin');
    expect(within(card).getByTestId('sql-withdraw')).toBeInTheDocument();
  });

  it('withdraw asks first; check now posts', async () => {
    const s = src({
      privileges: excess(),
      risk: {
        accepted: true,
        accepted_at: '2026-12-04T10:00:00Z',
        accepted_by: 'admin',
        digest: DIGEST,
        current: true,
      },
    });
    const calls = setup({ source: s }, (m, url) => {
      if (url === '/api/infra/sql/5/privileges/accept' && m === 'DELETE')
        return { status: 200, body: src({ privileges: excess() }) };
      if (url === '/api/infra/sql/5/privileges/check' && m === 'POST')
        return { status: 200, body: src({ privileges: excess(DIGEST2) }) };
      return undefined;
    });
    await show();
    const card = await screen.findByTestId('sql-card');
    fireEvent.click(within(card).getByTestId('sql-withdraw'));
    const dlg = await screen.findByTestId('sql-withdraw-dialog');
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);
    fireEvent.click(within(dlg).getByTestId('sql-withdraw-do'));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE')).toBe(true));
    fireEvent.click(await within(card).findByTestId('sql-check'));
    await waitFor(() =>
      expect(calls.some((c) => c.url === '/api/infra/sql/5/privileges/check')).toBe(true),
    );
  });

  it('viewer: the card and the state, no actions', async () => {
    setup({ viewer: true, source: src({ privileges: excess() }) });
    await show();
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    const card = await screen.findByTestId('sql-card');
    expect(within(card).getByTestId('sql-blocked')).toBeInTheDocument();
    expect(within(card).queryByRole('button')).toBeNull();
  });

  it('Hebrew at phone width', async () => {
    stubViewport(390);
    setup({ lang: 'he', source: src({ topology: 'fci', fci_owner_node: 'NODE2' }) });
    await show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const card = await screen.findByTestId('sql-card');
    expect(
      screen.getByRole('heading', { name: 'SQL Server (מופע ברירת מחדל)' }),
    ).toBeInTheDocument();
    expect(within(card).getByTestId('sql-fci-owner')).toHaveTextContent('הצומת הבעלים: NODE2');
    expect(await within(card).findByTestId('sql-sum-jobs')).toHaveTextContent('משימות שנכשלו');
  });
});

describe('[infra-S5] owner item 40: databases skipped by the rights check', () => {
  const skipped = (n: number) => priv({ notes: [`databases_skipped: ${n}`] as never });

  it('pure: the count from the note, null without it', () => {
    expect(databasesSkippedOf({ notes: ['broad_read', 'databases_skipped: 12'] })).toBe(12);
    expect(databasesSkippedOf({ notes: ['database_unreadable: x'] })).toBeNull();
    expect(databasesSkippedOf({})).toBeNull();
  });

  it('the count with the setting linked (admin); none without the note', async () => {
    setup({ source: src({ privileges: skipped(12) }) });
    await show();
    const card = await screen.findByTestId('sql-card');
    const line = within(card).getByTestId('sql-dbs-skipped');
    expect(line).toHaveAttribute('data-n', '12');
    expect(line).toHaveTextContent(
      '12 databases not checked by the skip rule: Databases the SQL rights check skips',
    );
    expect(within(line).getByTestId('sql-dbs-skipped-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_sql_privilege_skip_dbs',
    );
  });

  it('no note: no line', async () => {
    setup();
    await show();
    const card = await screen.findByTestId('sql-card');
    expect(within(card).queryByTestId('sql-dbs-skipped')).toBeNull();
  });

  it('viewer: the count, the setting named without a link; Hebrew', async () => {
    setup({ viewer: true, lang: 'he', source: src({ privileges: skipped(1) }) });
    await show();
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    await waitFor(() => expect(i18n.language).toBe('he'));
    const line = await screen.findByTestId('sql-dbs-skipped');
    expect(line).toHaveTextContent('מסד נתונים 1 לא נבדק בגלל כלל הדילוג:');
    expect(within(line).queryByRole('link')).toBeNull();
  });
});
