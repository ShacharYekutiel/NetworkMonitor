// [1.10.0] Owner item 8: "a new version is available" (api.md § [update-check]). Admin only; the
// server reads only what it stored: this call never makes the server reach out.
import { api } from './client';

/** Why the last check failed (plain-language texts: settings.updateCheck.cause.*). */
export type UpdateCheckCause =
  | 'blocked'
  | 'dns'
  | 'tls_untrusted'
  | 'tls'
  | 'proxy'
  | 'refused'
  | 'timeout'
  | 'connect'
  | 'http'
  | 'invalid_response'
  | 'interrupted';

export const UPDATE_CHECK_CAUSES: UpdateCheckCause[] = [
  'blocked',
  'dns',
  'tls_untrusted',
  'tls',
  'proxy',
  'refused',
  'timeout',
  'connect',
  'http',
  'invalid_response',
  'interrupted',
];

export type LatestRelease = {
  version: string | null;
  tag: string;
  name: string;
  /** the release notes page (https only), null when the answer named none */
  url: string | null;
  published_at: string | null;
  /** plain text (shown as text, never as HTML) */
  notes: string;
  notes_truncated: boolean;
  /** the release metadata says it includes a security fix */
  security: boolean;
  prerelease: boolean;
};

export type UpdateCheckStatus = {
  enabled: boolean;
  interval_h: number;
  url: string;
  current_version: string;
  status: 'off' | 'never' | 'checking' | 'ok' | 'failed';
  last_check_at: string | null;
  last_success_at: string | null;
  next_check_at: string | null;
  cause: UpdateCheckCause | null;
  http_status: number | null;
  detail: string | null;
  latest: LatestRelease | null;
  update_available: boolean;
  dismissed_version: string | null;
  show_banner: boolean;
};

export const qkUpdateCheck = ['update-check'] as const;

export const updateCheckApi = {
  get: () => api.get<UpdateCheckStatus>('/api/update-check'),
};
