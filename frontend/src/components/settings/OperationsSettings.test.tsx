// [ops] Settings → Operations and exports: ranges, reasons, save, export disk use.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import type { Settings } from '../../api/types';
import { mockFetch, Wrap } from '../../test/v13';
import { OperationsSettingsTab, OPS_SETTINGS, opsValid } from './OperationsSettings';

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

describe('[ops] operations settings tab', () => {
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
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      operations_retention_days: 60,
      operations_flush_interval_s: 2,
      operations_frame_interval_ms: 500,
      operations_failure_details_max: 1000,
    });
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
});
