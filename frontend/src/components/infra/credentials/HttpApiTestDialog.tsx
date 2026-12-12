// [infra-F0] F0-F3 + IT-X16: the `http_api` connection test (always HTTPS; read-only, nothing
// stored): target, path, port (empty = 443), the steps connect / tls / auth, and "pin this
// certificate" from the reported fingerprint — also after a failed test (502 details).
import { useEffect, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  f0Api,
  type HttpApiCredentialsInput,
  type HttpApiTestInput,
  type HttpApiTestResult,
  type HttpTestStep,
} from '../../../api/infra';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { useInfraT } from '../../../i18n/infra';
import { privilegeText } from '../vsphere/PrivilegeReport';
import { DevicePicker } from '../../Dependency';
import { ModeRadios } from '../../CredentialModePicker';
import { StatusGlyph } from '../../Status';
import { NetCause } from '../../NetCause';
import { testTarget } from '../../profiles/ProfileTestDialog';
import { Button, cx, ErrorBox, Field, Input, Modal, Notice } from '../../ui';
import { failureOf, parsePort, portRefused } from './httpApiForm';
import {
  secretRequiredFields,
  TestSecretInputs,
  usePredictedSecrets,
  useTestSecrets,
} from './testSecrets';

/**
 * [infra-S6] QA8: step details the server writes in English (the PSRP `commands` step), said in the
 * reader's language; any other detail is shown as it comes.
 */
export const KNOWN_STEP_DETAILS: Record<string, string> = {
  'only the approved commands': 'commandsApproved',
  'more than the approved commands': 'commandsMore',
  'commands could not be listed': 'commandsUnlisted',
};

/**
 * [infra-S3] owner (WinRM on Server 2025): the `privileges` step's detail is the report's `state`
 * (`read_only` / `excess` / `unknown` / `not_checked`, every kind's conntest writes it so); said in
 * the reader's language, never as the raw word. `excess` passes (the connection works) but is shown
 * as a warning: the account should have fewer rights.
 */
export const PRIVILEGE_STEP_STATES = ['read_only', 'excess', 'unknown', 'not_checked'] as const;
type PrivState = (typeof PRIVILEGE_STEP_STATES)[number];
const isPrivState = (d: string): d is PrivState =>
  (PRIVILEGE_STEP_STATES as readonly string[]).includes(d);
/** at most this many excess entries are named in the step line (the full list is in the report) */
const STEP_EXCESS_MAX = 3;

/** A step that passed but asks for action: excess rights (any kind) or PSRP extra commands. */
function stepWarns(s: HttpTestStep): boolean {
  if (!s.ok) return false;
  if (s.step === 'privileges') return s.detail === 'excess' || s.detail === 'unknown';
  return KNOWN_STEP_DETAILS[s.detail] === 'commandsMore';
}

export function TestSteps({
  steps,
  testId = 'http-test-steps',
  privileges,
}: {
  steps: HttpTestStep[];
  testId?: string;
  /** the test's privilege report: its excess entries are named in the `privileges` step */
  privileges?: PrivilegeReport | null;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  return (
    <ol className="m-0 grid list-none gap-1.5 p-0" data-testid={testId}>
      {steps.map((s, i) => {
        const warn = stepWarns(s);
        const priv = s.step === 'privileges' && isPrivState(s.detail) ? s.detail : null;
        const excess = priv === 'excess' ? (privileges?.excess ?? []) : [];
        return (
          <li
            key={`${s.step}-${i}`}
            className="flex min-w-0 items-start gap-2 text-[13.5px]"
            data-ok={s.ok}
            data-warn={warn || undefined}
          >
            <span
              className={cx(
                'mt-0.5',
                !s.ok ? 'text-status-down' : warn ? 'text-status-warning' : 'text-status-up',
              )}
            >
              <StatusGlyph status={!s.ok ? 'down' : warn ? 'warning' : 'up'} size={14} />
            </span>
            <span className="min-w-0">
              <span className="font-medium">
                {ti(`f0.test.step.${s.step}`, { defaultValue: s.step })}
                {': '}
                {!s.ok
                  ? ti('f0.test.failed')
                  : warn
                    ? ti('f0.test.passedWarn')
                    : ti('f0.test.passed')}
              </span>
              {priv ? (
                <span
                  className={cx('block text-xs', warn ? 'text-status-warning' : 'text-ink-muted')}
                  data-testid="test-step-detail"
                  data-detail={`priv.${priv}`}
                >
                  {ti(`f0.test.privState.${priv}`)}
                  {excess.length > 0 && (
                    <>
                      {': '}
                      <bdi data-testid="test-step-excess">
                        {excess
                          .slice(0, STEP_EXCESS_MAX)
                          .map((x) => privilegeText(x, i18n.language))
                          .join(', ')}
                      </bdi>
                      {excess.length > STEP_EXCESS_MAX && (
                        <> {ti('s1.priv.more', { count: excess.length - STEP_EXCESS_MAX })}</>
                      )}
                    </>
                  )}
                </span>
              ) : (
                s.detail &&
                (KNOWN_STEP_DETAILS[s.detail] ? (
                  <span
                    className={cx('block text-xs', warn ? 'text-status-warning' : 'text-ink-muted')}
                    data-testid="test-step-detail"
                    data-detail={KNOWN_STEP_DETAILS[s.detail]}
                  >
                    {ti(`f0.test.detail.${KNOWN_STEP_DETAILS[s.detail]}`)}
                  </span>
                ) : (
                  <bdi dir="ltr" className="block break-words text-xs text-ink-muted">
                    {s.detail}
                  </bdi>
                ))
              )}
              {/* [1.10.0] owner item 3: a failed step's plain cause + what to check */}
              {!s.ok && <NetCause cause={s.cause} hints={s.hints} className="mt-1" />}
            </span>
            <span className="num ms-auto shrink-0 text-xs text-ink-subtle" dir="ltr">
              {s.ms} ms
            </span>
          </li>
        );
      })}
    </ol>
  );
}

export function PinOffer({
  sha,
  onPin,
  pinned,
  testIdPrefix = 'http-test',
}: {
  sha: string;
  onPin?: (sha: string) => void;
  pinned: boolean;
  testIdPrefix?: string;
}) {
  const ti = useInfraT();
  return (
    <div className="grid gap-1.5 rounded-lg bg-chip px-3 py-2" data-testid={`${testIdPrefix}-cert`}>
      <span className="text-xs text-ink-muted">{ti('f0.test.fingerprint')}</span>
      <code dir="ltr" className="break-all text-[12px]">
        {sha}
      </code>
      {onPin && (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            onClick={() => onPin(sha)}
            disabled={pinned}
            data-testid={`${testIdPrefix}-pin`}
          >
            {ti('f0.test.pin')}
          </Button>
          <span className="text-xs text-ink-muted">
            {pinned ? ti('f0.test.pinned') : ti('f0.test.pinHint')}
          </span>
        </div>
      )}
    </div>
  );
}

export function HttpApiTestDialog({
  open,
  onClose,
  name,
  profileId,
  credentials,
  deviceId,
  storedSecretsUnused,
  onPin,
}: {
  open: boolean;
  onClose: () => void;
  name: string;
  /** a saved profile (its stored secrets are used; `credentials` merged over it) */
  profileId?: number;
  /** unsaved values (the whole object when there is no profile) */
  credentials?: HttpApiCredentialsInput;
  /** default target: this device */
  deviceId?: number;
  /** stored secrets exist that this test cannot use (node manual data: the client never has them) */
  storedSecretsUnused?: boolean;
  /** "pin this certificate": puts the fingerprint into the form */
  onPin?: (sha: string) => void;
}) {
  const { t } = useTranslation();
  const ti = useInfraT();
  const [targetKind, setTargetKind] = useState<'device' | 'host'>('device');
  const [dev, setDev] = useState<number | null>(deviceId ?? null);
  const [host, setHost] = useState('');
  const [path, setPath] = useState('/');
  const [port, setPort] = useState('');
  const [pinned, setPinned] = useState<string | null>(null);
  // [1.8.1] secrets typed for this test after a 422 secret_required (saved profile only)
  const predicted = usePredictedSecrets(profileId, open, targetKind, credentials);
  const secrets = useTestSecrets(predicted);
  const { clear } = secrets;
  // the request is built by the click (target, path, port, the typed secrets) and passed to `mutate`
  const run = useMutation({
    mutationFn: (req: {
      body: HttpApiTestInput;
      credentials?: Partial<HttpApiCredentialsInput>;
    }) =>
      profileId !== undefined
        ? f0Api.testProfile(profileId, {
            ...req.body,
            ...(req.credentials ? { credentials: req.credentials as HttpApiCredentialsInput } : {}),
          })
        : f0Api.testCredentials({
            ...req.body,
            credentials: credentials ?? {
              auth: 'none',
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
  const pathOk = path.trim().startsWith('/') && !/\s/.test(path.trim());
  const go = (withPort: boolean) => {
    if (!target || p === 'invalid' || !pathOk) return;
    const merged = { ...(credentials ?? {}), ...secrets.entered() };
    run.mutate({
      body: { ...target, path: path.trim(), ...(withPort && p !== null ? { port: p } : {}) },
      ...(profileId !== undefined && Object.keys(merged).length ? { credentials: merged } : {}),
    });
  };
  const gate = secretRequiredFields(run.error) !== null;
  const r: HttpApiTestResult | undefined = run.data;
  const fail = failureOf(run.error);
  const refused = p !== null && p !== 'invalid' && portRefused(run.error);
  const sha = r?.certificate_sha256 ?? fail?.certificate_sha256 ?? null;
  const requested = run.variables?.body.port ?? 443;
  // the port the server reports; a server before IT-X16 does not echo it (it always dials 443)
  const testedPort = r ? (r.port ?? 443) : null;
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={name ? ti('f0.test.title', { name }) : ti('f0.test.titleUnsaved')}
      testId="http-test-dialog"
      footer={
        <>
          <Button
            variant="primary"
            busy={run.isPending}
            disabled={!target || p === 'invalid' || !pathOk}
            onClick={() => go(true)}
            data-testid="http-test-run"
          >
            {t('profiles.runTest')}
          </Button>
          <Button onClick={onClose}>{t('common.close')}</Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="m-0 text-xs text-ink-muted">{ti('f0.test.hint')}</p>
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
              placeholder="10.0.0.5"
              data-testid="http-test-host"
            />
          </Field>
        )}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_9rem]">
          <label className="block min-w-0">
            <span className="mb-1.5 block text-[13.5px] text-ink-muted">{ti('f0.test.path')}</span>
            <Input
              value={path}
              onChange={(e) => setPath(e.target.value)}
              dir="ltr"
              maxLength={512}
              className="font-mono"
              aria-invalid={!pathOk}
              data-testid="http-test-path"
            />
          </label>
          <label className="block min-w-0">
            <span className="mb-1.5 block text-[13.5px] text-ink-muted">{ti('f0.test.port')}</span>
            <Input
              value={port}
              onChange={(e) => setPort(e.target.value)}
              inputMode="numeric"
              dir="ltr"
              placeholder="443"
              maxLength={5}
              aria-invalid={p === 'invalid'}
              aria-describedby="http-test-port-hint"
              data-testid="http-test-port"
            />
            <span
              id="http-test-port-hint"
              className={cx(
                'mt-1.5 block text-xs',
                p === 'invalid' ? 'text-status-down' : 'text-ink-subtle',
              )}
            >
              {p === 'invalid' ? ti('f0.test.portInvalid') : ti('f0.test.portHint')}
            </span>
          </label>
        </div>
        <TestSecretInputs
          secrets={secrets}
          error={run.error}
          targetKind={targetKind}
          prefix="http-test"
        />
        {refused ? (
          <Notice tone="warning" className="grid gap-2 text-[13px]">
            <span data-testid="http-test-port-refused">{ti('f0.test.portUnsupported')}</span>
            <span>
              <Button size="sm" onClick={() => go(false)} busy={run.isPending}>
                {ti('f0.test.runOn443')}
              </Button>
            </span>
          </Notice>
        ) : (
          run.error && !gate && <ErrorBox error={run.error} />
        )}
        {fail?.steps && <TestSteps steps={fail.steps} />}
        {r && (
          <div className="space-y-2" data-testid="http-test-result">
            <p className="m-0 flex flex-wrap items-center gap-2 text-sm font-medium text-status-up">
              <StatusGlyph status="up" size={14} />
              <span>
                {ti('f0.test.ok', { ms: r.ms })} · <bdi dir="ltr">{`${r.host}:${testedPort}`}</bdi>
                {r.http_status !== null && (
                  <>
                    {' · '}
                    <bdi dir="ltr">HTTP {r.http_status}</bdi>
                  </>
                )}
              </span>
            </p>
            {testedPort !== requested && (
              <Notice tone="warning" className="text-[13px]">
                <span data-testid="http-test-port-mismatch">
                  {ti('f0.test.portIgnored', { port: testedPort })}
                </span>
              </Notice>
            )}
            <TestSteps steps={r.steps} />
          </div>
        )}
        {sha && (
          <PinOffer
            sha={sha}
            pinned={pinned === sha}
            onPin={
              onPin
                ? (s) => {
                    onPin(s);
                    setPinned(s);
                  }
                : undefined
            }
          />
        )}
      </div>
    </Modal>
  );
}
