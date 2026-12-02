// [dash-D1] D1-F10: the import wizard (file → dry run → mapping preview → apply with the digest)
// and the user-delete dashboards choice.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import { DashWrap, dashRoutes, mockFetchHeaders, type HCall } from '../../test/dash';
import { mkDashboard, mkDefinition } from '../../test/dashFixtures';
import type { DashboardImportPreview } from '../../api/dashboards';
import { adminUser } from '../../test/v13';
import { UserDeleteDashboards } from '../../components/dash/UserDeleteDashboards';
import { importMapping } from './ImportWizard';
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
