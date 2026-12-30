// [infra-S7] NL-V 5: move warnings (api.md § tree-move "[infra-S7] warnings"). The helper: known
// warnings only, one per device, the plain-text notice in en / he with two devices named then
// "(+N more)", the device an "Open device" action would open; a move's call site (drag and drop in
// the tree) shows one non-blocking notice after the move, nothing when the list is empty.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import type { ReactNode } from 'react';
import i18n, { setLanguage } from '../i18n';
import { AuthProvider } from './auth';
import { ThemeProvider } from './theme';
import { ToastProvider } from '../components/toast';
import { TreeNav } from '../components/Tree';
import type { InfraT } from '../i18n/infra';
import {
  moveWarningsOf,
  moveWarningTarget,
  moveWarningText,
  type MoveWarning,
} from '../lib/moveWarnings';
import { mkOp } from '../test/opsFixtures';

const ti: InfraT = (k, o) => i18n.t(`infra.${k}`, o ?? {});
const w = (id: number, name = `dev${id}`): MoveWarning => ({
  code: 'vhost_credential_not_sent',
  device_id: id,
  device: name,
});
const strip = (s: string | null) => (s ?? '').replace(/[⁨⁩]/g, '');

beforeEach(async () => {
  setLanguage('en', false);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S7] move warnings: the helper', () => {
  it('reads only known warnings, once per device; no key / [] → none', () => {
    expect(
      moveWarningsOf({
        warnings: [w(1), w(1), { code: 'other', device_id: 2, device: 'x' }, w(3)],
      }),
    ).toEqual([w(1), w(3)]);
    expect(moveWarningsOf({ warnings: [] })).toEqual([]);
    expect(moveWarningsOf({ id: 4 })).toEqual([]);
    expect(moveWarningsOf(null)).toEqual([]);
    expect(moveWarningText(ti, [])).toBeNull();
  });

  it('en: one device; two; more than two → "(+N more)"', () => {
    expect(strip(moveWarningText(ti, [w(1, 'sp-farm')]))).toBe(
      "Credentials won't be sent to: sp-farm: it has a site-name (vhost) check.",
    );
    expect(strip(moveWarningText(ti, [w(1), w(2)]))).toBe(
      "Credentials won't be sent to: dev1, dev2: they have a site-name (vhost) check.",
    );
    const eight = [1, 2, 3, 4, 5, 6, 7, 8].map((i) => w(i));
    expect(strip(moveWarningText(ti, eight))).toBe(
      "Credentials won't be sent to: dev1, dev2 (+6 more): they have a site-name (vhost) check.",
    );
    // names are isolated in their own direction
    expect(moveWarningText(ti, [w(1, 'sp-farm')])).toContain('\u2068sp-farm\u2069');
  });

  it('he: the same, with "(ועוד N)"', async () => {
    await i18n.changeLanguage('he');
    expect(strip(moveWarningText(ti, [w(1, 'sp-farm')]))).toBe(
      'פרטי כניסה לא יישלחו אל: sp-farm: יש לו בדיקה עם שם אתר (vhost).',
    );
    const seven = [1, 2, 3, 4, 5, 6, 7].map((i) => w(i));
    expect(strip(moveWarningText(ti, seven))).toBe(
      'פרטי כניסה לא יישלחו אל: dev1, dev2 (ועוד 5): יש להם בדיקה עם שם אתר (vhost).',
    );
  });

  it('the device an "Open device" action would open: the first', () => {
    expect(moveWarningTarget([w(7), w(3)])).toBe(7);
    expect(moveWarningTarget([])).toBeNull();
  });
});

// ---- one call site: drag and drop in the tree (POST /api/tree/move) ----
const counts = { up: 1, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 1 };
const device = (id: number, name: string) => ({
  id,
  name,
  host: `10.0.0.${id}`,
  enabled: true,
  status: 'up',
  status_counts: counts,
  in_maintenance: false,
  parent_device_id: null,
  sensors: [],
});
const group = (
  id: number,
  name: string,
  parent: number | null,
  children: unknown[],
  devices: unknown[],
) => ({
  id,
  name,
  parent_id: parent,
  status: 'up',
  status_counts: counts,
  children,
  devices,
});
const TREE = {
  groups: [
    group(
      1,
      'Root',
      null,
      [group(2, 'Branch', 1, [], [])],
      [device(3, 'sp-farm'), device(4, 'edge-sw')],
    ),
  ],
};

const emptySummary = { running: 0, queued: 0, unseen: 0, unseen_failed: 0, unseen_partial: 0 };
function mockFetch(warnings: MoveWarning[]) {
  const moveOp = (n: number) =>
    mkOp(91, 'tree.move', {
      counters: { moved_devices: n },
      warnings: warnings.map((x) => ({
        code: x.code,
        message: `device ${x.device} has a check with vhost: its http_api credential is not sent`,
        params: { device_id: x.device_id, device: x.device },
      })),
      warnings_total: warnings.length,
    });
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const json = (status: number, body: unknown) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.startsWith('/api/setup/status')) return json(200, { setup_required: false });
      if (url.startsWith('/api/auth/me'))
        return json(200, {
          user: { id: 1, username: 'admin', role: 'admin', language: 'en', is_active: true },
        });
      if (url.startsWith('/api/settings/public'))
        return json(200, { default_language: 'en', features: {} });
      if (url.startsWith('/api/tree/move/preview') && init?.method === 'POST') {
        const body = JSON.parse(String(init.body));
        return json(200, {
          target_group_id: body.target_group_id,
          moved: { device_ids: body.device_ids, group_ids: body.group_ids },
          skipped: { device_ids: [], group_ids: [] },
          devices_affected: 1,
          effects: [],
        });
      }
      // [ops] the move is one tree.move operation; it finishes with the NL-V 5 warnings
      // (api.md § [ops] Types "Warnings": {code, message, params})
      if (url === '/api/operations' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body));
        return json(202, { operation: moveOp(body.params.device_ids.length), replayed: false });
      }
      if (url.startsWith('/api/operations/seen')) return json(200, { summary: emptySummary });
      if (url.startsWith('/api/operations/91')) return json(200, moveOp(1));
      if (url.startsWith('/api/tree')) return json(200, TREE);
      if (url.startsWith('/api/sensor-types')) return json(200, { items: [] });
      return json(404, { error: { code: 'not_found', message: 'nf', details: null } });
    }),
  );
}
function wrap(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <ToastProvider>
          <MemoryRouter>
            <AuthProvider>{children}</AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}
function dataTransfer() {
  const data: Record<string, string> = {};
  return {
    data,
    effectAllowed: 'all',
    dropEffect: 'none',
    setData: (k: string, v: string) => (data[k] = v),
    getData: (k: string) => data[k] ?? '',
    setDragImage: vi.fn(),
    types: [] as string[],
  };
}
async function dragToBranch() {
  render(wrap(<TreeNav />));
  const src = (await screen.findByText('sp-farm')).closest('a') as HTMLElement;
  await waitFor(() => expect(src).toHaveAttribute('draggable', 'true'));
  const dt = dataTransfer();
  fireEvent.dragStart(src, { dataTransfer: dt });
  const target = ((await screen.findByText('Branch')).closest('a') as HTMLElement).closest(
    '[data-drop-target]',
  ) as HTMLElement;
  fireEvent.dragEnter(target, { dataTransfer: dt });
  fireEvent.dragOver(target, { dataTransfer: dt });
  fireEvent.drop(target, { dataTransfer: dt });
  const dlg = await screen.findByTestId('move-confirm');
  await waitFor(() => expect(within(dlg).getByTestId('move-confirm-ok')).toBeEnabled());
  fireEvent.click(within(dlg).getByTestId('move-confirm-ok'));
  // [ops] the dialog stays on the finished operation (its result and warnings) until closed
  await waitFor(() => expect(within(dlg).getByText(/Moved/i)).toBeInTheDocument());
  return dlg;
}

// [ops] x [infra-S7] (1.9.0): the tree move is one `tree.move` operation; its `warnings` give the same
// notice as a direct move (one toast), and the dialog that started it shows them under the result.
describe('[infra-S7] move warnings: the tree move shows one notice', () => {
  const TEXT = "Credentials won't be sent to: sp-farm: it has a site-name (vhost) check.";
  it('warnings → one notice naming the device, linked; the move itself succeeded', async () => {
    mockFetch([w(3, 'sp-farm')]);
    const dlg = await dragToBranch();
    const toasts = await screen.findAllByRole('status');
    const notice = toasts.filter((x) =>
      strip(x.textContent).includes("Credentials won't be sent to:"),
    );
    expect(notice).toHaveLength(1);
    expect(strip(notice[0].textContent)).toContain(TEXT);
    expect(strip(within(dlg).getByTestId('op-warnings').textContent)).toBe(TEXT);
  });

  it('no warnings → no notice', async () => {
    mockFetch([]);
    const dlg = await dragToBranch();
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText(/Credentials won't be sent to:/)).toBeNull();
    expect(within(dlg).queryByTestId('op-warnings')).toBeNull();
  });
});
