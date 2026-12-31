// [1.11 stage E] The `ipmi` connection test (api.md § [1.11 stage E] `POST
// /api/connection-profiles[/{id}]/test`, kind `ipmi`): target, optional port (empty = the
// credential's, 623 by default), one read (`mc info`) reported as the step `auth`, and the BMC's IPMI
// version and firmware. A test stores nothing.
import { useEffect, useId, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  ipmiCredApi,
  type IpmiCredentialsInput,
  type IpmiTestInput,
  type IpmiTestResult,
} from '../../../api/infraIpmi';
import type { HttpTestStep } from '../../../api/infra';
import { isApiError } from '../../../api/client';
import { useInfraT } from '../../../i18n/infra';
import { DevicePicker } from '../../Dependency';
import { ModeRadios } from '../../CredentialModePicker';
import { StatusGlyph } from '../../Status';
import { testTarget } from '../../profiles/ProfileTestDialog';
import { Button, ErrorBox, Field, Input, Modal, Notice } from '../../ui';
import { TestSteps } from './HttpApiTestDialog';
import { parsePort } from './httpApiForm';

function failedSteps(err: unknown): HttpTestStep[] | null {
  if (!isApiError(err) || err.code !== 'ipmi_error') return null;
  const d = (err.details as { steps?: HttpTestStep[] }[] | null | undefined)?.[0];
  return d?.steps ?? null;
}

export function IpmiTestDialog({
  open,
  onClose,
  name,
  profileId,
  credentials,
  deviceId,
  storedSecretsUnused,
}: {
  open: boolean;
  onClose: () => void;
  name: string;
  profileId?: number;
  credentials?: IpmiCredentialsInput;
  deviceId?: number;
  storedSecretsUnused?: boolean;
}) {
  const { t } = useTranslation();
  const ti = useInfraT();
  const [targetKind, setTargetKind] = useState<'device' | 'host'>('device');
  const [dev, setDev] = useState<number | null>(deviceId ?? null);
  const [host, setHost] = useState('');
  const [port, setPort] = useState('');
  const portId = useId(); // [1.11 F] the port field's (i)
  const run = useMutation({
    mutationFn: (body: IpmiTestInput) =>
      profileId !== undefined
        ? ipmiCredApi.testProfile(profileId, {
            ...body,
            ...(credentials ? { credentials } : {}),
          })
        : ipmiCredApi.testCredentials({ ...body, credentials: credentials ?? {} }),
  });
  const { reset } = run;
  useEffect(() => {
    if (!open) return;
    reset();
    setDev(deviceId ?? null);
    setTargetKind('device');
  }, [open, reset, deviceId]);
  useEffect(() => reset(), [targetKind, dev, reset]);
  const target = testTarget(targetKind, dev, host);
  const p = parsePort(port);
  const r: IpmiTestResult | undefined = run.data;
  const steps = failedSteps(run.error);
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={name ? ti('f0.test.title', { name }) : ti('f0.test.titleUnsaved')}
      testId="ipmi-test-dialog"
      footer={
        <>
          <Button
            variant="primary"
            busy={run.isPending}
            disabled={!target || p === 'invalid'}
            onClick={() =>
              target &&
              p !== 'invalid' &&
              run.mutate({ ...target, ...(p !== null ? { port: p } : {}) })
            }
            data-testid="ipmi-test-run"
          >
            {t('profiles.runTest')}
          </Button>
          <Button onClick={onClose}>{t('common.close')}</Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="m-0 text-xs text-ink-muted">{ti('e.ipmi.testHint')}</p>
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
              data-testid="ipmi-test-host"
            />
          </Field>
        )}
        <Field
          label={ti('e.ipmi.port')}
          hint={ti('e.ipmi.portHint')}
          help={{ key: 'help.ipmi.port', fieldId: portId }}
        >
          <Input
            id={portId}
            value={port}
            onChange={(e) => setPort(e.target.value)}
            inputMode="numeric"
            dir="ltr"
            placeholder="623"
            maxLength={5}
            aria-invalid={p === 'invalid'}
            className="max-w-[9rem]"
            data-testid="ipmi-test-port"
          />
        </Field>
        {run.error && <ErrorBox error={run.error} />}
        {steps && <TestSteps steps={steps} testId="ipmi-test-steps" />}
        {r && (
          <div className="space-y-2" data-testid="ipmi-test-result">
            <p className="m-0 flex flex-wrap items-center gap-2 text-sm font-medium text-status-up">
              <StatusGlyph status="up" size={14} />
              <span>
                {ti('f0.test.ok', { ms: r.ms })} · <bdi dir="ltr">{`${r.host}:${r.port}`}</bdi>
              </span>
            </p>
            <TestSteps steps={r.steps} testId="ipmi-test-steps" />
          </div>
        )}
      </div>
    </Modal>
  );
}
