// owner BLOCKER follow-up (Server 2025): `502 winrm_error` "Privilege check failed at connect" is
// shown with its `message_l10n` in the viewer's language (the step and the cause in words).
import { afterEach, describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../i18n';
import { ApiError } from '../api/client';
import { ErrorBox } from '../components/ui';
import { remoteErrorL10n } from './errors';

const L10N = {
  en: 'The privilege check failed at the step “connection”: WinRM over HTTP is turned off',
  he: 'בדיקת ההרשאות נכשלה בשלב „חיבור”: WinRM על גבי HTTP כבוי',
};
const err = (status = 502, code = 'winrm_error', l10n: unknown = L10N) =>
  new ApiError(status, code, 'Privilege check failed at connect', [
    { step: 'connect', reason: 'protocol', message_l10n: l10n } as never,
  ]);

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('remote error message_l10n', () => {
  it('en / he text of a 502 *_error', async () => {
    expect(remoteErrorL10n(err(), 'en')).toBe(L10N.en);
    expect(remoteErrorL10n(err(), 'he')).toBe(L10N.he);
    render(<ErrorBox error={err()} />);
    expect(screen.getByRole('alert').textContent).toBe(L10N.en);
  });

  it('he in the box', async () => {
    await i18n.changeLanguage('he');
    render(<ErrorBox error={err()} />);
    expect(screen.getByRole('alert').textContent).toBe(L10N.he);
  });

  it('not a 502 *_error, or no / bad message_l10n: the usual text', () => {
    expect(remoteErrorL10n(err(422, 'validation_error'), 'en')).toBe('');
    expect(remoteErrorL10n(err(502, 'winrm_error', null), 'en')).toBe('');
    expect(remoteErrorL10n(err(502, 'winrm_error', { en: 3 }), 'en')).toBe('');
    expect(remoteErrorL10n(new Error('x'), 'en')).toBe('');
    render(<ErrorBox error={err(502, 'winrm_error', null)} />);
    expect(screen.getByRole('alert').textContent).not.toContain('message_l10n');
    expect(screen.getByRole('alert').textContent).toBeTruthy();
  });
});
