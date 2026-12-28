// [1.10.0] Owner item 8: Settings → General → New versions (help on every control, quiet status line).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../../i18n';
import type { Settings } from '../../api/types';
import { qkUpdateCheck, UPDATE_CHECK_CAUSES, type UpdateCheckStatus } from '../../api/updateCheck';
import { expectEveryFieldHasHelp } from '../../test/help';
import { mountWithHelp } from '../../test/helpMount';
import {
  UPDATE_CHECK_DEFAULT_URL,
  UpdateCheckCard,
  UpdateCheckStatusLine,
  updateUrlError,
} from './UpdateCheckSettings';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const STORED = {
  update_check_enabled: false,
  update_check_interval_h: 24,
  update_check_url: UPDATE_CHECK_DEFAULT_URL,
} as unknown as Settings;

function st(over: Partial<UpdateCheckStatus>): UpdateCheckStatus {
  return {
    enabled: true,
    interval_h: 24,
    url: UPDATE_CHECK_DEFAULT_URL,
    current_version: '1.9.0',
    status: 'ok',
    last_check_at: '2026-12-10T10:00:00+00:00',
    last_success_at: null,
    next_check_at: '2026-12-11T10:00:00+00:00',
    cause: null,
    http_status: null,
    detail: null,
    latest: null,
    update_available: false,
    dismissed_version: null,
    show_banner: false,
    ...over,
  };
}

function line(s: UpdateCheckStatus) {
  const qc = new QueryClient();
  render(
    <QueryClientProvider client={qc}>
      <UpdateCheckStatusLine s={s} />
    </QueryClientProvider>,
  );
  return screen.getByTestId('update-check-status');
}

describe('[1.10.0] update check settings card', () => {
  for (const lang of ['en', 'he'] as const) {
    it(`every control has its (i) help (${lang})`, async () => {
      await i18n.changeLanguage(lang);
      const { container } = mountWithHelp(<UpdateCheckCard settings={STORED} />, {
        settings: STORED,
        data: [[[...qkUpdateCheck, false], st({ enabled: false, status: 'off' })]],
      });
      expect(expectEveryFieldHasHelp(container)).toEqual({ fields: 3, covered: 3 });
      await i18n.changeLanguage('en');
    });
  }

  it('OFF by default: the switch is off and the status says nothing is checked', () => {
    const { container } = mountWithHelp(<UpdateCheckCard settings={STORED} />, {
      settings: STORED,
      data: [
        [[...qkUpdateCheck, false], st({ enabled: false, status: 'off', next_check_at: null })],
      ],
    });
    expect(container.querySelector('[role="switch"]')?.getAttribute('aria-checked')).toBe('false');
    expect(screen.getByTestId('update-check-status').textContent).toBe('Off: no check is made.');
  });

  it('a failed check shows its plain-language cause', () => {
    for (const cause of UPDATE_CHECK_CAUSES) {
      const el = line(st({ status: 'failed', cause, http_status: cause === 'http' ? 404 : null }));
      expect(el.textContent).toContain('did not succeed: ');
      expect(el.textContent).not.toContain(`settings.updateCheck`);
      el.parentElement?.remove();
    }
    expect(line(st({ status: 'failed', cause: 'http', http_status: 500 })).textContent).toContain(
      'HTTP 500',
    );
  });

  it('a newer release, or the latest already installed', () => {
    const latest = {
      version: '1.11.0',
      tag: 'v1.11.0',
      name: '1.11.0',
      url: null,
      published_at: null,
      notes: '',
      notes_truncated: false,
      security: false,
      prerelease: false,
    };
    expect(line(st({ latest, update_available: true })).textContent).toContain(
      'version 1.11.0 is available',
    );
  });

  it('accepts only https addresses without credentials or a fragment', () => {
    expect(updateUrlError(UPDATE_CHECK_DEFAULT_URL)).toBe(false);
    expect(updateUrlError('https://mirror.example.net:8443/netmon/latest')).toBe(false);
    for (const bad of [
      '',
      'http://mirror.example.net/latest',
      'https://u:p@mirror.example.net/latest',
      'https://mirror.example.net/latest#x',
      'javascript:alert(1)',
      'https://mirror.example.net/a b',
    ])
      expect(updateUrlError(bad), bad).toBe(true);
  });
});
