// [infra-S5] a set whose max follows a setting (0f8db4e): the line names the setting (linked) and
// offers no per-set edit; a set with its own max keeps "Change the list's limit…", and when the server
// answers 422 set_max_follows_setting anyway, the dialog shows its message_l10n with the link.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { SetCap } from '../../../api/infraStorage';
import { adminUser, mockFetch } from '../../../test/v13';
import { DashWrap } from '../../../test/dash';
import { SetCapLine } from './SetCapLine';

const cap = (extra: Partial<SetCap> = {}): SetCap => ({
  set: 'databases',
  set_id: 12,
  limit: 'set_max',
  matching: 900,
  max_instances: 500,
  ceiling: 5000,
  setting: 'infra_set_max_instances',
  ...extra,
});
function setup(lang: 'en' | 'he' = 'en') {
  return mockFetch((m, url) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_applications: true } },
      };
    if (m === 'PATCH' && url === '/api/infra/sets/12')
      return {
        status: 422,
        body: {
          error: {
            code: 'set_max_follows_setting',
            message: 'plain',
            details: [
              {
                loc: ['body', 'max_instances'],
                setting: 'infra_sql_database_sensor_max',
                message_l10n: {
                  en: 'This list follows the setting; change it there.',
                  he: 'הרשימה הזו נקבעת לפי ההגדרה; שנו אותה שם.',
                },
              },
            ],
          },
        },
      };
    return undefined;
  });
}
const show = (c: SetCap) =>
  render(
    <DashWrap>
      <SetCapLine cap={c} admin />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S5] a set max that follows a setting', () => {
  it('read-only: "follows the setting" with a link, no per-set edit', async () => {
    setup();
    show(cap({ setting: 'infra_sql_database_sensor_max' }));
    const f = await screen.findByTestId('sto-cap-follows');
    expect(f).toHaveTextContent(
      'The list’s limit follows the setting Databases with their own sensor',
    );
    expect(within(f).getByRole('link')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_sql_database_sensor_max',
    );
    expect(screen.queryByTestId('sto-cap-edit')).toBeNull();
  });

  it('a 422 set_max_follows_setting anyway: its message_l10n (he / en) with the link', async () => {
    for (const lang of ['en', 'he'] as const) {
      await i18n.changeLanguage(lang);
      setup(lang);
      const v = show(cap());
      fireEvent.click(await screen.findByTestId('sto-cap-edit'));
      fireEvent.change(screen.getByTestId('sto-setmax-input'), { target: { value: '600' } });
      fireEvent.click(screen.getByTestId('sto-setmax-save'));
      const e = await screen.findByTestId('setmax-follows-error');
      await waitFor(() =>
        expect(e).toHaveTextContent(
          lang === 'en'
            ? 'This list follows the setting; change it there.'
            : 'הרשימה הזו נקבעת לפי ההגדרה',
        ),
      );
      expect(within(e).getByRole('link')).toHaveAttribute(
        'href',
        '/settings?tab=features#infra-limit-infra_sql_database_sensor_max',
      );
      expect(e.textContent).not.toContain('plain');
      v.unmount();
      vi.unstubAllGlobals();
    }
  });
});
