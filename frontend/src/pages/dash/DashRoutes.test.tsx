// [dash-D1] D1-F1: the routes are guarded by the `dashboards` toggle; OFF shows nothing new except
// the feature-off page; the menu entry exists only while ON.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../i18n';
import { mockFetch } from '../../test/v13';
import { DashWrap, dashRoutes } from '../../test/dash';
import { DashRoutes } from './DashRoutes';
import { menuSections } from '../../lib/menu';
import { infraFeatureOn } from '../../hooks/infraFeatures';

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const PATHS = [
  '/dashboards',
  '/dashboards/new',
  '/dashboards/import',
  '/dashboards/5',
  '/dashboards/5/edit',
];

describe('[dash-D1] routes behind the feature', () => {
  it.each(PATHS)(
    'OFF: %s shows the feature-off page and calls no dashboard endpoint',
    async (p) => {
      const calls = mockFetch(dashRoutes({ dashboards: false }));
      render(
        <DashWrap path={p} pattern="/dashboards/*">
          <DashRoutes />
        </DashWrap>,
      );
      expect(await screen.findByTestId('dash-feature-off')).toBeInTheDocument();
      expect(screen.getByText('Dashboards are turned off')).toBeInTheDocument();
      expect(calls.some((c) => c.url.startsWith('/api/dashboards'))).toBe(false);
    },
  );

  it('OFF: admins get the link to the features tab, viewers the hint', async () => {
    mockFetch(dashRoutes({ dashboards: false, role: 'admin' }));
    const { unmount } = render(
      <DashWrap path="/dashboards" pattern="/dashboards/*">
        <DashRoutes />
      </DashWrap>,
    );
    const link = await screen.findByRole('link', { name: 'Turn on in Settings → Features' });
    expect(link.getAttribute('href')).toBe('/settings?tab=features#infra-features');
    unmount();
    vi.unstubAllGlobals();
    mockFetch(dashRoutes({ dashboards: false, role: 'viewer' }));
    render(
      <DashWrap path="/dashboards" pattern="/dashboards/*">
        <DashRoutes />
      </DashWrap>,
    );
    expect(await screen.findByText('Ask an administrator to turn it on.')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Settings/ })).toBeNull();
  });

  it('OFF in Hebrew', async () => {
    await i18n.changeLanguage('he');
    mockFetch(dashRoutes({ dashboards: false, lang: 'he' }));
    render(
      <DashWrap path="/dashboards" pattern="/dashboards/*">
        <DashRoutes />
      </DashWrap>,
    );
    expect(await screen.findByText('לוחות המחוונים כבויים')).toBeInTheDocument();
  });

  it('ON: no feature-off page', async () => {
    mockFetch(
      dashRoutes({ dashboards: true }, (m, u) =>
        m === 'GET' && u.startsWith('/api/dashboards')
          ? { status: 200, body: { items: [] } }
          : undefined,
      ),
    );
    render(
      <DashWrap path="/dashboards" pattern="/dashboards/*">
        <DashRoutes />
      </DashWrap>,
    );
    expect(await screen.findByRole('heading', { name: 'Dashboards' })).toBeInTheDocument();
    expect(screen.queryByTestId('dash-feature-off')).toBeNull();
  });
});

describe('[dash-D1] menu entry', () => {
  const keys = (dashboards?: boolean) =>
    menuSections({ isAdmin: false, features: {}, dashboards }).flatMap((s) =>
      s.items.map((i) => i.key),
    );

  it('is listed only while the feature is ON, right after Home', () => {
    expect(keys(undefined)).not.toContain('dashboards');
    expect(keys(false)).not.toContain('dashboards');
    const on = keys(true);
    expect(on.indexOf('dashboards')).toBe(on.indexOf('dashboard') + 1);
    const item = menuSections({ isAdmin: true, features: {}, dashboards: true })
      .flatMap((s) => s.items)
      .find((i) => i.key === 'dashboards');
    expect(item).toMatchObject({ to: '/dashboards', label: 'infra.dash.menu' });
  });

  it('reads the flag from the public settings, strictly', () => {
    expect(infraFeatureOn({ dashboards: true }, 'dashboards')).toBe(true);
    expect(infraFeatureOn({ dashboards: 'true' }, 'dashboards')).toBe(false);
    expect(infraFeatureOn(undefined, 'dashboards')).toBe(false);
    expect(infraFeatureOn({ teams: true }, 'dashboards')).toBe(false);
  });
});
