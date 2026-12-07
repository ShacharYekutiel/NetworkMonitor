// [infra-S5] S5-F1: the `db` connection test (api.md § [infra-S5] `POST
// /api/connection-profiles[/{id}]/test`, kind `db`): target, optional port and instance, the steps
// resolve / connect / tls / login / about / privileges, what the server is (version, edition, host
// OS, instance), the privilege report, the reason of a failure in the viewer's language, the
// certificate fingerprint with "pin this certificate" only while the form's certificate check is off,
// and the NL-1 stored-secret gate (password). A test stores nothing; no statement text is shown.
import { useEffect, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { L10n } from '../../../api/dashboards';
import {
  DB_REASONS,
  dbCredApi,
  type DbCredentialsInput,
  type DbTestInput,
  type DbTestResult,
  type SqlAbout,
} from '../../../api/infraSql';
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
import { dbFailureOf, DB_INSTANCE_MAX } from './dbForm';

/** Why a SQL Server connection failed: the server's `message_l10n`, else this build's text. */
export function dbReasonText(
  ti: ReturnType<typeof useInfraT>,
  lang: string,
  reason: string | null | undefined,
  message: L10n | null | undefined,
): string {
  const server = message ? serverText('', message, lang) : '';
  if (server) return server;
  return reason && (DB_REASONS as readonly string[]).includes(reason)
    ? ti(`s5.reason.${reason}`)
    : '';
}

/** "Microsoft SQL Server 2022 Standard Edition · 16.0.4135.4 CU · Windows · instance SQL01". */
export function SqlAboutText({ about }: { about: SqlAbout | null | undefined }) {
  const ti = useInfraT();
  if (!about) return null;
  return (
    <span data-testid="sql-about">
      <bdi dir="ltr">
        {about.edition} · {about.product_version}
        {about.product_level ? ` ${about.product_level}` : ''}
      </bdi>
      {about.host_os && <> · {ti(`s5.os.${about.host_os}`)}</>}
      {about.instance_name && (
        <>
          {' '}
          · {ti('s5.about.instance')} <bdi dir="ltr">{about.instance_name}</bdi>
        </>
      )}
      {about.engine_edition === 4 && <> · {ti('s5.about.express')}</>}
    </span>
  );
}

export function DbTestDialog({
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
  credentials?: DbCredentialsInput;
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
  const [instance, setInstance] = useState('');
  const [pinned, setPinned] = useState<string | null>(null);
  const predicted = usePredictedSecrets(profileId, open, targetKind, credentials);
  const secrets = useTestSecrets(predicted);
  const { clear } = secrets;
  const run = useMutation({
    mutationFn: (req: { body: DbTestInput; credentials?: Partial<DbCredentialsInput> }) =>
      profileId !== undefined
        ? dbCredApi.testProfile(profileId, {
            ...req.body,
            ...(req.credentials ? { credentials: req.credentials } : {}),
          })
        : dbCredApi.testCredentials({
            ...req.body,
            // manual values, with the secret typed after a 422 secret_required merged over them
            credentials: (req.credentials as DbCredentialsInput | undefined) ??
              credentials ?? {
                auth: 'sql',
                username: null,
                realm: null,
                kdc: null,
                spn_host: null,
                port: null,
                instance: null,
                use_browser: false,
                encrypt: 'mandatory',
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
  const inst = instance.trim();
  const instBad = inst.length > DB_INSTANCE_MAX || /[\s\\/]/.test(inst);
  const go = () => {
    if (!target || p === 'invalid' || instBad) return;
    const entered = secrets.entered();
    const merged = { ...(credentials ?? {}), ...entered };
    run.mutate({
      body: {
        ...target,
        ...(p !== null ? { port: p } : {}),
        ...(inst ? { instance: inst } : {}),
      } as DbTestInput,
      // a saved profile: the unsaved values and typed secrets over it; manual values (no profile):
      // the typed secret goes with them too (QA2: it was dropped, so the 422 repeated forever)
      ...(Object.keys(merged).length &&
      (profileId !== undefined || (credentials && Object.keys(entered).length))
        ? { credentials: merged }
        : {}),
    });
  };
  const gate = secretRequiredFields(run.error) !== null;
  const r: DbTestResult | undefined = run.data;
  const fail = dbFailureOf(run.error);
  const reasonText = fail ? dbReasonText(ti, i18n.language, fail.reason, fail.message_l10n) : '';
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
      title={name ? ti('s5.test.title', { name }) : ti('s5.test.titleUnsaved')}
      testId="db-test-dialog"
      footer={
        <>
          <Button
            variant="primary"
            busy={run.isPending}
            disabled={!target || p === 'invalid' || instBad}
            onClick={go}
            data-testid="db-test-run"
          >
            {t('profiles.runTest')}
          </Button>
          <Button onClick={onClose}>{t('common.close')}</Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="m-0 text-xs text-ink-muted">{ti('s5.test.hint')}</p>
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
          <Field label={t('profiles.host')} hint={ti('s5.test.hostHint')}>
            <Input
              value={host}
              onChange={(e) => setHost(e.target.value)}
              dir="ltr"
              maxLength={255}
              className="font-mono"
              placeholder="sql01.example.test"
              data-testid="db-test-host"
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
            aria-describedby="db-test-port-hint"
            data-testid="db-test-port"
          />
          <span
            id="db-test-port-hint"
            className={cx(
              'mt-1.5 block text-xs',
              p === 'invalid' ? 'text-status-down' : 'text-ink-subtle',
            )}
          >
            {p === 'invalid' ? ti('f0.test.portInvalid') : ti('s5.test.portHint')}
          </span>
        </label>
        <label className="block min-w-0 sm:max-w-xs">
          <span className="mb-1.5 block text-[13.5px] text-ink-muted">
            {ti('s5.cred.instance')}
          </span>
          <Input
            value={instance}
            onChange={(e) => setInstance(e.target.value)}
            dir="ltr"
            maxLength={DB_INSTANCE_MAX}
            aria-invalid={instBad}
            data-testid="db-test-instance"
          />
          <span
            className={cx('mt-1.5 block text-xs', instBad ? 'text-status-down' : 'text-ink-subtle')}
          >
            {instBad ? ti('s5.cred.err.instance') : ti('s5.test.instanceHint')}
          </span>
        </label>
        <TestSecretInputs
          secrets={secrets}
          error={run.error}
          targetKind={targetKind}
          manual={profileId === undefined}
          prefix="db-test"
        />
        {gate ? null : reasonText ? (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="db-test-reason" data-reason={fail?.reason ?? ''}>
              {reasonText}
            </span>
          </Notice>
        ) : (
          run.error && <ErrorBox error={run.error} />
        )}
        {fail?.steps && <TestSteps steps={fail.steps} testId="db-test-steps" />}
        {r && (
          <div className="space-y-3" data-testid="db-test-result">
            <p className="m-0 flex flex-wrap items-center gap-2 text-sm font-medium text-status-up">
              <StatusGlyph status="up" size={14} />
              <span>
                {ti('f0.test.ok', { ms: r.ms })} · <bdi dir="ltr">{`${r.host}:${r.port}`}</bdi>
              </span>
            </p>
            {r.about && (
              <p className="m-0 text-[13.5px]">
                <SqlAboutText about={r.about} />
              </p>
            )}
            <TestSteps steps={r.steps} testId="db-test-steps" privileges={r.privileges} />
            <PrivilegeReportView report={r.privileges} source="db" />
          </div>
        )}
        {sha && (
          <>
            <PinOffer
              sha={sha}
              pinned={pinned === sha}
              testIdPrefix="db-test"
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
                <span data-testid="db-test-verify-hint">
                  {tlsFailed ? ti('s5.test.selfSigned') : ti('s2.test.pinNeedsVerifyOff')}
                </span>
              </Notice>
            )}
          </>
        )}
      </div>
    </Modal>
  );
}
