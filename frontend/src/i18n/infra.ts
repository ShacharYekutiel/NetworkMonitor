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
