// [infra-S1] S1-F5: the `vsphere` connection test (api.md § [infra-S1] `POST
// /api/connection-profiles[/{id}]/test`, kind `vsphere`): target, optional port, the steps connect /
// tls / auth / about / privileges, the version read, the privilege report, and "pin this certificate"
// from the reported fingerprint (also after a failed test: `502 vsphere_error` details). A test
// stores nothing: it never pins and never accepts a risk.
import { useEffect, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  vsphereCredApi,
  type VsphereCredentialsInput,
  type VsphereTestInput,
  type VsphereTestResult,
} from '../../../api/infraVsphere';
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
import { vsphereFailureOf } from './vsphereForm';

export function VsphereTestDialog({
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
  credentials?: VsphereCredentialsInput;
  /** default target: this device */
  deviceId?: number;
  /** a stored password exists that this test cannot use */
  storedSecretsUnused?: boolean;
  /** the form's certificate check (a pin of a self-signed certificate needs it off) */
  verifyTls?: boolean;
  /** "pin this certificate": puts the fingerprint into the form */
  onPin?: (sha: string) => void;
}) {
  const { t, i18n } = useTranslation();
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
      body: VsphereTestInput;
      credentials?: Partial<VsphereCredentialsInput>;
    }) =>
      profileId !== undefined
        ? vsphereCredApi.testProfile(profileId, {
            ...req.body,
            ...(req.credentials ? { credentials: req.credentials as VsphereCredentialsInput } : {}),
          })
        : vsphereCredApi.testCredentials({
            ...req.body,
            credentials: credentials ?? {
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
      body: { ...target, ...(p !== null ? { port: p } : {}) } as VsphereTestInput,
      ...(profileId !== undefined && Object.keys(merged).length ? { credentials: merged } : {}),
    });
  };
  const gate = secretRequiredFields(run.error) !== null;
  const r: VsphereTestResult | undefined = run.data;
  const fail = vsphereFailureOf(run.error);
  const sha = r?.certificate_sha256 ?? fail?.certificate_sha256 ?? null;
  const tlsFailed = fail?.step === 'tls';
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={name ? ti('s1.test.title', { name }) : ti('s1.test.titleUnsaved')}
      testId="vsphere-test-dialog"
      footer={
        <>
          <Button
            variant="primary"
            busy={run.isPending}
            disabled={!target || p === 'invalid'}
            onClick={go}
            data-testid="vsphere-test-run"
          >
            {t('profiles.runTest')}
          </Button>
          <Button onClick={onClose}>{t('common.close')}</Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="m-0 text-xs text-ink-muted">{ti('s1.test.hint')}</p>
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
              placeholder="vcenter.example.test"
              data-testid="vsphere-test-host"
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
            aria-describedby="vsphere-test-port-hint"
            data-testid="vsphere-test-port"
          />
          <span
            id="vsphere-test-port-hint"
            className={cx(
              'mt-1.5 block text-xs',
              p === 'invalid' ? 'text-status-down' : 'text-ink-subtle',
            )}
          >
            {p === 'invalid' ? ti('f0.test.portInvalid') : ti('s1.test.portHint')}
          </span>
        </label>
        <TestSecretInputs
          secrets={secrets}
          error={run.error}
          targetKind={targetKind}
          prefix="vsphere-test"
        />
        {/* a694d2c: a known cause (e.g. no permission on the vCenter) with its fix in the viewer's
            language; otherwise the plain error */}
        {run.error &&
        !gate &&
        fail?.message_l10n &&
        serverText('', fail.message_l10n, i18n.language) ? (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="vsphere-test-reason" data-step={fail.step ?? ''}>
              {serverText('', fail.message_l10n, i18n.language)}
            </span>
          </Notice>
        ) : (
          run.error && !gate && <ErrorBox error={run.error} />
        )}
        {fail?.steps && <TestSteps steps={fail.steps} testId="vsphere-test-steps" />}
        {r && (
          <div className="space-y-3" data-testid="vsphere-test-result">
            <p className="m-0 flex flex-wrap items-center gap-2 text-sm font-medium text-status-up">
              <StatusGlyph status="up" size={14} />
              <span>
                {ti('f0.test.ok', { ms: r.ms })} · <bdi dir="ltr">{`${r.host}:${r.port}`}</bdi>
              </span>
            </p>
            {r.about && (
              <p className="m-0 text-[13.5px]" data-testid="vsphere-test-about">
                <bdi dir="ltr">
                  {ti('s1.test.about', {
                    product: r.about.product,
                    version: r.about.version,
                    build: r.about.build,
                  })}
                </bdi>
              </p>
            )}
            <TestSteps steps={r.steps} testId="vsphere-test-steps" privileges={r.privileges} />
            <PrivilegeReportView report={r.privileges} />
          </div>
        )}
        {sha && (
          <>
            <PinOffer
              sha={sha}
              pinned={pinned === sha}
              testIdPrefix="vsphere-test"
              onPin={
                onPin
                  ? (s) => {
                      onPin(s);
                      setPinned(s);
                    }
                  : undefined
              }
            />
            {tlsFailed && verifyTls && onPin && (
              <Notice tone="neutral" className="text-[13px]">
                <span data-testid="vsphere-test-verify-hint">{ti('s1.test.selfSigned')}</span>
              </Notice>
            )}
          </>
        )}
      </div>
    </Modal>
  );
}
