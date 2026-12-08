import { useMemo, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import type { L10n } from '../api/types';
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
) => string {
  const { i18n } = useTranslation();
  const lang = i18n.language;
  const version = useSyncExternalStore(
    subscribeNamedValueMaps,
    namedValueMapsVersion,
    namedValueMapsVersion,
  );
  return useMemo(() => {
    void version; // a new function when the maps change
    return (message: string | null | undefined, l10n?: L10n | null) =>
      localizeMessage(withL10n(message, l10n, lang), lang);
  }, [lang, version]);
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
