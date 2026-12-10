// [1.10] Create / edit one account of the AWS inventory: Account ID, name, connection + access
// (AwsAccessBlock, with a write-only ExternalId), regions or *All enabled regions*, enabled.
// 422 details are shown at their fields; a duplicate account (409 conflict) at the Account ID.
// *Test* (POST /api/cloud/test) runs the values in the form: a saved account sends its row id plus
// the PATCH body of the unsaved changes, a new one the full account.
import { useState, type FormEvent, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import { endpoints4, qk4 } from '../../api/endpoints4';
import { endpointsAwsInventory, qkAwsInventory } from '../../api/endpointsAwsInventory';
import type { CloudAccount, CloudTestRequest, CloudTestResult } from '../../api/typesAwsInventory';
import {
  accountErrors,
  accountFormFrom,
  accountInput,
  fieldErrors,
  type AccountForm,
} from '../../lib/awsInventory';
import { useToast } from '../toast';
import {
  Button,
  Checkbox,
  ErrorBox,
  Field,
  Input,
  Modal,
  Switch,
  Textarea,
  TAG,
  TAG_TONE,
  cx,
} from '../ui';
import { AwsAccessBlock, type AccessValue } from './AwsAccessBlock';
import { AwsInventoryTestView, LastTestSummary, TestError } from './AwsInventoryTest';
import { useHelpFieldId } from '../HelpTip';

function ErrText({ children, field }: { children: ReactNode; field: string }) {
  return (
    <span className="text-status-down" data-error={field}>
      {children}
    </span>
  );
}

/** The write-only ExternalId: typed → replaced; empty → kept; *Clear* → removed. */
function ExternalIdWriteOnly({
  value,
  isSet,
  clear,
  err,
  onValue,
  onClear,
}: {
  value: string;
  isSet: boolean;
  clear: boolean;
  err?: ReactNode;
  onValue: (v: string) => void;
  onClear: (v: boolean) => void;
}) {
  const { t } = useTranslation();
  const fieldId = useHelpFieldId();
  const gen = useMutation({
    mutationFn: endpoints4.externalId,
    onSuccess: (r) => {
      onClear(false);
      onValue(r.external_id);
    },
  });
  return (
    <div className="min-w-0 space-y-1.5" data-testid="inv-external-id-block">
      <Field
        label={
          <>
            {t('aws.access.externalId')}
            {isSet && (
              <span
                className={cx(TAG, clear ? TAG_TONE.warning : TAG_TONE.up, 'ms-2')}
                data-testid="inv-external-id-set"
              >
                {clear
                  ? t('awsInventory.form.externalIdCleared')
                  : t('awsInventory.form.externalIdSet')}
              </span>
            )}
          </>
        }
        help={{ key: 'help.awsInventory.externalId', fieldId }}
        hint={
          err ??
          (isSet ? t('awsInventory.form.externalIdKeep') : t('awsInventory.form.externalIdHint'))
        }
      >
        <div className="flex gap-2">
          <Input
            id={fieldId}
            value={value}
            onChange={(e) => onValue(e.target.value)}
            disabled={clear}
            placeholder={isSet ? t('secret.stored') : ''}
            dir="ltr"
            autoComplete="off"
            spellCheck={false}
            className="font-mono"
            aria-invalid={!!err}
            data-testid="inv-external-id"
          />
          <Button
            size="sm"
            onClick={() => gen.mutate()}
            busy={gen.isPending}
            disabled={clear}
            data-testid="inv-external-id-generate"
          >
            {t('aws.access.generate')}
          </Button>
        </div>
      </Field>
      {isSet && (
        <Checkbox
          label={t('awsInventory.form.externalIdClear')}
          help="help.awsInventory.externalIdClear"
          checked={clear}
          onChange={(v) => {
            onClear(v);
            if (v) onValue('');
          }}
        />
      )}
      <ErrorBox error={gen.error} />
    </div>
  );
}

export function AwsInventoryAccountForm({
  account: a,
  onClose,
  onSaved,
}: {
  account: CloudAccount | null;
  onClose: () => void;
  onSaved: (a: CloudAccount) => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const conns = useQuery({ queryKey: qk4.connections, queryFn: endpoints4.connections });
  const def = conns.data?.find((c) => c.is_default) ?? null;
  const [f, setF] = useState<AccountForm>(() => accountFormFrom(a));
  const [touched, setTouched] = useState(false);
  const set = <K extends keyof AccountForm>(k: K, v: AccountForm[K]) =>
    setF((x) => ({ ...x, [k]: v }));
  const selectedConn = f.connection_id
    ? (conns.data?.find((c) => String(c.id) === f.connection_id) ?? null)
    : def;
  const errs = accountErrors(f, selectedConn?.auth_mode ?? null);
  const invalid = Object.keys(errs).length > 0;
  const access: AccessValue = {
    connection_id: f.connection_id,
    mode: f.mode,
    role_arn: f.role_arn,
    external_id: f.external_id,
  };

  const save = useMutation({
    mutationFn: () => {
      const body = accountInput(f, a);
      return a
        ? endpointsAwsInventory.updateAccount(a.id, body)
        : endpointsAwsInventory.createAccount(body);
    },
    onSuccess: (r) => {
      toast.push('success', t('common.saved'));
      void qc.invalidateQueries({ queryKey: qkAwsInventory.accounts });
      void qc.invalidateQueries({ queryKey: qkAwsInventory.status });
      onSaved(r);
    },
  });
  const [result, setResult] = useState<CloudTestResult | null>(null);
  const test = useMutation({
    mutationFn: () => {
      // the account fields only (as PATCH): the device link is not part of a Test
      const account = accountInput(f, a);
      delete account.device_id;
      const body: CloudTestRequest = a ? { account_id: a.id, account } : { account };
      return endpointsAwsInventory.test(body);
    },
    onMutate: () => setResult(null),
    onSuccess: (r) => {
      setResult(r);
      if (a) void qc.invalidateQueries({ queryKey: qkAwsInventory.accounts });
    },
  });
  const server =
    isApiError(save.error) && save.error.code === 'validation_error'
      ? fieldErrors(save.error.details)
      : {};
  const duplicate = isApiError(save.error) && save.error.code === 'conflict';
  const handled = duplicate || Object.keys(server).length > 0;
  // a client-side message shows once the user typed something (or tried to save)
  const clientErr = (k: 'account_id' | 'name' | 'regions'): ReactNode => {
    const e = errs[k];
    if (!e) return null;
    if (!touched && !(k === 'regions' ? f.regions : f[k]).trim()) return null;
    return <ErrText field={k}>{t(`awsInventory.err.${e}`)}</ErrText>;
  };
  const serverErr = (k: string): ReactNode =>
    server[k] ? <ErrText field={k}>{server[k]}</ErrText> : null;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTouched(true);
    if (!invalid) save.mutate();
  };

  const accountIdErr =
    serverErr('account_id') ??
    (duplicate ? (
      <ErrText field="account_id">{t('awsInventory.err.duplicate')}</ErrText>
    ) : (
      clientErr('account_id')
    ));
  const accessServerErr = serverErr('role_arn') ?? serverErr('mode') ?? serverErr('access');

  return (
    <Modal
      open
      wide
      title={
        a ? t('awsInventory.form.titleEdit', { name: a.name }) : t('awsInventory.form.titleNew')
      }
      onClose={onClose}
      testId="inv-account-form"
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            onClick={() => {
              setTouched(true);
              if (!invalid) test.mutate();
            }}
            busy={test.isPending}
            data-testid="inv-test"
          >
            {t('awsInventory.test.button')}
          </Button>
          <Button
            type="submit"
            form="inv-account-form"
            variant="primary"
            busy={save.isPending}
            data-testid="inv-save"
          >
            {a ? t('common.save') : t('awsInventory.form.create')}
          </Button>
        </>
      }
    >
      <form id="inv-account-form" onSubmit={submit} className="space-y-4" noValidate>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field
            label={t('awsInventory.form.accountId')}
            help="help.awsInventory.accountId"
            required
            hint={accountIdErr ?? t('awsInventory.form.accountIdHint')}
          >
            <Input
              value={f.account_id}
              onChange={(e) => set('account_id', e.target.value)}
              dir="ltr"
              inputMode="numeric"
              maxLength={12}
              placeholder="123456789012"
              aria-invalid={!!accountIdErr}
              data-testid="inv-account-id"
            />
          </Field>
          <Field
            label={t('awsInventory.form.name')}
            help="help.awsInventory.name"
            required
            hint={serverErr('name') ?? clientErr('name')}
          >
            <Input
              value={f.name}
              onChange={(e) => set('name', e.target.value)}
              maxLength={128}
              aria-invalid={!!(server.name || (touched && errs.name))}
              data-testid="inv-name"
            />
          </Field>
        </div>

        <AwsAccessBlock
          value={access}
          connections={conns.data}
          errors={errs.access ?? {}}
          onChange={(v) =>
            setF((x) => ({
              ...x,
              connection_id: v.connection_id,
              mode: v.mode,
              role_arn: v.role_arn,
            }))
          }
          service={t('awsInventory.form.service')}
          showPolicies={false}
          externalIdSlot={
            <ExternalIdWriteOnly
              value={f.external_id}
              isSet={!!a?.access.external_id_set}
              clear={f.clear_external_id}
              err={
                serverErr('external_id') ??
                (errs.access?.external_id ? (
                  <ErrText field="external_id">{t(`aws.err.${errs.access.external_id}`)}</ErrText>
                ) : undefined)
              }
              onValue={(v) => set('external_id', v)}
              onClear={(v) => set('clear_external_id', v)}
            />
          }
        />
        {accessServerErr && <p className="text-xs">{accessServerErr}</p>}
        {serverErr('connection_id') && <p className="text-xs">{serverErr('connection_id')}</p>}

        <div className="space-y-2">
          <Checkbox
            label={t('awsInventory.form.allRegions')}
            help="help.awsInventory.allRegions"
            checked={f.all_regions}
            onChange={(v) => set('all_regions', v)}
          />
          <Field
            label={t('awsInventory.form.regions')}
            help="help.awsInventory.regions"
            required={!f.all_regions}
            hint={
              serverErr('regions') ??
              serverErr('all_regions') ??
              (f.all_regions ? t('awsInventory.form.allRegionsHint') : clientErr('regions')) ??
              t('awsInventory.form.regionsHint')
            }
          >
            <Textarea
              value={f.regions}
              rows={2}
              onChange={(e) => set('regions', e.target.value)}
              disabled={f.all_regions}
              dir="ltr"
              spellCheck={false}
              placeholder="eu-west-1, us-east-1"
              className="font-mono text-[12px]"
              aria-invalid={!!(server.regions || (!f.all_regions && touched && errs.regions))}
              data-testid="inv-regions"
            />
          </Field>
        </div>

        <div className="flex items-center gap-3">
          <Switch
            checked={f.enabled}
            onChange={(v) => set('enabled', v)}
            label={t('awsInventory.form.enabled')}
            help="help.awsInventory.enabled"
          />
          <span className="text-sm">{t('awsInventory.form.enabled')}</span>
        </div>

        <ErrorBox error={handled ? null : save.error} />
        {a?.last_test && <LastTestSummary lt={a.last_test} />}
        <TestError error={test.error} />
        {result && <AwsInventoryTestView r={result} />}
      </form>
    </Modal>
  );
}
