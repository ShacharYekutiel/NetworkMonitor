// A render error anywhere shows a readable panel (en / he, the error message, reload), never a blank
// page; inside the shell the menu stays and navigating away clears it.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { Link, MemoryRouter, Route, Routes } from 'react-router';
import i18n from '../i18n';
import { AppErrorBoundary, RouteErrorBoundary } from './AppErrorBoundary';

function Thrower(): never {
  throw new TypeError("Cannot read properties of undefined (reading 'trim')");
}

beforeEach(() => {
  vi.spyOn(console, 'error').mockImplementation(() => {});
});
afterEach(async () => {
  vi.restoreAllMocks();
  await i18n.changeLanguage('en');
});

describe('AppErrorBoundary', () => {
  it('a throwing route renders the panel with the message and a reload button, not a blank page', () => {
    const { container } = render(
      <AppErrorBoundary name="app">
        <MemoryRouter initialEntries={['/boom']}>
          <Routes>
            <Route path="/boom" element={<Thrower />} />
          </Routes>
        </MemoryRouter>
      </AppErrorBoundary>,
    );
    expect(container.textContent).not.toBe('');
    const panel = screen.getByTestId('app-error');
    expect(panel.textContent).toContain('Something went wrong on this page');
    expect(screen.getByTestId('app-error-message').textContent).toBe(
      "TypeError: Cannot read properties of undefined (reading 'trim')",
    );
    // no stack or component stack in the page
    expect(panel.textContent).not.toMatch(/\bat \w|Thrower/);
    const reload = vi.fn();
    vi.stubGlobal('location', { ...window.location, reload });
    fireEvent.click(screen.getByTestId('app-error-reload'));
    expect(reload).toHaveBeenCalled();
    vi.unstubAllGlobals();
    // the error is logged for the console, with its name
    expect(
      (console.error as unknown as { mock: { calls: unknown[][] } }).mock.calls.some((c) =>
        String(c[0]).includes('[AppErrorBoundary] app'),
      ),
    ).toBe(true);
  });

  it('Hebrew, right to left', async () => {
    await i18n.changeLanguage('he');
    render(
      <AppErrorBoundary name="app">
        <Thrower />
      </AppErrorBoundary>,
    );
    const panel = screen.getByTestId('app-error');
    expect(panel.getAttribute('dir')).toBe('rtl');
    expect(panel.textContent).toContain('משהו השתבש בדף הזה');
    expect(screen.getByTestId('app-error-reload').textContent).toBe('טעינת הדף מחדש');
  });

  it('inside the shell: the menu stays usable and another page clears the error', () => {
    render(
      <MemoryRouter initialEntries={['/boom']}>
        <nav>
          <Link to="/ok">other page</Link>
        </nav>
        <RouteErrorBoundary>
          <Routes>
            <Route path="/boom" element={<Thrower />} />
            <Route path="/ok" element={<p data-testid="ok-page">fine</p>} />
          </Routes>
        </RouteErrorBoundary>
      </MemoryRouter>,
    );
    expect(screen.getByTestId('app-error')).toBeTruthy();
    fireEvent.click(screen.getByText('other page'));
    expect(screen.queryByTestId('app-error')).toBeNull();
    expect(screen.getByTestId('ok-page')).toBeTruthy();
  });
});
