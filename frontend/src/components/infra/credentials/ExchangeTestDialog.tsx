// [infra-S6] S6-F1: the `ldap` and `psrp` connection tests (api.md § [infra-S6] `POST
// /api/connection-profiles[/{id}]/test`). Both target a device only — never a typed host (the `ldap`
// credential names its own domain controllers; a `psrp` test runs against the organisation device,
// optionally through one of its member servers). Steps, what was read (the Exchange organisation for
// `ldap`; the account's commands as a privilege report for `psrp`), the reason of a failure in the
// viewer's language, the certificate fingerprint with "pin" only while the form's check is off, and
// the NL-1 stored-secret gate (password; for `psrp` also the keytab). A test stores nothing.
import { useEffect, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { L10n } from '../../../api/dashboards';
import {
  LDAP_REASONS,
  ldapCredApi,
  PSRP_REASONS,
  psrpCredApi,
  type LdapCredentialsInput,
  type LdapTestResult,
  type PsrpCredentialsInput,
  type PsrpTestResult,
} from '../../../api/infraExchange';
import { serverText, useInfraT } from '../../../i18n/infra';
import { DevicePicker } from '../../Dependency';
import { StatusGlyph } from '../../Status';
import { Button, ErrorBox, Field, Modal, Notice } from '../../ui';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { PinOffer, TestSteps } from './HttpApiTestDialog';
import { exFailureOf } from './ldapForm';
import { secretRequiredFields, TestSecretInputs, useTestSecrets } from './testSecrets';

export type ExKind = 'ldap' | 'psrp';
const REASONS: Record<ExKind, readonly string[]> = { ldap: LDAP_REASONS, psrp: PSRP_REASONS };

/** Why the test failed, in the viewer's language: `message_l10n` first, else this build's text. */
export function exReasonText(
  ti: ReturnType<typeof useInfraT>,
  lang: string,
  kind: ExKind,
  reason: string | null | undefined,
  message: L10n | null | undefined,
): string {
  const server = message ? serverText('', message, lang) : '';
  if (server) return server;
  return reason && REASONS[kind].includes(reason) ? ti(`s6.${kind}.reason.${reason}`) : '';
}

type Creds<K extends ExKind> = K extends 'ldap' ? LdapCredentialsInput : PsrpCredentialsInput;

export function ExchangeTestDialog<K extends ExKind>({
  kind,
  open,
  onClose,
  name,
  profileId,
  credentials,
  deviceId,
  storedSecretsUnused,
  verifyTls,
  onPin,
  onReason,
}: {
  kind: K;
  open: boolean;
  onClose: () => void;
  name: string;
  profileId?: number;
  /** unsaved values (the whole object when there is no profile) */
  credentials?: Creds<K>;
  /** default target: this device (for `psrp`: the organisation device) */
  deviceId?: number;
  storedSecretsUnused?: boolean;
  verifyTls?: boolean;
  onPin?: (sha: string) => void;
  onReason?: (reason: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const ti = useInfraT();
  const [dev, setDev] = useState<number | null>(deviceId ?? null);
  const [server, setServer] = useState<number | null>(null);
  const [pinned, setPinned] = useState<string | null>(null);
  const secrets = useTestSecrets([]);
  const { clear } = secrets;
  const run = useMutation({
    mutationFn: (req: {
      device_id: number;
      server_device_id?: number;
      credentials?: Partial<Creds<K>>;
    }): Promise<LdapTestResult | PsrpTestResult> => {
      const { credentials: c, ...body } = req;
      if (kind === 'ldap') {
        const b = { device_id: body.device_id };
        return profileId !== undefined
          ? ldapCredApi.testProfile(profileId, {
              ...b,
              ...(c ? { credentials: c as Partial<LdapCredentialsInput> } : {}),
            })
          : ldapCredApi.testCredentials({
              ...b,
              credentials: (c ?? credentials) as LdapCredentialsInput,
            });
      }
      return profileId !== undefined
        ? psrpCredApi.testProfile(profileId, {
            ...body,
            ...(c ? { credentials: c as Partial<PsrpCredentialsInput> } : {}),
          })
        : psrpCredApi.testCredentials({
            ...body,
            credentials: (c ?? credentials) as PsrpCredentialsInput,
          });
    },
    onError: secrets.onError,
  });
  const { reset } = run;
  useEffect(() => {
    clear();
    if (!open) return;
    reset();
    setDev(deviceId ?? null);
    setServer(null);
    setPinned(null);
  }, [open, reset, deviceId, clear]);
  // another target: a typed secret is not sent to it
  useEffect(() => {
    clear();
    reset();
  }, [dev, server, clear, reset]);
  const go = () => {
    if (dev === null) return;
    const entered = secrets.entered();
    const merged = { ...(credentials ?? {}), ...entered };
    run.mutate({
      device_id: dev,
      ...(kind === 'psrp' && server !== null ? { server_device_id: server } : {}),
      ...(Object.keys(merged).length &&
      (profileId !== undefined || (credentials && Object.keys(entered).length))
        ? { credentials: merged as Partial<Creds<K>> }
        : {}),
    });
  };
  const p = `${kind}-test`;
  const gate = secretRequiredFields(run.error) !== null;
  const fail = exFailureOf(run.error, kind === 'ldap' ? 'ldap_error' : 'psrp_error');
  const reasonText = fail
    ? exReasonText(ti, i18n.language, kind, fail.reason, fail.message_l10n)
    : '';
  const failReason = fail?.reason ?? null;
  useEffect(() => {
    if (failReason) onReason?.(failReason);
  }, [failReason, onReason]);
  const r = run.data;
  const sha = r?.certificate_sha256 ?? fail?.certificate_sha256 ?? null;
  const canPin = !!onPin && verifyTls === false;
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={name ? ti(`s6.${kind}.testTitle`, { name }) : ti(`s6.${kind}.testTitleUnsaved`)}
      testId={`${p}-dialog`}
      footer={
        <>
          <Button
            variant="primary"
            busy={run.isPending}
            disabled={dev === null}
            onClick={go}
            data-testid={`${p}-run`}
          >
            {t('profiles.runTest')}
          </Button>
          <Button onClick={onClose}>{t('common.close')}</Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="m-0 text-xs text-ink-muted">{ti(`s6.${kind}.testHint`)}</p>
        {storedSecretsUnused && (
          <Notice tone="warning" className="text-[13px]">
            {ti('f0.test.storedNotUsed')}
          </Notice>
        )}
        <Field label={ti(kind === 'psrp' ? 's6.psrp.orgDevice' : 's6.ldap.orgDevice')}>
          <DevicePicker value={dev} onChange={setDev} label={t('profiles.device')} />
        </Field>
        {kind === 'psrp' && (
          <Field label={ti('s6.psrp.serverDevice')} hint={ti('s6.psrp.serverDeviceHint')}>
            <DevicePicker value={server} onChange={setServer} label={ti('s6.psrp.serverDevice')} />
          </Field>
        )}
        <TestSecretInputs
          secrets={secrets}
          error={run.error}
          targetKind="device"
          manual={profileId === undefined}
          prefix={p}
        />
        {gate ? null : reasonText ? (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid={`${p}-reason`} data-reason={fail?.reason ?? ''}>
              {reasonText}
            </span>
          </Notice>
        ) : (
          run.error && <ErrorBox error={run.error} />
        )}
        {fail?.steps && <TestSteps steps={fail.steps} testId={`${p}-steps`} />}
        {r && (
          <div className="space-y-3" data-testid={`${p}-result`}>
            <p className="m-0 flex flex-wrap items-center gap-2 text-sm font-medium text-status-up">
              <StatusGlyph status="up" size={14} />
              <span>
                {ti('f0.test.ok', { ms: r.ms })} · <bdi dir="ltr">{r.server}</bdi>
              </span>
            </p>
            {r.kind === 'ldap' && (
              <p className="m-0 text-[13.5px]" data-testid="ldap-test-org">
                {r.org ? (
                  <>
                    {ti('s6.ldap.org')}{' '}
                    <bdi dir="auto" className="font-medium">
                      {r.org.name}
                    </bdi>
                  </>
                ) : (
                  ti('s6.ldap.reason.no_exchange_org')
                )}
              </p>
            )}
            <TestSteps steps={r.steps} testId={`${p}-steps`} />
            {r.kind === 'psrp' && <PrivilegeReportView report={r.privileges} source="exchange" />}
          </div>
        )}
        {sha && (
          <>
            <PinOffer
              sha={sha}
              pinned={pinned === sha}
              testIdPrefix={p}
              onPin={
                canPin
                  ? (s) => {
                      onPin!(s);
                      setPinned(s);
                    }
                  : undefined
              }
            />
            {onPin && verifyTls !== false && (
              <Notice tone="neutral" className="text-[13px]">
                <span data-testid={`${p}-verify-hint`}>{ti('s2.test.pinNeedsVerifyOff')}</span>
              </Notice>
            )}
          </>
        )}
      </div>
    </Modal>
  );
}
