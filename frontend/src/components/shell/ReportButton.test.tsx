// [1.8.1] The floating report button: shown by default for every role, its menu, the account
// preference that hides it (and the account switch that brings it back), where it is offered,
// and its logical (RTL-mirroring) placement.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router';
import i18n from '../../i18n';
import { AuthProvider } from '../../hooks/auth';
import { ThemeProvider } from '../../hooks/theme';
import { adminUser, mockFetch, type Call } from '../../test/v13';
import { ToastProvider } from '../toast';
import { Layout } from '../Layout';
import { AccountPage } from '../../pages/AccountPage';
import { FAB_PLACE, ReportButton } from './ReportButton';

beforeAll(async () => {
  await i18n.changeLanguage('en');
  Element.prototype.scrollIntoView ??= () => {};
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

type Opts = {
  prefs?: Record<string, unknown>;
  role?: 'admin' | 'viewer';
  path?: string;
  language?: 'he' | 'en';
};

function mount({
  prefs = {},
  role = 'admin',
  path = '/devices/42',
  language = 'en',
}: Opts = {}): Call[] {
  let preferences = { ...prefs };
  const calls = mockFetch((m, u, body) => {
    if (m === 'GET' && u.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (u.startsWith('/api/auth/me')) {
      if (m === 'PATCH') {
        const p = (body as { preferences?: Record<string, unknown> }).preferences ?? {};
        preferences = { ...preferences, ...p };
        for (const [k, v] of Object.entries(p)) if (v === null) delete preferences[k];
      }
      return { status: 200, body: { user: { ...adminUser, role, language, preferences } } };
    }
    if (m === 'GET' && u.startsWith('/api/health/details'))
      return { status: 200, body: { status: 'ok', version: '1.8.1' } };
    if (m === 'GET' && u.startsWith('/api/auth/sessions'))
      return { status: 200, body: { items: [] } };
    if (m === 'GET' && u.startsWith('/api/tokens')) return { status: 200, body: { items: [] } };
    return undefined;
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <ToastProvider>
          <MemoryRouter initialEntries={[path]}>
            <AuthProvider>
              <Routes>
                <Route path="/login" element={<ReportButton />} />
                <Route path="/ack" element={<ReportButton />} />
                <Route path="/noc" element={<ReportButton />} />
                <Route element={<Layout />}>
                  <Route path="account" element={<AccountPage />} />
                  <Route path="*" element={<p>page</p>} />
                </Route>
              </Routes>
            </AuthProvider>
          </MemoryRouter>
        </ToastProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
  return calls;
}

const patches = (calls: Call[]) =>
  calls.filter((c) => c.method === 'PATCH').map((c) => c.body as Record<string, unknown>);

describe('[1.8.1] report button', () => {
  it('is shown by default, for a viewer too, and opens the bug / feature menu', async () => {
    mount({ role: 'viewer' });
    const btn = await screen.findByTestId('report-button');
    expect(btn).toHaveAttribute('aria-label', 'Report a bug or request a feature');
    expect(btn).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(btn);
    expect(btn).toHaveAttribute('aria-expanded', 'true');
    const menu = screen.getByRole('menu');
    expect(screen.getAllByRole('menuitem').map((x) => x.textContent)).toEqual([
      expect.stringContaining('Report a bug'),
      expect.stringContaining('Request a feature'),
      expect.stringContaining('Hide this button'),
    ]);
    expect(menu).toHaveTextContent("Don't paste passwords");
    const bug = screen.getByTestId('report-bug');
    expect(bug).toHaveAttribute('target', '_blank');
    expect(bug).toHaveAttribute('rel', 'noopener noreferrer');
    await waitFor(() => expect(bug.getAttribute('href')).toContain('version=1.8.1'));
    const href = new URL(bug.getAttribute('href')!);
    expect(href.searchParams.get('template')).toBe('bug_report.yml');
    expect(href.searchParams.get('screen')).toBe('/devices/:id');
    expect(bug.getAttribute('href')).not.toContain('42');
    expect(bug.getAttribute('href')).not.toContain('admin');
    expect(
      new URL(screen.getByTestId('report-feature').getAttribute('href')!).searchParams.get(
        'template',
      ),
    ).toBe('feature_request.yml');
    // Escape closes it and gives the focus back to the button
    fireEvent.keyDown(menu, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(btn).toHaveFocus();
  });

  it('the keyboard opens it on the first entry; arrows move between the entries', async () => {
    mount();
    const btn = await screen.findByTestId('report-button');
    fireEvent.keyDown(btn, { key: 'ArrowUp' });
    await waitFor(() => expect(screen.getByTestId('report-bug')).toHaveFocus());
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'ArrowDown' });
    expect(screen.getByTestId('report-feature')).toHaveFocus();
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'End' });
    expect(screen.getByTestId('report-hide')).toHaveFocus();
  });

  it('"Hide this button" hides it and saves report.button=false in the account', async () => {
    const calls = mount();
    fireEvent.click(await screen.findByTestId('report-button'));
    fireEvent.click(screen.getByTestId('report-hide'));
    expect(screen.queryByTestId('report-button')).toBeNull();
    await waitFor(() =>
      expect(patches(calls)).toEqual([{ preferences: { 'report.button': false } }]),
    );
    expect(await screen.findByText(/report button is hidden/)).toBeInTheDocument();
  });

  it('an account with report.button=false has no button; the account switch brings it back', async () => {
    const calls = mount({ prefs: { 'report.button': false }, path: '/account' });
    const sw = await screen.findByRole('switch', { name: 'Show the report button' });
    expect(sw).toHaveAttribute('aria-checked', 'false');
    expect(screen.queryByTestId('report-button')).toBeNull();
    fireEvent.click(sw);
    expect(await screen.findByTestId('report-button')).toBeInTheDocument();
    expect(sw).toHaveAttribute('aria-checked', 'true');
    await waitFor(() =>
      expect(patches(calls)).toEqual([{ preferences: { 'report.button': true } }]),
    );
  });

  it.each(['/login', '/ack', '/noc'])('is not offered on %s', async (path) => {
    mount({ path });
    // the signed-in boot has finished (a route element is on screen or nothing is)
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });
    expect(screen.queryByTestId('report-button')).toBeNull();
  });

  it('sits at the inline end with logical classes (mirrors in RTL), never printed', async () => {
    mount({ language: 'he' });
    const fab = await screen.findByTestId('report-fab');
    expect(FAB_PLACE).toMatch(/\bend-4\b/);
    expect(FAB_PLACE).not.toMatch(/\b(left|right)-/);
    for (const c of FAB_PLACE.split(' ')) expect(fab).toHaveClass(c);
    expect(fab).toHaveClass('print:hidden');
    await waitFor(() => expect(document.documentElement.dir).toBe('rtl'));
    expect(screen.getByTestId('report-button')).toHaveAttribute(
      'aria-label',
      'דיווח על תקלה או בקשה לתכונה',
    );
  });
});
