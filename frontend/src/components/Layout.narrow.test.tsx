// [1.7.0] A pinned menu docks only from the tablet breakpoint (1024px) on; below it the menu is
// the drawer, and the account's `menu.pinned` stays as it is.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Route, Routes } from 'react-router';
import i18n from '../i18n';
import { ThemeProvider } from '../hooks/theme';
import { adminUser, mockFetch, Wrap, type Call } from '../test/v13';
import { Layout } from './Layout';
import { useShell } from './shell/shellContext';

beforeAll(async () => {
  await i18n.changeLanguage('en');
  // jsdom has no scrollIntoView (the open sheet scrolls its active item into view)
  Element.prototype.scrollIntoView ??= () => {};
});
afterEach(() => vi.unstubAllGlobals());

function viewport(width: number) {
  vi.stubGlobal('matchMedia', (q: string) => {
    const min = /min-width:\s*(\d+)px/.exec(q);
    return {
      matches: min ? width >= Number(min[1]) : false,
      media: q,
      addEventListener: () => {},
      removeEventListener: () => {},
    };
  });
}

function mount(): Call[] {
  const calls = mockFetch((m, u) => {
    if (m === 'GET' && u.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (u.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: { user: { ...adminUser, preferences: { 'menu.pinned': true } } },
      };
    return undefined;
  });
  render(
    <ThemeProvider>
      <Wrap auth>
        <Routes>
          <Route element={<Layout />}>
            <Route path="*" element={<p>page</p>} />
          </Route>
        </Routes>
      </Wrap>
    </ThemeProvider>,
  );
  return calls;
}

describe('[1.7.0] pinned menu and narrow screens', () => {
  it('at 1440 px the pinned menu docks', async () => {
    viewport(1440);
    mount();
    await screen.findByText('page');
    await waitFor(() =>
      expect(document.getElementById('nm-menu')).toHaveAttribute('data-pinned', 'true'),
    );
    expect(screen.getByTestId('menu-pin')).toBeInTheDocument();
  });

  it('at 591 px the same account gets the drawer; the preference is not rewritten', async () => {
    viewport(591);
    const calls = mount();
    await screen.findByText('page');
    const menu = document.getElementById('nm-menu')!;
    expect(menu).not.toHaveAttribute('data-pinned');
    expect(screen.queryByTestId('menu-pin')).toBeNull(); // cannot dock here
    fireEvent.click(screen.getByTestId('menu-button'));
    await waitFor(() => expect(menu).toHaveAttribute('data-open', 'true'));
    await new Promise((r) => setTimeout(r, 400));
    expect(calls.filter((c) => c.method === 'PATCH')).toEqual([]);
  });
});

describe('[prefs] a shortcut that opens the menu at a tab does not save the tab', () => {
  function Shortcut() {
    const shell = useShell();
    return (
      <button type="button" onClick={() => shell.openMenu('inventory')}>
        devices-shortcut
      </button>
    );
  }
  it.each([591, 1440])(
    'home "Devices" shows the inventory tab, the account keeps screens (%i px)',
    async (w) => {
      viewport(w);
      const calls = mockFetch((m, u) => {
        if (m === 'GET' && u.startsWith('/api/setup/status'))
          return { status: 200, body: { setup_required: false } };
        if (u.startsWith('/api/auth/me'))
          return {
            status: 200,
            body: {
              user: { ...adminUser, preferences: { 'menu.tab': 'screens', 'menu.pinned': true } },
            },
          };
        return undefined;
      });
      render(
        <ThemeProvider>
          <Wrap auth>
            <Routes>
              <Route element={<Layout />}>
                <Route path="*" element={<Shortcut />} />
              </Route>
            </Routes>
          </Wrap>
        </ThemeProvider>,
      );
      fireEvent.click(await screen.findByText('devices-shortcut'));
      const menu = document.getElementById('nm-menu')!;
      const tabOf = (name: string) => within(menu).getByRole('tab', { name });
      await waitFor(() => expect(tabOf('Inventory')).toHaveAttribute('aria-selected', 'true'));
      await new Promise((r) => setTimeout(r, 400));
      const patches = () => calls.filter((c) => c.method === 'PATCH');
      expect(patches()).toEqual([]);
      // picking a tab in the menu is the user's choice: saved
      fireEvent.click(tabOf('Screens'));
      fireEvent.click(tabOf('Inventory'));
      await waitFor(() =>
        expect(patches().map((c) => c.body)).toEqual([
          { preferences: { 'menu.tab': 'inventory' } },
        ]),
      );
    },
  );

  it('closing the sheet forgets the shortcut tab: the next opening shows the saved one', async () => {
    viewport(591);
    mockFetch((m, u) => {
      if (m === 'GET' && u.startsWith('/api/setup/status'))
        return { status: 200, body: { setup_required: false } };
      if (u.startsWith('/api/auth/me'))
        return {
          status: 200,
          body: { user: { ...adminUser, preferences: { 'menu.tab': 'screens' } } },
        };
      return undefined;
    });
    render(
      <ThemeProvider>
        <Wrap auth>
          <Routes>
            <Route element={<Layout />}>
              <Route path="*" element={<Shortcut />} />
            </Route>
          </Routes>
        </Wrap>
      </ThemeProvider>,
    );
    fireEvent.click(await screen.findByText('devices-shortcut'));
    const menu = document.getElementById('nm-menu')!;
    await waitFor(() => expect(menu).toHaveAttribute('data-open', 'true'));
    expect(within(menu).getByRole('tab', { name: 'Inventory' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    fireEvent.click(screen.getByTestId('menu-button'));
    await waitFor(() => expect(menu).not.toHaveAttribute('data-open'));
    fireEvent.click(screen.getByTestId('menu-button'));
    await waitFor(() => expect(menu).toHaveAttribute('data-open', 'true'));
    expect(within(menu).getByRole('tab', { name: 'Screens' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
  });
});
