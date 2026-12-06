// [1.8.1] The floating "report" button: a pre-filled GitHub issue form, opened in a new tab.
//
// The issue is PUBLIC. Only non-identifying facts are pre-filled: the app version, the route
// PATTERN of the current screen (never the concrete path, ids or query string), browser + OS,
// UI language and theme. Never device names, addresses, hostnames, the server URL, the user name,
// tokens or text from the page. The app sends nothing itself: the user reviews and submits.
//
// The query keys are the `id`s of the fields in .github/ISSUE_TEMPLATE/*.yml (GitHub pre-fills
// an issue form's input / textarea fields from `?template=<file>&<field id>=<text>`).
import { matchPath } from 'react-router';
import { parseUserAgent } from './userAgent';

/** The repository issues are filed in (a fork changes this one constant). */
export const REPO_URL = 'https://github.com/ShacharYekutiel/NetworkMonitor';

export type ReportKind = 'bug' | 'feature';

export const ISSUE_TEMPLATES: Record<ReportKind, string> = {
  bug: 'bug_report.yml',
  feature: 'feature_request.yml',
};

/**
 * Route patterns of the signed-in app (router.tsx), most specific first. A path that matches none
 * is reported as `/*` (an unknown path may hold anything, it is never copied).
 */
export const ROUTE_PATTERNS = [
  '/',
  '/groups/:id',
  '/devices/:id',
  '/sensors/:id',
  '/events',
  '/device-incidents',
  '/device-incidents/:id',
  '/account',
  '/templates',
  '/maintenance',
  '/topology',
  '/find',
  '/logs',
  '/tokens',
  '/config-backups',
  '/flows',
  '/new-devices',
  '/reports',
  '/reports/runs/:id',
  '/assistant',
  '/assistant/c/:id',
  '/assistant/usage',
  '/assistant/digests',
  '/assistant/digests/:day',
  '/incidents/:id',
  '/audit',
  '/discovery',
  '/discovery/scans/:id',
  '/notifications',
  '/settings',
  '/users',
] as const;

/** The route pattern of `pathname` (e.g. `/devices/42` → `/devices/:id`); `/*` when unknown. */
export function routePattern(pathname: string): string {
  return ROUTE_PATTERNS.find((p) => matchPath({ path: p, end: true }, pathname)) ?? '/*';
}

/**
 * Screens without the button: the NOC kiosk, sign-in / first-run setup, the public acknowledge
 * page. (The button lives in the app shell, which these pages do not use; this is the same rule
 * written down, so a later move of the button cannot put it there.)
 */
export function reportButtonAllowed(pathname: string): boolean {
  return !/^\/(noc|login|setup|ack|auth)(\/|$)/.test(pathname);
}

/** "Chrome 131 · Windows" from a User-Agent (browser, major version, OS); "unknown" otherwise. */
export function browserLabel(ua: string | null | undefined): string {
  const p = parseUserAgent(ua);
  if (!p) return 'unknown';
  let browser = p.browser;
  if (browser && ua) {
    const key: Record<string, RegExp> = {
      Edge: /\bEdg(?:e|A|iOS)?\/(\d+)/,
      Opera: /\b(?:OPR|Opera)\/(\d+)/,
      'Samsung Internet': /\bSamsungBrowser\/(\d+)/,
      Firefox: /\b(?:Firefox|FxiOS)\/(\d+)/,
      Chrome: /\b(?:HeadlessChrome|Chrome|CriOS|Chromium)\/(\d+)/,
      Safari: /\bVersion\/(\d+)/,
    };
    const m = key[browser]?.exec(ua);
    if (m) browser = `${browser} ${m[1]}`;
  }
  return [browser, p.os].filter(Boolean).join(' · ') || 'unknown';
}

export type ReportContext = {
  /** the server's version (GET /api/health/details); null while unknown */
  version: string | null;
  /** location.pathname: only its route pattern is used */
  pathname: string;
  userAgent: string;
  language: string;
  theme: 'light' | 'dark';
};

/** Keeps a pre-filled value to a short, plain token (no newlines, bounded). */
function plain(v: string, max = 80): string {
  return v.replace(/[\r\n\t]+/g, ' ').slice(0, max);
}

/** The "new issue" URL of `kind` with the form fields pre-filled (see the file comment). */
export function buildIssueUrl(kind: ReportKind, ctx: ReportContext, repo = REPO_URL): string {
  const q = new URLSearchParams({
    template: ISSUE_TEMPLATES[kind],
    version: plain(ctx.version ?? 'unknown', 40),
    screen: routePattern(ctx.pathname),
    browser: plain(browserLabel(ctx.userAgent)),
    language: ctx.language === 'he' ? 'he' : 'en',
    theme: ctx.theme,
  });
  return `${repo}/issues/new?${q.toString()}`;
}
