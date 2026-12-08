// [infra-S3] S3-F1: the `winrm` connection test (api.md § [infra-S3] `POST
// /api/connection-profiles[/{id}]/test`, kind `winrm`; architecture § IT.8.7): target, optional port,
// the steps resolve / connect / tls / auth / identify / query / privileges, the Windows version read,
// the privilege report, the reason of a failure in the viewer's language, the certificate
// fingerprint with "pin this certificate" only while the form's certificate check is off, and the
// [1.8.1] stored-secret gate (password, keytab, client key). A test stores nothing: it never pins
// and never accepts a risk. The click builds the request.
import { useEffect, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { L10n } from '../../../api/dashboards';
import {
  productTypeOf,
  WINRM_REASONS,
  winrmCredApi,
  type WinrmCredentialsInput,
  type WinrmTestInput,
  type WinrmTestResult,
  winrmAboutOf,
} from '../../../api/infraServers';
import { serverText, useInfraT } from '../../../i18n/infra';
import { DevicePicker } from '../../Dependency';
import { ModeRadios } from '../../CredentialModePicker';
import { StatusGlyph } from '../../Status';
import { testTarget } from '../../profiles/ProfileTestDialog';
import { Button, cx, ErrorBox, Field, Input, Modal, Notice } from '../../ui';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { PinOffer, TestSteps } from './HttpApiTestDialog';
import { parsePort } from './httpApiForm';
import {
  secretRequiredFields,
  TestSecretInputs,
  usePredictedSecrets,
  useTestSecrets,
} from './testSecrets';
import { winrmFailureOf } from './winrmForm';

/**
 * Why a WinRM sign-in failed, in the viewer's language: the server's `message_l10n` when it sends
 * one, else this build's text for a known `reason`; nothing otherwise (the error box keeps the
 * plain message).
 */
export function winrmReasonText(
  ti: ReturnType<typeof useInfraT>,
  lang: string,
  reason: string | null | undefined,
  message: L10n | null | undefined,
): string {
  const server = message ? serverText('', message, lang) : '';
  if (server) return server;
  return reason && (WINRM_REASONS as readonly string[]).includes(reason)
    ? ti(`s3.reason.${reason}`)
    : '';
}

/**
 * The words for a `ProductType` (1 workstation, 2 domain controller, 3 server); '' for a missing or
 * unknown value, so no raw i18n key ever reaches the screen (owner: Server 2025 showed
 * `infra.s3.productType.undefined`).
 */
export function productTypeText(ti: ReturnType<typeof useInfraT>, v: unknown): string {
  const pt = productTypeOf(v);
  return pt ? ti(`s3.productType.${pt}`, { defaultValue: '' }) : '';
}

/**
 * "Windows Server 2022 Standard · 10.0.20348 · server" (Caption, Version, ProductType); a part
 * that is missing or unknown is left out with its separator.
 */
export function WinrmAboutText({ about }: { about: WinrmTestResult['about'] }) {
  const ti = useInfraT();
  const a = winrmAboutOf(about);
  if (!a) return null;
  const os = [a.caption, a.version].filter(Boolean).join(' · ');
  const pt = productTypeText(ti, a.product_type);
  return (
    <span data-testid="winrm-about" data-product-type={a.product_type ?? ''}>
      {os && <bdi dir="ltr">{os}</bdi>}
      {os && pt && ' · '}
      {pt && <span data-testid="winrm-about-product-type">{pt}</span>}
    </span>
  );
}

export function WinrmTestDialog({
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
  open: boolean;
  onClose: () => void;
  name: string;
  /** a saved profile (its stored secrets are used for its own devices; `credentials` merged over it) */
  profileId?: number;
  /** unsaved values (the whole object when there is no profile) */
  credentials?: WinrmCredentialsInput;
  /** default target: this device */
  deviceId?: number;
  /** stored secrets exist that this test cannot use */
  storedSecretsUnused?: boolean;
  /** the form's certificate check; the pin is offered only while it is off */
  verifyTls?: boolean;
  /** "pin this certificate": puts the fingerprint into the form */
  onPin?: (sha: string) => void;
  /** b7346f3: the failure reason, so the form can show a hint at its field (KDC) */
  onReason?: (reason: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const ti = useInfraT();
  const [targetKind, setTargetKind] = useState<'device' | 'host'>('device');
  const [dev, setDev] = useState<number | null>(deviceId ?? null);
  const [host, setHost] = useState('');
  const [port, setPort] = useState('');
  const [pinned, setPinned] = useState<string | null>(null);
  const predicted = usePredictedSecrets(profileId, open, targetKind, credentials);
  const secrets = useTestSecrets(predicted);
  const { clear } = secrets;
  const run = useMutation({
    mutationFn: (req: { body: WinrmTestInput; credentials?: Partial<WinrmCredentialsInput> }) =>
      profileId !== undefined
        ? winrmCredApi.testProfile(profileId, {
            ...req.body,
            ...(req.credentials ? { credentials: req.credentials } : {}),
          })
        : winrmCredApi.testCredentials({
            ...req.body,
            // manual values, with the secret typed after a 422 secret_required merged over them
            credentials: (req.credentials as WinrmCredentialsInput | undefined) ??
              credentials ?? {
                auth: 'kerberos',
                username: null,
                realm: null,
                kdc: null,
                spn_host: null,
                client_cert_pem: null,
                transport: 'https',
                port: null,
                verify_tls: true,
                ca_pem: null,
                pinned_sha256: null,
              },
          }),
    onError: secrets.onError,
  });
  const { reset } = run;
  useEffect(() => {
    clear(); // on open and on close: a typed secret is never kept
    if (!open) return;
    reset();
    setDev(deviceId ?? null);
    setTargetKind('device');
    setPinned(null);
  }, [open, reset, deviceId, clear]);
  // another target: what the server named no longer applies, and a typed secret is not sent to it
  useEffect(() => {
    clear();
    reset();
  }, [targetKind, dev, clear, reset]);

  const target = testTarget(targetKind, dev, host);
  const p = parsePort(port);
  const go = () => {
    if (!target || p === 'invalid') return;
    const entered = secrets.entered();
    const merged = { ...(credentials ?? {}), ...entered };
    run.mutate({
      body: { ...target, ...(p !== null ? { port: p } : {}) } as WinrmTestInput,
      // a saved profile: the unsaved values and typed secrets over it; manual values (no profile):
      // the typed secret goes with them too (QA2: it was dropped, so the 422 repeated forever)
      ...(Object.keys(merged).length &&
      (profileId !== undefined || (credentials && Object.keys(entered).length))
        ? { credentials: merged }
        : {}),
    });
  };
  const gate = secretRequiredFields(run.error) !== null;
  const r: WinrmTestResult | undefined = run.data;
  const fail = winrmFailureOf(run.error);
  const reasonText = fail ? winrmReasonText(ti, i18n.language, fail.reason, fail.message_l10n) : '';
  const sha = r?.certificate_sha256 ?? fail?.certificate_sha256 ?? null;
  const tlsFailed = fail?.step === 'tls';
  const failReason = fail?.reason ?? null;
  useEffect(() => {
    if (failReason) onReason?.(failReason);
  }, [failReason, onReason]);
  const canPin = !!onPin && verifyTls === false;
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={name ? ti('s3.test.title', { name }) : ti('s3.test.titleUnsaved')}
      testId="winrm-test-dialog"
      footer={
        <>
          <Button
            variant="primary"
            busy={run.isPending}
            disabled={!target || p === 'invalid'}
            onClick={go}
            data-testid="winrm-test-run"
          >
            {t('profiles.runTest')}
          </Button>
          <Button onClick={onClose}>{t('common.close')}</Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="m-0 text-xs text-ink-muted">{ti('s3.test.hint')}</p>
        {storedSecretsUnused && (
          <Notice tone="warning" className="text-[13px]">
            {ti('f0.test.storedNotUsed')}
          </Notice>
        )}
        <ModeRadios
          label={t('profiles.target')}
          value={targetKind}
          onChange={setTargetKind}
          options={[
            { value: 'device', label: t('profiles.targetDevice') },
            { value: 'host', label: t('profiles.targetHost') },
          ]}
        />
        {targetKind === 'device' ? (
          <Field label={t('profiles.device')}>
            <DevicePicker value={dev} onChange={setDev} label={t('profiles.device')} />
          </Field>
        ) : (
          <Field label={t('profiles.host')} hint={ti('s3.test.hostHint')}>
            <Input
              value={host}
              onChange={(e) => setHost(e.target.value)}
              dir="ltr"
              maxLength={255}
              className="font-mono"
              placeholder="srv01.example.test"
              data-testid="winrm-test-host"
            />
          </Field>
        )}
        <label className="block min-w-0 sm:max-w-[12rem]">
          <span className="mb-1.5 block text-[13.5px] text-ink-muted">{ti('f0.test.port')}</span>
          <Input
            value={port}
            onChange={(e) => setPort(e.target.value)}
            inputMode="numeric"
            dir="ltr"
            maxLength={5}
            aria-invalid={p === 'invalid'}
            aria-describedby="winrm-test-port-hint"
            data-testid="winrm-test-port"
          />
          <span
            id="winrm-test-port-hint"
            className={cx(
              'mt-1.5 block text-xs',
              p === 'invalid' ? 'text-status-down' : 'text-ink-subtle',
            )}
          >
            {p === 'invalid' ? ti('f0.test.portInvalid') : ti('s3.test.portHint')}
          </span>
        </label>
        <TestSecretInputs
          secrets={secrets}
          error={run.error}
          targetKind={targetKind}
          manual={profileId === undefined}
          prefix="winrm-test"
        />
        {gate ? null : reasonText ? (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="winrm-test-reason" data-reason={fail?.reason ?? ''}>
              {reasonText}
            </span>
          </Notice>
        ) : (
          run.error && <ErrorBox error={run.error} />
        )}
        {fail?.steps && <TestSteps steps={fail.steps} testId="winrm-test-steps" />}
        {r && (
          <div className="space-y-3" data-testid="winrm-test-result">
            <p className="m-0 flex flex-wrap items-center gap-2 text-sm font-medium text-status-up">
              <StatusGlyph status="up" size={14} />
              <span>
                {ti('f0.test.ok', { ms: r.ms })} · <bdi dir="ltr">{`${r.host}:${r.port}`}</bdi>
              </span>
            </p>
            {r.about && (
              <p className="m-0 text-[13.5px]">
                <WinrmAboutText about={r.about} />
              </p>
            )}
            <TestSteps steps={r.steps} testId="winrm-test-steps" privileges={r.privileges} />
            <PrivilegeReportView report={r.privileges} source="winrm" />
          </div>
        )}
        {sha && (
          <>
            <PinOffer
              sha={sha}
              pinned={pinned === sha}
              testIdPrefix="winrm-test"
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
                <span data-testid="winrm-test-verify-hint">
                  {tlsFailed ? ti('s3.test.selfSigned') : ti('s2.test.pinNeedsVerifyOff')}
                </span>
              </Notice>
            )}
          </>
        )}
      </div>
    </Modal>
  );
}
