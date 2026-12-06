// [1.8.1] The pre-filled GitHub issue URL: the right form, and nothing private in it.
import { describe, expect, it } from 'vitest';
import {
  browserLabel,
  buildIssueUrl,
  REPO_URL,
  reportButtonAllowed,
  routePattern,
  type ReportContext,
} from './reportIssue';

const CHROME_WIN =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';

const ctx = (extra: Partial<ReportContext> = {}): ReportContext => ({
  version: '1.8.1',
  pathname: '/devices/4711',
  userAgent: CHROME_WIN,
  language: 'he',
  theme: 'dark',
  ...extra,
});

describe('[1.8.1] report issue URL', () => {
  it('opens the bug / feature form of the repository with the pre-filled fields', () => {
    const bug = new URL(buildIssueUrl('bug', ctx()));
    expect(`${bug.origin}${bug.pathname}`).toBe(`${REPO_URL}/issues/new`);
    expect(Object.fromEntries(bug.searchParams)).toEqual({
      template: 'bug_report.yml',
      version: '1.8.1',
      screen: '/devices/:id',
      browser: 'Chrome 131 · Windows',
      language: 'he',
      theme: 'dark',
    });
    const feature = new URL(buildIssueUrl('feature', ctx({ language: 'en', theme: 'light' })));
    expect(feature.searchParams.get('template')).toBe('feature_request.yml');
    expect(feature.searchParams.get('language')).toBe('en');
    expect(feature.searchParams.get('theme')).toBe('light');
  });

  it('never carries the hostname, the user name, an id from the path or the query string', () => {
    const host = 'netmon-hq.corp.example';
    const user = 'shachar.admin';
    const url = buildIssueUrl(
      'bug',
      ctx({
        pathname: '/sensors/98765',
        // a hostile / unusual UA must not smuggle anything either
        userAgent: `${CHROME_WIN} ${host} ${user}`,
      }),
    );
    const decoded = decodeURIComponent(url);
    expect(decoded).not.toContain(host);
    expect(decoded).not.toContain(user);
    expect(decoded).not.toContain('98765');
    expect(decoded).not.toContain(window.location.host || 'localhost:3000');
    // only the route pattern of a path, never the concrete one
    expect(new URL(url).searchParams.get('screen')).toBe('/sensors/:id');
  });

  it('reports unknown paths as /* and drops ids of every routed screen', () => {
    expect(routePattern('/')).toBe('/');
    expect(routePattern('/groups/12')).toBe('/groups/:id');
    expect(routePattern('/reports/runs/5')).toBe('/reports/runs/:id');
    expect(routePattern('/assistant/digests/2026-12-01')).toBe('/assistant/digests/:day');
    expect(routePattern('/assistant/usage')).toBe('/assistant/usage');
    expect(routePattern('/settings')).toBe('/settings');
    expect(routePattern('/some/where/10.0.0.1')).toBe('/*');
  });

  it('an unknown version and an unknown browser are said as such', () => {
    const u = new URL(buildIssueUrl('bug', ctx({ version: null, userAgent: 'x' })));
    expect(u.searchParams.get('version')).toBe('unknown');
    expect(u.searchParams.get('browser')).toBe('unknown');
    expect(browserLabel('')).toBe('unknown');
  });

  it('is not offered on the kiosk, sign-in, setup, auth and acknowledge pages', () => {
    for (const p of ['/noc', '/login', '/setup', '/ack', '/auth/callback'])
      expect(reportButtonAllowed(p)).toBe(false);
    for (const p of ['/', '/devices/3', '/account', '/settings', '/notifications'])
      expect(reportButtonAllowed(p)).toBe(true);
  });
});
