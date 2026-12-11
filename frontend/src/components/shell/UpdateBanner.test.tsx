// [1.10.0] Owner item 8: the "Version X is available" banner (admins only, dismissed per version).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import type { UpdateCheckStatus } from '../../api/updateCheck';
import { adminUser, authRoutes, mockFetch, Wrap } from '../../test/v13';
import { UpdateBanner, updateBannerShown } from './UpdateBanner';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const NOTES = '## Changes\n- faster polling\n<script>alert(1)</script>';

function status(over: Partial<UpdateCheckStatus> = {}): UpdateCheckStatus {
  return {
    enabled: true,
    interval_h: 24,
    url: 'https://releases.example.net/latest',
    current_version: '1.9.0',
    status: 'ok',
    last_check_at: '2026-12-10T10:00:00+00:00',
    last_success_at: '2026-12-10T10:00:00+00:00',
    next_check_at: '2026-12-11T10:00:00+00:00',
    cause: null,
    http_status: null,
    detail: null,
    latest: {
      version: '1.11.0',
      tag: 'v1.11.0',
      name: 'NetworkMonitor 1.11.0',
      url: 'https://releases.example.net/v1.11.0',
      published_at: '2026-12-01T10:00:00Z',
      notes: NOTES,
      notes_truncated: false,
      security: false,
      prerelease: false,
    },
    update_available: true,
    dismissed_version: null,
    show_banner: true,
    ...over,
  };
}

const adminOn = { ...adminUser, update_check: true };

function mount(s: UpdateCheckStatus, user: Record<string, unknown> = adminOn) {
  const calls = mockFetch((method, url) => {
    if (method === 'GET' && url.startsWith('/api/auth/me')) return { status: 200, body: { user } };
    const a = authRoutes(method, url);
    if (a) return a;
    if (method === 'GET' && url === '/api/update-check') return { status: 200, body: s };
    if (method === 'PATCH' && url === '/api/auth/me/preferences')
      return { status: 200, body: { user } };
    return undefined;
  });
  render(
    <Wrap auth>
      <UpdateBanner />
    </Wrap>,
  );
  return calls;
}

describe('[1.10.0] update banner', () => {
  it('shows for an admin: version, what changed (as text), the release notes link', async () => {
    mount(status());
    const banner = await screen.findByTestId('update-banner');
    expect(banner.textContent).toContain('Version 1.11.0 is available');
    expect(screen.queryByTestId('update-banner-security')).toBeNull();
    const link = screen.getByTestId('update-banner-link');
    expect(link.getAttribute('href')).toBe('https://releases.example.net/v1.11.0');
    expect(link.getAttribute('rel')).toBe('noopener noreferrer');
    fireEvent.click(screen.getByText('What changed'));
    const notes = document.getElementById('update-banner-notes');
    expect(notes?.textContent).toContain('<script>alert(1)</script>');
    expect(notes?.querySelector('script')).toBeNull();
  });

  it('marks a security release', async () => {
    const s = status();
    mount({ ...s, latest: { ...s.latest!, security: true } });
    expect(await screen.findByTestId('update-banner-security')).toBeTruthy();
  });

  it('never asks the server for a viewer', async () => {
    const calls = mount(status(), { ...adminUser, role: 'viewer', update_check: true });
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/auth/me'))).toBe(true));
    await new Promise((r) => setTimeout(r, 20));
    expect(calls.some((c) => c.url === '/api/update-check')).toBe(false);
    expect(screen.queryByTestId('update-banner')).toBeNull();
  });

  it('OFF: an admin shell makes no /api/update-check request at all', async () => {
    // the server's user object carries no `update_check` hint while the check is OFF
    const calls = mount(status({ enabled: false, update_available: false }), adminUser);
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/auth/me'))).toBe(true));
    await new Promise((r) => setTimeout(r, 30));
    expect(calls.filter((c) => c.url.startsWith('/api/update-check'))).toEqual([]);
    expect(screen.queryByTestId('update-banner')).toBeNull();
  });

  it('dismisses this version into the account preferences', async () => {
    const calls = mount(status());
    fireEvent.click(await screen.findByTestId('update-banner-dismiss'));
    await waitFor(() => expect(screen.queryByTestId('update-banner')).toBeNull());
    await waitFor(() =>
      expect(
        calls.find((c) => c.method === 'PATCH' && c.url === '/api/auth/me/preferences')?.body,
      ).toEqual({ preferences: { 'update.dismissed': '1.11.0' } }),
    );
  });

  it('stays hidden for a dismissed version, shows again for a later one', async () => {
    const dismissed = { ...adminOn, preferences: { 'update.dismissed': '1.11.0' } };
    mount(status(), dismissed);
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByTestId('update-banner')).toBeNull();
    const s = status();
    expect(updateBannerShown(s, '1.11.0')).toBe(false);
    expect(updateBannerShown({ ...s, latest: { ...s.latest!, version: '1.12.0' } }, '1.11.0')).toBe(
      true,
    );
  });

  it('shows nothing while OFF, or for the same / an older version', () => {
    expect(updateBannerShown(status({ enabled: false, update_available: false }), '')).toBe(false);
    expect(updateBannerShown(status({ update_available: false }), '')).toBe(false);
    expect(updateBannerShown(undefined, '')).toBe(false);
  });
});
