// [ops] Export split button: direct below the limit, background always offered, only background
// above the limit (with the reason), the refusal for disk space shown with its numbers.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import { mockFetch, Wrap } from '../../test/v13';
import { directAllowed, ExportButton } from './ExportButton';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const mount = () =>
  render(
    <Wrap>
      <ExportButton
        kind="export.audit_csv"
        params={{ since: '2026-12-01T00:00:00Z' }}
        directHref="/api/audit/export.csv?since=x"
        label="Export CSV"
        testId="x"
      />
    </Wrap>,
  );

describe('[ops] ExportButton', () => {
  it('directAllowed: unknown sizes keep the direct choice', () => {
    expect(directAllowed(undefined)).toBe(true);
    expect(directAllowed({ rows: null, direct_max: 5000, direct: false })).toBe(true);
    expect(directAllowed({ rows: 10, direct_max: 100, direct: true })).toBe(true);
    expect(directAllowed({ rows: 1000, direct_max: 100, direct: false })).toBe(false);
  });

  it('below the limit: the main part is the direct link; the menu offers both', async () => {
    const calls = mockFetch((_m, url) =>
      url === '/api/operations/estimate'
        ? { status: 200, body: { rows: 50, direct_max: 100000, direct: true } }
        : undefined,
    );
    mount();
    await waitFor(() => expect(calls.some((c) => c.url === '/api/operations/estimate')).toBe(true));
    expect(calls[0].body).toEqual({
      kind: 'export.audit_csv',
      params: { since: '2026-12-01T00:00:00Z' },
    });
    const main = screen.getByTestId('x-main');
    expect(main.tagName).toBe('A');
    expect(main.getAttribute('href')).toBe('/api/audit/export.csv?since=x');
    expect(main.hasAttribute('download')).toBe(true);
    const caret = screen.getByRole('button', { name: 'Download options' });
    expect(caret.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(caret);
    expect(caret.getAttribute('aria-expanded')).toBe('true');
    const direct = screen.getByRole('menuitemradio', { name: /Download now/ });
    expect((direct as HTMLButtonElement).disabled).toBe(false);
    expect(direct.getAttribute('aria-checked')).toBe('true');
    expect(screen.getByRole('menuitemradio', { name: /Prepare in the background/ })).toBeTruthy();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('above the limit: direct disabled with the reason, main prepares in the background', async () => {
    const calls = mockFetch((m, url) => {
      if (url === '/api/operations/estimate')
        return { status: 200, body: { rows: 12400000, direct_max: 100000, direct: false } };
      if (m === 'POST' && url === '/api/operations')
        return {
          status: 202,
          body: {
            operation: { id: 9, file: { name: 'netmon-audit.csv' }, target: null },
            replayed: false,
          },
        };
      return undefined;
    });
    mount();
    await waitFor(() =>
      expect(screen.getByTestId('x').getAttribute('data-mode')).toBe('background'),
    );
    fireEvent.click(screen.getByTestId('x-menu'));
    const direct = screen.getByRole('menuitemradio', { name: /Download now/ }) as HTMLButtonElement;
    expect(direct.disabled).toBe(true);
    expect(direct.textContent).toContain(
      '12,400,000 rows — more than the direct download limit (100,000). Prepare it in the background.',
    );
    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.click(screen.getByTestId('x-main'));
    await waitFor(() => expect(calls.some((c) => c.url === '/api/operations')).toBe(true));
    const start = calls.find((c) => c.url === '/api/operations')!;
    expect(start.body).toMatchObject({
      kind: 'export.audit_csv',
      params: { since: '2026-12-01T00:00:00Z' },
    });
    expect(await screen.findByText(/Preparing netmon-audit.csv/)).toBeTruthy();
  });

  it('a refusal for disk space says which limit, with the numbers', async () => {
    mockFetch((m, url) => {
      if (url === '/api/operations/estimate')
        return { status: 200, body: { rows: 5, direct_max: 100000, direct: true } };
      if (m === 'POST' && url === '/api/operations')
        return {
          status: 409,
          body: {
            error: {
              code: 'export_space',
              message: 'no space',
              details: [{ limit: 'max_total_mb', used_mb: 5120, free_mb: 900, limit_mb: 5120 }],
            },
          },
        };
      return undefined;
    });
    mount();
    fireEvent.click(screen.getByTestId('x-menu'));
    fireEvent.click(screen.getByRole('menuitemradio', { name: /Prepare in the background/ }));
    expect(
      await screen.findByText(/export files already use 5,120 MB of the 5,120 MB allowed/),
    ).toBeTruthy();
  });
});
