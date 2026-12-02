// [dash-D1] Translation of the infra-line strings (`infra.*`, merged from infra.{en,he}.json).
//
// Infra components call `ti('dash.…')` instead of `t('infra.dash.…')`: the network line's
// static-key test (i18n.test.ts) checks every `t('…')` literal against the shared en.json only,
// and our strings live in their own files. infra.test.ts runs the same static check for `ti`.
import { useCallback } from 'react';
import { useTranslation } from 'react-i18next';

export type InfraT = (key: string, opts?: Record<string, unknown>) => string;

export function useInfraT(): InfraT {
  const { t } = useTranslation();
  return useCallback(
    (key: string, opts?: Record<string, unknown>) => t(`infra.${key}`, opts ?? {}),
    [t],
  );
}

/**
 * [infra-F0] IT-X26, api.md "Server-written texts": the server sends a plain (English) field and an
 * additive `<field>_l10n: {en, he} | null`. The viewer's language wins; null, a missing key (older
 * server) or an empty text in that language → the plain field.
 */
export function serverText(
  plain: string | null | undefined,
  localised: { en: string; he: string } | null | undefined,
  lang: string,
): string {
  const key = lang.startsWith('he') ? 'he' : 'en';
  const v = localised?.[key];
  return typeof v === 'string' && v ? v : (plain ?? '');
}
