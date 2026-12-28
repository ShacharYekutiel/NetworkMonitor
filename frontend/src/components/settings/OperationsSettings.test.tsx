// [ops] Settings → Operations and exports: ranges, reasons, save, export disk use.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import type { Settings } from '../../api/types';
import { mockFetch, Wrap } from '../../test/v13';
import { OperationsSettingsTab, OPS_SETTINGS, opsValid } from './OperationsSettings';
import { expectEveryFieldHasHelp, HelpOn } from '../../test/help';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const usage = { used_mb: 5200, free_mb: 900, max_total_mb: 5120, min_free_mb: 1024 };
const limits = (u: typeof usage | null) => ({
  sync: {
    sensor_bulk: 1000,
    tree_move_devices: 5000,
    tree_move_groups: 1000,
    discovery_import: 256,
  },
  exports: {
    direct_max_rows: { 'export.audit_csv': 100000, 'export.assistant_table': 5000 },
    direct_max_devices: { 'export.config_zip': 2000 },
    retention_hours: 72,
    usage: u,
  },
});

/** SETTINGS_RANGES of the backend (services/settings_ops.py since the 1.9.0 integration): key → [default, min, max]. */
function backendRanges(): Record<string, [number, number, number]> {
  const src = readFileSync(
    resolve(__dirname, '../../../../backend/netmon/services/settings_ops.py'),
    'utf8',
  );
  const block = /SETTINGS_RANGES[^{]*\{([\s\S]*?)\n\}/.exec(src)?.[1] ?? '';
  const out: Record<string, [number, number, number]> = {};
  for (const m of block.matchAll(/"(\w+)":\s*\(([\d_]+),\s*([\d_]+),\s*([\d_]+)\)/g))
    out[m[1]] = [m[2], m[3], m[4]].map((x) => Number(x.replace(/_/g, ''))) as [
      number,
      number,
      number,
    ];
  return out;
}

describe('[ops] operations settings tab', () => {
  it('ranges and defaults equal the backend SETTINGS_RANGES, every key has a field (D5, D6)', () => {
    const be = backendRanges();
    expect(Object.keys(be).length).toBeGreaterThan(20);
    const fe = Object.fromEntries(
      Object.values(OPS_SETTINGS)
        .flat()
        .map((d) => [d.key, [d.def, d.min, d.max]]),
    );
    expect(fe).toEqual(be);
  });

  it('validates the ranges', () => {
    const d = OPS_SETTINGS.operations[0];
    expect(opsValid('30', d)).toBe(true);
    expect(opsValid('0', d)).toBe(false);
    expect(opsValid('3651', d)).toBe(false);
    expect(opsValid('1.5', d)).toBe(false);
    expect(opsValid('', d)).toBe(false);
  });

  it('shows defaults, range and reason; saves one card; blocks out-of-range', async () => {
    const calls = mockFetch((m, url) => {
      if (m === 'GET' && url.startsWith('/api/operations/limits'))
        return { status: 200, body: limits(usage) };
      if (m === 'PUT' && url === '/api/settings') return { status: 200, body: {} };
      return undefined;
    });
    render(
      <Wrap>
        <OperationsSettingsTab
          settings={{ operations_retention_days: 45 } as unknown as Settings}
        />
      </Wrap>,
    );
    const ret = screen.getByTestId('ops-operations_retention_days') as HTMLInputElement;
    expect(ret.value).toBe('45');
    expect((screen.getByTestId('ops-exports_concurrency') as HTMLInputElement).value).toBe('2');
    expect(screen.getByTestId('range-operations_retention_days').textContent).toMatch(
      /Range 1–3,650 · default 30/,
    );
    expect(screen.getByText(/30 matches the notification log/)).toBeTruthy();
    const card = screen.getByTestId('ops-settings-operations');
    const save = within(card).getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    fireEvent.change(ret, { target: { value: '0' } });
    expect(save.disabled).toBe(true);
    expect(ret.getAttribute('aria-invalid')).toBe('true');
    fireEvent.change(ret, { target: { value: '60' } });
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    // [1.9] useSettingsForm: only the field changed here is sent (decision 8)
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      operations_retention_days: 60,
    });
    expect(screen.getByTestId('range-discovery_keep_scans').textContent).toMatch(/default 200$/);
    // export disk use, with the visible "refused" reason
    const u = await screen.findByTestId('ops-export-usage');
    expect(u.textContent).toContain('5,200 / 5,120');
    expect(u.textContent).toContain('New exports are refused');
  });

  it('no usage block for a server that sends none', async () => {
    mockFetch((m, url) =>
      m === 'GET' && url.startsWith('/api/operations/limits')
        ? { status: 200, body: limits(null) }
        : undefined,
    );
    render(
      <Wrap>
        <OperationsSettingsTab settings={{} as Settings} />
      </Wrap>,
    );
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Save' })).toHaveLength(3));
    expect(screen.queryByTestId('ops-export-usage')).toBeNull();
  });

  it('[help] every field has its (i) help, with the range and default of OPS_SETTINGS', async () => {
    mockFetch((m, url) =>
      m === 'GET' && url.startsWith('/api/operations/limits')
        ? { status: 200, body: limits(null) }
        : undefined,
    );
    const { container } = render(
      <Wrap>
        <HelpOn>
          <OperationsSettingsTab settings={{} as Settings} />
        </HelpOn>
      </Wrap>,
    );
    const n = Object.values(OPS_SETTINGS).flat().length;
    expect(expectEveryFieldHasHelp(container)).toEqual({ fields: n, covered: n });
    expect(screen.getByTestId('ops-exports_concurrency')).toHaveAccessibleDescription(
      /Default 2, 1–16;/,
    );
  });
});
