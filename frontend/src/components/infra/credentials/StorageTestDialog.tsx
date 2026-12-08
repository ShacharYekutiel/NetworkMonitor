// [infra-S2] S2-F1: the `storage_api` connection test (api.md § [infra-S2] `POST
// /api/connection-profiles[/{id}]/test`, kind `storage_api`): target, optional port, the steps
// connect / tls / auth / about / privileges, the cluster read (ONTAP version, cluster name), the
// account scope, the privilege report with its information notes, and the certificate fingerprint.
// "Pin this certificate" is offered only while the form's certificate check is off (architecture
// § IT.7.11); with the check on, the form is told how. A test stores nothing: it never pins and never
// accepts a risk. Below ONTAP 9.6 the test fails at step `about` and says why.
import { useEffect, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  storageCredApi,
  type StorageCredentialsInput,
  type StorageTestInput,
  type StorageTestResult,
} from '../../../api/infraStorage';
import type { L10n } from '../../../api/dashboards';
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
import { storageFailureOf } from './storageForm';

/** "Cluster account" / "SVM account (svm1)". */
export function AccountScopeText({
  scope,
  svm,
}: {
  scope: 'cluster' | 'svm' | null;
  svm: string | null;
}) {
  const ti = useInfraT();
  if (!scope) return null;
  return (
    <span data-testid="storage-account" data-scope={scope}>
      {scope === 'svm' ? (
        <>
          {ti('s2.account.svm')}
          {svm && (
            <>
              {' '}
              (<bdi dir="auto">{svm}</bdi>)
            </>
          )}
        </>
      ) : (
        ti('s2.account.cluster')
      )}
    </span>
  );
}

/**
 * Why a sign-in failed, in the viewer's language (api.md § [infra-S2] `reason` / `message_l10n`,
 * c26d694): `rest_unavailable` → the ONTAP-from-9.6 line; any other reason → the server's text.
 * Nothing when neither is known (the error box keeps the plain message).
 */
export function StorageFailureText({
  reason,
  message,
  testId,
}: {
  reason: string | null | undefined;
  message: L10n | null | undefined;
  testId: string;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const text =
    reason === 'rest_unavailable'
      ? ti('s2.test.aboutFailed')
      : message
        ? serverText('', message, i18n.language)
        : '';
  if (!text) return null;
  return (
    <span data-testid={testId} data-reason={reason ?? ''}>
      {text}
    </span>
  );
}

export function StorageTestDialog({
  open,
  onClose,
  name,
  profileId,
  credentials,
  deviceId,
  storedSecretsUnused,
  verifyTls,
  onPin,
}: {
  open: boolean;
  onClose: () => void;
  name: string;
  /** a saved profile (its stored password is used; `credentials` merged over it) */
  profileId?: number;
  /** unsaved values (the whole object when there is no profile) */
  credentials?: StorageCredentialsInput;
  /** default target: this device */
  deviceId?: number;
  /** a stored password exists that this test cannot use */
  storedSecretsUnused?: boolean;
  /** the form's certificate check; the pin is offered only while it is off */
  verifyTls?: boolean;
  /** "pin this certificate": puts the fingerprint into the form */
  onPin?: (sha: string) => void;
}) {
  const { t } = useTranslation();
  const ti = useInfraT();
  const [targetKind, setTargetKind] = useState<'device' | 'host'>('device');
  const [dev, setDev] = useState<number | null>(deviceId ?? null);
  const [host, setHost] = useState('');
  const [port, setPort] = useState('');
  const [pinned, setPinned] = useState<string | null>(null);
  // [1.8.1] secrets typed for this test after a 422 secret_required (saved profile only)
  const predicted = usePredictedSecrets(profileId, open, targetKind, credentials);
  const secrets = useTestSecrets(predicted);
  const { clear } = secrets;
  // the request is built by the click (target, port, the typed secrets) and passed to `mutate`
  const run = useMutation({
    mutationFn: (req: {
      body: StorageTestInput;
      credentials?: Partial<StorageCredentialsInput>;
    }) =>
      profileId !== undefined
        ? storageCredApi.testProfile(profileId, {
            ...req.body,
            ...(req.credentials ? { credentials: req.credentials as StorageCredentialsInput } : {}),
          })
        : storageCredApi.testCredentials({
            ...req.body,
            credentials: credentials ?? {
              auth: 'basic',
              username: '',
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
    const merged = { ...(credentials ?? {}), ...secrets.entered() };
    run.mutate({
      body: { ...target, ...(p !== null ? { port: p } : {}) } as StorageTestInput,
      ...(profileId !== undefined && Object.keys(merged).length ? { credentials: merged } : {}),
    });
  };
  const gate = secretRequiredFields(run.error) !== null;
  const r: StorageTestResult | undefined = run.data;
  const fail = storageFailureOf(run.error);
  const sha = r?.certificate_sha256 ?? fail?.certificate_sha256 ?? null;
  const tlsFailed = fail?.step === 'tls';
  // the pin is offered only with the form's certificate check off (a pin with it on is kept by
  // the form, but the test does not suggest one)
  const canPin = !!onPin && verifyTls === false;
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={name ? ti('s2.test.title', { name }) : ti('s2.test.titleUnsaved')}
      testId="storage-test-dialog"
      footer={
        <>
          <Button
            variant="primary"
            busy={run.isPending}
            disabled={!target || p === 'invalid'}
            onClick={go}
            data-testid="storage-test-run"
          >
            {t('profiles.runTest')}
          </Button>
          <Button onClick={onClose}>{t('common.close')}</Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="m-0 text-xs text-ink-muted">{ti('s2.test.hint')}</p>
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
          <Field label={t('profiles.host')} hint={t('profiles.hostHint')}>
            <Input
              value={host}
              onChange={(e) => setHost(e.target.value)}
              dir="ltr"
              maxLength={255}
              className="font-mono"
              placeholder="cluster1.example.test"
              data-testid="storage-test-host"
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
            aria-describedby="storage-test-port-hint"
            data-testid="storage-test-port"
          />
          <span
            id="storage-test-port-hint"
            className={cx(
              'mt-1.5 block text-xs',
              p === 'invalid' ? 'text-status-down' : 'text-ink-subtle',
            )}
          >
            {p === 'invalid' ? ti('f0.test.portInvalid') : ti('s2.test.portHint')}
          </span>
        </label>
        <TestSecretInputs
          secrets={secrets}
          error={run.error}
          targetKind={targetKind}
          prefix="storage-test"
        />
        {/* the reason in the viewer's language when the server gives one, else the plain error */}
        {gate ? null : fail && (fail.reason === 'rest_unavailable' || fail.message_l10n) ? (
          <Notice tone="warning" className="text-[13px]">
            <StorageFailureText
              reason={fail.reason}
              message={fail.message_l10n}
              testId={
                fail.reason === 'rest_unavailable' ? 'storage-test-rest96' : 'storage-test-reason'
              }
            />
          </Notice>
        ) : (
          run.error && <ErrorBox error={run.error} />
        )}
        {fail?.steps && <TestSteps steps={fail.steps} testId="storage-test-steps" />}
        {r && (
          <div className="space-y-3" data-testid="storage-test-result">
            <p className="m-0 flex flex-wrap items-center gap-2 text-sm font-medium text-status-up">
              <StatusGlyph status="up" size={14} />
              <span>
                {ti('f0.test.ok', { ms: r.ms })} · <bdi dir="ltr">{`${r.host}:${r.port}`}</bdi>
              </span>
            </p>
            {r.about && (
              <p className="m-0 text-[13.5px]" data-testid="storage-test-about">
                <bdi dir="ltr">
                  {ti('s2.about', {
                    product: r.about.product,
                    version: r.about.version,
                    cluster: r.about.cluster_name,
                  })}
                </bdi>
              </p>
            )}
            {r.account?.scope && (
              <p className="m-0 text-[13.5px]">
                <AccountScopeText scope={r.account.scope} svm={r.account.svm} />
              </p>
            )}
            <TestSteps steps={r.steps} testId="storage-test-steps" privileges={r.privileges} />
            <PrivilegeReportView report={r.privileges} source="storage" />
          </div>
        )}
        {sha && (
          <>
            <PinOffer
              sha={sha}
              pinned={pinned === sha}
              testIdPrefix="storage-test"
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
                <span data-testid="storage-test-verify-hint">
                  {tlsFailed ? ti('s2.test.selfSigned') : ti('s2.test.pinNeedsVerifyOff')}
                </span>
              </Notice>
            )}
          </>
        )}
      </div>
    </Modal>
  );
}
