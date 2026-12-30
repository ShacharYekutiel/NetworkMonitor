// ONTAP 9.12.1P5 round, finding 8: an infra sensor's status message in the viewer's language
// from the server's `status_message_l10n`; a stale l10n (a live update changed the message
// first) is ignored; a message without one is shown as it is.
import { afterEach, describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../i18n';
import type { L10n } from '../api/types';
import { useLocalizeMessage, withL10n } from './localize';

const EN =
  'Not present on the target (HTTP 400: a field is not known to this release (The value "ha.takeover_check.takeover_possible" is invalid for field "fields"))';
const L: L10n = {
  en: EN,
  he: 'לא קיים ביעד — ההתקן לא מציע את זה (HTTP 400: a field is not known to this release (The value "ha.takeover_check.takeover_possible" is invalid for field "fields"))',
};

function Msg({ message, l10n }: { message: string; l10n?: L10n | null }) {
  const localize = useLocalizeMessage();
  return <span data-testid="msg">{localize(message, l10n)}</span>;
}

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('finding 8: sensor message l10n', () => {
  it('Hebrew from status_message_l10n; English as stored', async () => {
    const { rerender } = render(<Msg message={EN} l10n={L} />);
    expect(screen.getByTestId('msg')).toHaveTextContent(/^Not present on the target \(HTTP 400/);
    await i18n.changeLanguage('he');
    rerender(<Msg message={EN} l10n={L} />);
    expect(screen.getByTestId('msg')).toHaveTextContent(
      /^לא קיים ביעד — ההתקן לא מציע את זה \(HTTP 400/,
    );
  });

  it('a stale or missing l10n: the message as it is', () => {
    expect(withL10n('Timed out', L, 'he')).toBe('Timed out');
    expect(withL10n('Timed out', null, 'he')).toBe('Timed out');
    expect(withL10n(EN, L, 'en')).toBe(EN);
    expect(withL10n(EN, L, 'he')).toBe(L.he);
  });
});
