import { useMemo, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import type { L10n } from '../api/types';
import { codeText, type MessageCode } from '../lib/statusMessages';
import {
  localizeMessage,
  namedValueMapsVersion,
  pickLang,
  subscribeNamedValueMaps,
} from '../lib/valueMaps';

/**
 * [1.3.2] Returns a function that shows a server-language status / event message in the
 * viewer's language where it came from a named value map (lib/valueMaps `localizeMessage`).
 * Its identity changes with the UI language and when the maps (loaded once in Layout) arrive,
 * so every user re-renders then.
 */
export function useLocalizeMessage(): (
  message: string | null | undefined,
  l10n?: L10n | null,
  code?: MessageCode | null,
) => string {
  const { i18n, t } = useTranslation();
  const lang = i18n.language;
  const version = useSyncExternalStore(
    subscribeNamedValueMaps,
    namedValueMapsVersion,
    namedValueMapsVersion,
  );
  return useMemo(() => {
    void version; // a new function when the maps change
    const en = i18n.getFixedT('en');
    // [1.11 F] a system text by its stable code first (lib/statusMessages), else as before
    return (message: string | null | undefined, l10n?: L10n | null, code?: MessageCode | null) =>
      codeText(t, en, message, code, i18n.dir(lang) === 'rtl') ??
      localizeMessage(withL10n(message, l10n, lang), lang);
  }, [lang, version, t, i18n]);
}

/**
 * ONTAP 9.12.1P5 round, finding 8: an infra sensor's message in the viewer's language from the
 * server's `status_message_l10n` (api.md `Sensor`). Used only while it belongs to the message
 * shown (`en` equals it): a live update can change the message before the l10n follows.
 */
export function withL10n(
  message: string | null | undefined,
  l10n: L10n | null | undefined,
  lang: string,
): string | null | undefined {
  if (!l10n || typeof message !== 'string' || l10n.en !== message) return message;
  return pickLang(l10n, lang) || message;
}
