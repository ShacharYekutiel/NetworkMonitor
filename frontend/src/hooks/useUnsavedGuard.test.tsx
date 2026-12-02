// [dash-D1] D1-F9: the unsaved-changes guard without useBlocker (architecture § IT.2.3).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../i18n';
import { mockFetch } from '../test/v13';
import { DashWrap, dashRoutes } from '../test/dash';
import { isGuardedClick, useUnsavedGuard } from './useUnsavedGuard';

function Page() {
  const [dirty, setDirty] = useState(false);
  const g = useUnsavedGuard(dirty);
  return (
    <div>
      <button onClick={() => setDirty(true)}>change</button>
      <button onClick={() => setDirty(false)}>save</button>
      <button onClick={() => g.leave('/away')}>done</button>
      {g.dialog}
    </div>
  );
}

const anchor = (href: string, attrs: Record<string, string> = {}) => {
  const a = document.createElement('a');
  a.setAttribute('href', href);
  for (const [k, v] of Object.entries(attrs)) a.setAttribute(k, v);
  return a;
};
const click = (o: MouseEventInit = {}) =>
  new MouseEvent('click', { button: 0, cancelable: true, ...o });

beforeEach(async () => {
  await i18n.changeLanguage('en');
  mockFetch(dashRoutes({}));
});
afterEach(() => vi.unstubAllGlobals());

describe('[dash-D1] unsaved guard: which clicks', () => {
  it('stops plain same-origin links only', () => {
    expect(isGuardedClick(click(), anchor('/x'))).toBe(true);
    expect(isGuardedClick(click(), anchor('?a=1'))).toBe(true);
    expect(isGuardedClick(click({ ctrlKey: true }), anchor('/x'))).toBe(false);
    expect(isGuardedClick(click({ metaKey: true }), anchor('/x'))).toBe(false);
    expect(isGuardedClick(click({ shiftKey: true }), anchor('/x'))).toBe(false);
    expect(isGuardedClick(click({ button: 1 }), anchor('/x'))).toBe(false);
    expect(isGuardedClick(click(), anchor('/x', { target: '_blank' }))).toBe(false);
    expect(isGuardedClick(click(), anchor('/x', { download: '' }))).toBe(false);
    expect(isGuardedClick(click(), anchor('https://example.com/x'))).toBe(false);
    expect(isGuardedClick(click(), anchor(`${window.location.pathname}#part`))).toBe(false);
    const prevented = click();
    prevented.preventDefault();
    expect(isGuardedClick(prevented, anchor('/x'))).toBe(false);
    expect(isGuardedClick(click(), document.createElement('a'))).toBe(false);
  });
});

describe('[dash-D1] unsaved guard: page', () => {
  it('beforeunload is asked only while dirty', () => {
    render(
      <DashWrap>
        <Page />
      </DashWrap>,
    );
    const ev = () => {
      const e = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(e);
      return e.defaultPrevented;
    };
    expect(ev()).toBe(false);
    fireEvent.click(screen.getByText('change'));
    expect(ev()).toBe(true);
    fireEvent.click(screen.getByText('save'));
    expect(ev()).toBe(false);
  });

  it('Back while dirty: the sentinel is put back and the user is asked', async () => {
    const start = window.history.length;
    render(
      <DashWrap>
        <Page />
      </DashWrap>,
    );
    fireEvent.click(screen.getByText('change'));
    expect(window.history.length).toBe(start + 1); // the sentinel
    await act(async () => {
      window.history.back();
      await new Promise((r) => setTimeout(r, 30));
    });
    const dlg = await screen.findByRole('dialog', { name: 'Leave without saving?' });
    expect((window.history.state as Record<string, unknown>).__nmUnsaved).toBeTruthy();
    fireEvent.click(within(dlg).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('saving drops the sentinel (history.back only while it is the current entry)', async () => {
    render(
      <DashWrap>
        <Page />
      </DashWrap>,
    );
    fireEvent.click(screen.getByText('change'));
    const mine = (window.history.state as Record<string, unknown>).__nmUnsaved;
    expect(mine).toBeTruthy();
    const back = vi.spyOn(window.history, 'back');
    fireEvent.click(screen.getByText('save'));
    expect(back).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect((window.history.state as Record<string, unknown> | null)?.__nmUnsaved).not.toBe(mine),
    );
    back.mockRestore();
    // no dialog appeared for our own back()
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
