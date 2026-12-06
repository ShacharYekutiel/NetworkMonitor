// [dash-D1] D1-F10: the import wizard (file → dry run → mapping preview → apply with the digest)
// and the user-delete dashboards choice.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import { DashWrap, dashRoutes, mockFetchHeaders, type HCall } from '../../test/dash';
import { mkDashboard, mkDefinition } from '../../test/dashFixtures';
import type { DashboardImportPreview } from '../../api/dashboards';
import { adminUser } from '../../test/v13';
import { UserDeleteDashboards } from '../../components/dash/UserDeleteDashboards';
import { afterImport, fileParts, importMapping } from './ImportWizard';
import { mkWidget } from '../../test/dashFixtures';
import { DashRoutes } from './DashRoutes';

const FILE = {
  netmon_dashboard: 1,
  exported_at: '',
  product_version: '1.9',
  name: 'Core',
  definition: mkDefinition([]),
  refs: {},
};
const PREVIEW: DashboardImportPreview = {
  name: 'Core',
  widget_count: 3,
  digest: 'abc',
  refs: [
    {
      ref: 'r1',
      wanted: { kind: 'device', name: 'core-sw1', host: '10.0.0.1' },
      status: 'matched',
      match: { id: 7, label: 'core-sw1 (10.0.0.1)' },
      candidates: [],
    },
    {
      ref: 'r2',
      wanted: { kind: 'group', path: ['HQ', 'Lab'] },
      status: 'ambiguous',
      match: null,
      candidates: [
        { id: 3, label: 'HQ / Lab' },
        { id: 4, label: 'HQ / Lab (2)' },
      ],
    },
    {
      ref: 'r3',
      wanted: {
        kind: 'sensor',
        device: { name: 'gone', host: null },
        sensor: { name: 'Ping', type: 'ping' },
      },
      status: 'unresolved',
      match: null,
      candidates: [],
    },
  ],
  warnings: ['1 widget uses an infrastructure binding that is not available'],
};

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[dash-D1] import mapping', () => {
  it('my choices; ambiguous ones not chosen stay unresolved; matched ones use the proposal', () => {
    expect(importMapping(PREVIEW, {})).toEqual({ r2: null });
    expect(importMapping(PREVIEW, { r2: 4, r1: null })).toEqual({ r1: null, r2: 4 });
  });
});

describe('[dash-D1] import wizard', () => {
  function setup(apply: (b: unknown) => { status: number; body?: unknown }): HCall[] {
    return mockFetchHeaders(
      dashRoutes({ dashboards: true }, (m, url, body) => {
        if (m === 'POST' && url === '/api/dashboards/import')
          return (body as { dry_run: boolean }).dry_run
            ? { status: 200, body: PREVIEW }
            : apply(body);
        if (url === '/api/teams/mine') return { status: 200, body: { items: [] } };
        if (m === 'GET' && url === '/api/dashboards/12')
          return { status: 200, body: mkDashboard(12, mkDefinition([]), { name: 'Core' }) };
        if (m === 'POST' && url.endsWith('/data'))
          return {
            status: 200,
            body: {
              dashboard_id: 12,
              revision: 3,
              definition_changed: false,
              generated_at: '',
              variables: {},
              widgets: {},
              subscribe: { sensor_ids: [], device_ids: [], binding_ids: [] },
              pending: [],
              retry_after_ms: null,
            },
          };
        return undefined;
      }),
    );
  }
  const go = () =>
    render(
      <DashWrap path="/dashboards/import" pattern="/dashboards/*">
        <DashRoutes />
      </DashWrap>,
    );
  const upload = async (text: string) => {
    const input = (await screen.findByTestId('import-file')) as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File([text], 'core.json', { type: 'application/json' })] },
    });
  };

  it('a file that is not JSON is refused before any request', async () => {
    const calls = setup(() => ({ status: 500 }));
    go();
    await upload('not json');
    expect(
      await screen.findByText('This is not a dashboard file (it is not valid JSON).'),
    ).toBeInTheDocument();
    expect(screen.getByTestId('import-preview')).toBeDisabled();
    expect(calls.some((c) => c.url === '/api/dashboards/import')).toBe(false);
  });

  it('dry run → the mapping (LTR references, ambiguous chosen) → apply with the digest', async () => {
    let applied: Record<string, unknown> | null = null;
    const calls = setup((b) => {
      applied = b as Record<string, unknown>;
      return { status: 201, body: mkDashboard(12, mkDefinition([]), { name: 'Core' }) };
    });
    go();
    await upload(JSON.stringify(FILE));
    await waitFor(() => expect(screen.getByTestId('import-preview')).not.toBeDisabled());
    fireEvent.click(screen.getByTestId('import-preview'));
    const step = await screen.findByTestId('import-preview-step');
    const dry = calls.find((c) => c.url === '/api/dashboards/import')!.body as Record<
      string,
      unknown
    >;
    expect(dry).toEqual({
      file_name: 'core.json',
      file: FILE,
      owner: { kind: 'personal' },
      dry_run: true,
    });
    const rows = within(step).getAllByTestId('import-ref');
    expect(rows.map((r) => r.getAttribute('data-status'))).toEqual([
      'matched',
      'ambiguous',
      'unresolved',
    ]);
    expect(
      within(rows[0])
        .getByText(/core-sw1 \(10\.0\.0\.1\)/, { selector: 'bdi' })
        .getAttribute('dir'),
    ).toBe('ltr');
    expect(
      within(step).getByText('1 widget uses an infrastructure binding that is not available'),
    ).toBeInTheDocument();
    fireEvent.change(within(rows[1]).getByTestId('import-map-r2'), { target: { value: '4' } });
    fireEvent.click(screen.getByTestId('import-apply'));
    await waitFor(() => expect(applied).not.toBeNull());
    expect(applied).toEqual({
      file_name: 'core.json',
      file: FILE,
      owner: { kind: 'personal' },
      name: 'Core',
      dry_run: false,
      digest: 'abc',
      mapping: { r2: 4 },
    });
    expect(await screen.findByTestId('dash-view')).toBeInTheDocument();
  });

  it('import_digest_mismatch: preview again', async () => {
    setup(() => ({
      status: 409,
      body: { error: { code: 'import_digest_mismatch', message: 'x', details: null } },
    }));
    go();
    await upload(JSON.stringify(FILE));
    await waitFor(() => expect(screen.getByTestId('import-preview')).not.toBeDisabled());
    fireEvent.click(screen.getByTestId('import-preview'));
    fireEvent.click(await screen.findByTestId('import-apply'));
    expect(
      await screen.findByText('The file changed since the preview. Preview it again.'),
    ).toBeInTheDocument();
  });
});

describe('[dash-D1] user delete with dashboards', () => {
  it('delete them, or give them to a user / team: the DELETE query carries the choice', async () => {
    const calls = mockFetchHeaders(
      dashRoutes({}, (m, url) => {
        if (url.startsWith('/api/users?'))
          return {
            status: 200,
            body: {
              items: [
                adminUser,
                { ...adminUser, id: 3, username: 'dana' },
                { ...adminUser, id: 4, username: 'gone' },
              ],
            },
          };
        if (url === '/api/teams')
          return { status: 200, body: { items: [{ id: 2, name: 'Infra' }] } };
        if (m === 'DELETE') return { status: 204 };
        return undefined;
      }),
    );
    const onDone = vi.fn();
    render(
      <DashWrap>
        <UserDeleteDashboards
          user={{ ...adminUser, id: 4, username: 'gone' } as never}
          count={3}
          onDone={onDone}
          onClose={vi.fn()}
        />
      </DashWrap>,
    );
    expect(
      await screen.findByText('gone owns 3 personal dashboards. What should happen to them?'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Give them to a user'));
    expect(screen.getByTestId('udel-confirm')).toBeDisabled();
    const sel = screen.getByTestId('udel-user') as HTMLSelectElement;
    await waitFor(() =>
      expect([...sel.options].map((o) => o.textContent)).toEqual(['—', 'admin', 'dana']),
    );
    fireEvent.change(sel, { target: { value: '3' } });
    fireEvent.click(screen.getByTestId('udel-confirm'));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(calls.find((c) => c.method === 'DELETE')!.url).toBe(
      '/api/users/4?dashboards=transfer&to_user_id=3',
    );
  });

  it('team option only when teams can be listed; delete them', async () => {
    const calls = mockFetchHeaders(
      dashRoutes({}, (m, url) => {
        if (url.startsWith('/api/users?')) return { status: 200, body: { items: [] } };
        if (url === '/api/teams')
          return {
            status: 409,
            body: { error: { code: 'feature_disabled', message: 'x', details: null } },
          };
        if (m === 'DELETE') return { status: 204 };
        return undefined;
      }),
    );
    render(
      <DashWrap>
        <UserDeleteDashboards
          user={{ ...adminUser, id: 4, username: 'gone' } as never}
          count={1}
          onDone={vi.fn()}
          onClose={vi.fn()}
        />
      </DashWrap>,
    );
    await screen.findByText(/owns 1 personal/);
    expect(screen.queryByLabelText('Give them to a team')).toBeNull();
    fireEvent.click(screen.getByTestId('udel-confirm'));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE')).toBe(true));
    expect(calls.find((c) => c.method === 'DELETE')!.url).toBe('/api/users/4?dashboards=delete');
  });
});

// ---------------------------------------------------------------------------------------------
// [infra-F0] IT-X18: binding references, templates, per-widget state after the import
// ---------------------------------------------------------------------------------------------
const tree = {
  groups: [
    {
      id: 1,
      name: 'G',
      parent_id: null,
      sort_order: 0,
      status: 'up',
      status_counts: null,
      children: [],
      devices: [
        { id: 7, name: 'nas-2', host: 'h', status: 'up', sensors: [], sort_order: 0 },
        { id: 8, name: 'sw', host: 'h', status: 'up', sensors: [], sort_order: 0 },
      ],
    },
  ],
};
const IFILE = {
  ...FILE,
  definition: mkDefinition(
    [
      mkWidget('cpu', 'gauge', 0, 0, 3, 3, { title: { en: 'CPU', he: 'מעבד' } }),
      mkWidget('vols', 'table', 0, 3, 12, 6, {
        title: null,
        bind: {
          view: { template: 'qa_appliance', view: 'volumes', scope: { var: 'app' } },
        } as never,
      }),
      mkWidget('vm', 'value', 3, 0, 3, 3, { title: { en: 'VMs', he: 'מכונות' } }),
      mkWidget('db', 'value', 6, 0, 3, 3, { title: { en: 'Databases', he: 'מסדי נתונים' } }),
    ],
    {
      variables: [
        {
          key: 'app',
          type: 'binding',
          label: { en: 'Appliance', he: 'מכשיר' },
          default: { ref: 'b2' } as never,
          filter: { template: 'qa_appliance' },
        },
      ],
    },
  ),
};
const IPREVIEW: DashboardImportPreview = {
  name: 'Appliances',
  widget_count: 4,
  digest: 'd1',
  refs: [
    {
      ref: 'b1',
      wanted: {
        kind: 'binding',
        template: 'qa_appliance',
        device: { name: 'nas-1', host: '10.0.0.5' },
        instance_key: '',
      },
      status: 'unresolved',
      match: null,
      candidates: [],
      used_by: ['cpu'],
      reason: 'no_device',
    },
    {
      ref: 'b2',
      wanted: {
        kind: 'binding',
        template: 'qa_appliance',
        device: { name: 'nas-2', host: null },
        instance_key: '',
      },
      status: 'unresolved',
      match: null,
      candidates: [],
      used_by: ['var:app'],
      reason: 'not_bound',
    },
  ],
  templates: [
    {
      template: 'qa_appliance',
      name: { en: 'QA appliance', he: 'מכשיר בדיקה' },
      state: 'available',
      widgets: ['cpu', 'vols'],
    },
    { template: 'vmware_vcenter', name: null, state: 'not_installed', widgets: ['vm'] },
    {
      template: 'mssql',
      name: { en: 'SQL Server', he: 'SQL Server' },
      state: 'feature_off',
      widgets: ['db'],
    },
  ],
  warnings: [
    '2 widgets use bindings that could not be matched',
    '1 widget uses templates not installed here',
    '1 widget needs an infrastructure feature that is OFF',
  ],
};

describe('[infra-F0] IT-X18 import: what will not work, before apply', () => {
  it('afterImport: unresolved refs, an unset variable, templates not installed / feature OFF', () => {
    const parts = fileParts(IFILE);
    const a = afterImport(IPREVIEW, {}, parts);
    expect(Object.fromEntries(a)).toEqual({
      cpu: [{ problem: 'not_found' }],
      vols: [{ problem: 'variable_unset', variable: 'app' }],
      vm: [{ problem: 'not_found' }],
      db: [{ problem: 'feature_off' }],
    });
    // as the server lists it: a variable default's used_by also names the widgets using the
    // variable; they ask for a value, they are not "not found"
    const asServer = {
      ...IPREVIEW,
      refs: [IPREVIEW.refs[0], { ...IPREVIEW.refs[1], used_by: ['vols', 'var:app'] }],
    };
    expect(afterImport(asServer, {}, parts).get('vols')).toEqual([
      { problem: 'variable_unset', variable: 'app' },
    ]);
    // a ref given a target no longer counts
    expect(afterImport(IPREVIEW, { b1: 31 }, parts).has('cpu')).toBe(false);
    // an older server (no used_by / templates): nothing derived
    const old = {
      ...IPREVIEW,
      templates: undefined,
      refs: IPREVIEW.refs.map(({ used_by: _u, reason: _r, ...x }) => x),
    };
    expect(afterImport(old as DashboardImportPreview, {}, parts).size).toBe(0);
  });

  function setupI(
    preview: DashboardImportPreview,
    apply: (b: unknown) => void,
    lang: 'en' | 'he' = 'en',
    extra?: (url: string) => { status: number; body?: unknown } | undefined,
  ) {
    return mockFetchHeaders(
      dashRoutes({ dashboards: true, lang }, (m, url, body) => {
        const x = extra?.(url);
        if (x) return x;
        if (m === 'POST' && url === '/api/dashboards/import') {
          if ((body as { dry_run: boolean }).dry_run) return { status: 200, body: preview };
          apply(body);
          return {
            status: 422,
            body: { error: { code: 'validation_error', message: 'stop', details: null } },
          };
        }
        if (url === '/api/teams/mine') return { status: 200, body: { items: [] } };
        if (url.startsWith('/api/tree')) return { status: 200, body: tree };
        if (url === '/api/devices/7/bindings')
          return {
            status: 200,
            body: {
              items: [
                {
                  id: 31,
                  template_id: 'qa_appliance',
                  template_name: { en: 'QA appliance', he: 'מכשיר בדיקה' },
                  instance_key: '',
                },
                {
                  id: 40,
                  template_id: 'other',
                  template_name: { en: 'Other', he: 'אחר' },
                  instance_key: '',
                },
              ],
            },
          };
        if (url === '/api/devices/8/bindings') return { status: 200, body: { items: [] } };
        return undefined;
      }),
    );
  }
  const goI = async (file: unknown) => {
    render(
      <DashWrap path="/dashboards/import" pattern="/dashboards/*">
        <DashRoutes />
      </DashWrap>,
    );
    const input = (await screen.findByTestId('import-file')) as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File([JSON.stringify(file)], 'a.json', { type: 'application/json' })] },
    });
    await waitFor(() => expect(screen.getByTestId('import-preview')).not.toBeDisabled());
    fireEvent.click(screen.getByTestId('import-preview'));
    return screen.findByTestId('import-preview-step');
  };

  it('reasons, used-by titles (widgets and variables), templates with state, count lines, per-widget after-state', async () => {
    setupI(IPREVIEW, () => undefined);
    const step = await goI(IFILE);
    const rows = within(step).getAllByTestId('import-ref');
    expect(within(rows[0]).getByTestId('import-reason').textContent).toBe(
      'No device with this name or address here.',
    );
    expect(within(rows[1]).getByTestId('import-reason').textContent).toContain('not bound to it');
    expect(within(rows[0]).getByTestId('import-used-by').textContent).toBe('Used by: CPU');
    expect(within(rows[1]).getByTestId('import-used-by').textContent).toBe(
      'Used by: variable Appliance',
    );
    const tpls = within(step).getAllByTestId('import-template');
    expect(tpls.map((t) => t.getAttribute('data-state'))).toEqual([
      'available',
      'not_installed',
      'feature_off',
    ]);
    expect(tpls[1].textContent).toContain('vmware_vcenter');
    expect(tpls[1].textContent).toContain('Not installed here');
    expect(tpls[1].textContent).toContain('Used by: VMs');
    expect(tpls[2].textContent).toContain('SQL Server');
    expect(tpls[2].textContent).toContain('Used by: Databases');
    expect(
      within(step).getByText('2 widgets use bindings that could not be matched'),
    ).toBeInTheDocument();
    const after = within(step).getAllByTestId('import-after-widget');
    expect(after.map((x) => x.textContent)).toEqual([
      'CPU: shows “Not found — edit or remove”',
      'Table “vols”: asks to choose Appliance',
      'VMs: shows “Not found — edit or remove”',
      'Databases: unavailable until its infrastructure feature is turned on',
    ]);
  });

  it('binding picker: a device → its binding of the template (server label); the mapping sends its id', async () => {
    let applied: Record<string, unknown> | null = null;
    setupI(IPREVIEW, (b) => {
      applied = b as Record<string, unknown>;
    });
    const step = await goI(IFILE);
    const row = within(step).getAllByTestId('import-ref')[0];
    // a server before IT-X20 (GET /api/bindings → 404): the device-then-bindings finder
    const dev = await within(row).findByTestId('import-binding-device');
    await waitFor(() => expect(within(dev).getAllByRole('option')).toHaveLength(3));
    fireEvent.change(dev, { target: { value: '8' } });
    expect(await within(row).findByTestId('import-binding-none')).toBeInTheDocument();
    fireEvent.change(dev, { target: { value: '7' } });
    const map = within(row).getByTestId('import-map-b1') as HTMLSelectElement;
    await waitFor(() => expect(map.value).toBe('31'));
    expect(within(map).getByRole('option', { name: 'nas-2 / QA appliance' })).toBeInTheDocument();
    // CPU is no longer listed as broken
    expect(
      within(step)
        .getAllByTestId('import-after-widget')
        .map((x) => x.getAttribute('data-widget')),
    ).not.toContain('cpu');
    fireEvent.click(screen.getByTestId('import-apply'));
    await waitFor(() => expect(applied).not.toBeNull());
    expect(applied!.mapping).toEqual({ b1: 31 });
  });

  // regression (CI flake on c4f5d6a): Apply clicked right after the commit that shows the found
  // binding — before React's passive effects ran — sent the previous render's (empty) mapping,
  // because the mutation read `chosen` from a closure that `useMutation` updates in an effect.
  // A MutationObserver callback is the earliest point after that commit, so this is deterministic.
  it('apply right after the found binding is shown sends it (no stale mapping)', async () => {
    let applied: Record<string, unknown> | null = null;
    setupI(IPREVIEW, (b) => {
      applied = b as Record<string, unknown>;
    });
    const step = await goI(IFILE);
    const row = within(step).getAllByTestId('import-ref')[0];
    const dev = await within(row).findByTestId('import-binding-device');
    await waitFor(() => expect(within(dev).getAllByRole('option')).toHaveLength(3));
    const map = within(row).getByTestId('import-map-b1') as HTMLSelectElement;
    const clicked = new Promise<void>((resolve) => {
      const mo = new MutationObserver(() => {
        if (map.value !== '31') return;
        mo.disconnect();
        screen.getByTestId('import-apply').click();
        resolve();
      });
      mo.observe(map, { childList: true, subtree: true });
    });
    fireEvent.change(dev, { target: { value: '7' } });
    await clicked;
    await waitFor(() => expect(applied).not.toBeNull());
    expect(applied!.mapping).toEqual({ b1: 31 });
  });

  it('an older server (no used_by / reason / templates) renders as before', async () => {
    const old = {
      ...IPREVIEW,
      templates: undefined,
      refs: IPREVIEW.refs.map(({ used_by: _u, reason: _r, ...x }) => x),
    };
    setupI(old as DashboardImportPreview, () => undefined);
    const step = await goI(IFILE);
    expect(within(step).queryByTestId('import-reason')).toBeNull();
    expect(within(step).queryByTestId('import-used-by')).toBeNull();
    expect(within(step).queryByTestId('import-templates')).toBeNull();
    expect(within(step).queryByTestId('import-after')).toBeNull();
    expect(within(step).getAllByTestId('import-ref')).toHaveLength(2);
  });

  it('Hebrew: titles, reasons and states in Hebrew', async () => {
    await i18n.changeLanguage('he');
    setupI(IPREVIEW, () => undefined, 'he');
    const step = await goI(IFILE);
    expect(within(step).getAllByTestId('import-reason')[0].textContent).toBe(
      'אין כאן התקן בשם או בכתובת האלה.',
    );
    expect(within(step).getAllByTestId('import-used-by')[0].textContent).toBe('בשימוש ב: מעבד');
    expect(within(step).getAllByTestId('import-template')[1].textContent).toContain(
      'לא מותקנת כאן',
    );
    expect(within(step).getAllByTestId('import-after-widget')[1].textContent).toBe(
      'טבלה „vols”: יבקש לבחור מכשיר',
    );
    await i18n.changeLanguage('en');
  });

  // [infra-F0] IT-X26: server-written warning lines in the viewer's language
  const L10N_WARN = [
    {
      en: '2 widgets use bindings that could not be matched',
      he: '2 וידג׳טים משתמשים בשיוכים שלא הותאמו',
    },
    {
      en: '1 widget uses templates not installed here',
      he: 'וידג׳ט אחד משתמש בתבניות שלא מותקנות כאן',
    },
    null,
  ] as DashboardImportPreview['warnings_l10n'];

  it('IT-X26: warnings_l10n in Hebrew, item by item; a null item → the plain line', async () => {
    await i18n.changeLanguage('he');
    setupI({ ...IPREVIEW, warnings_l10n: L10N_WARN }, () => undefined, 'he');
    const step = await goI(IFILE);
    const lines = within(step).getAllByTestId('import-warning');
    expect(lines.map((x) => x.textContent)).toEqual([
      '2 וידג׳טים משתמשים בשיוכים שלא הותאמו',
      'וידג׳ט אחד משתמש בתבניות שלא מותקנות כאן',
      '1 widget needs an infrastructure feature that is OFF',
    ]);
    expect(lines[0].getAttribute('dir')).toBe('auto');
    await i18n.changeLanguage('en');
  });

  it('IT-X26: English viewer → the en texts; warnings_l10n null or absent → the plain lines', async () => {
    setupI({ ...IPREVIEW, warnings_l10n: L10N_WARN }, () => undefined);
    let step = await goI(IFILE);
    expect(within(step).getAllByTestId('import-warning')[1].textContent).toBe(
      '1 widget uses templates not installed here',
    );
    cleanup();
    vi.unstubAllGlobals();
    await i18n.changeLanguage('he');
    setupI({ ...IPREVIEW, warnings_l10n: null }, () => undefined, 'he');
    step = await goI(IFILE);
    expect(
      within(step)
        .getAllByTestId('import-warning')
        .map((x) => x.textContent),
    ).toEqual(IPREVIEW.warnings);
    await i18n.changeLanguage('en');
  });

  it('IT-X21: the finder lists the template’s bindings on every device (one per instance); no device step', async () => {
    let applied: Record<string, unknown> | null = null;
    const calls = setupI(
      IPREVIEW,
      (b) => {
        applied = b as Record<string, unknown>;
      },
      'en',
      (url) =>
        url.startsWith('/api/bindings?')
          ? {
              status: 200,
              body: {
                items: [
                  {
                    id: 51,
                    device: { id: 9, name: 'nas-9', host: '10.0.0.9' },
                    template_id: 'qa_appliance',
                    template_name: { en: 'QA appliance', he: 'מכשיר בדיקה' },
                    template_version: 1,
                    instance_key: 'A',
                    state: 'active',
                    feature_on: true,
                    version_status: 'supported',
                    label: 'nas-9 / QA appliance (A)',
                  },
                  {
                    id: 52,
                    device: { id: 9, name: 'nas-9', host: '10.0.0.9' },
                    template_id: 'qa_appliance',
                    template_name: { en: 'QA appliance', he: 'מכשיר בדיקה' },
                    template_version: 1,
                    instance_key: 'B',
                    state: 'active',
                    feature_on: true,
                    version_status: 'supported',
                    label: 'nas-9 / QA appliance (B)',
                  },
                ],
                total: 2,
                next_cursor: null,
              },
            }
          : undefined,
    );
    const step = await goI(IFILE);
    const row = within(step).getAllByTestId('import-ref')[0];
    const find = (await within(row).findByTestId('import-binding-find')) as HTMLSelectElement;
    await waitFor(() => expect(find.options.length).toBe(3));
    expect(within(row).queryByTestId('import-binding-device')).toBeNull();
    expect(find.getAttribute('aria-label')).toBe('Or choose a binding of this template:');
    expect(calls.find((c) => c.url.startsWith('/api/bindings?'))!.url).toContain(
      'template=qa_appliance',
    );
    fireEvent.change(find, { target: { value: '52' } });
    const map = within(row).getByTestId('import-map-b1') as HTMLSelectElement;
    await waitFor(() => expect(map.value).toBe('52'));
    expect(
      within(map).getByRole('option', { name: 'nas-9 / QA appliance (B)' }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('import-apply'));
    await waitFor(() => expect(applied).not.toBeNull());
    expect(applied!.mapping).toEqual({ b1: 52 });
    expect(calls.some((c) => /\/api\/devices\/\d+\/bindings/.test(c.url))).toBe(false);
  });
});
