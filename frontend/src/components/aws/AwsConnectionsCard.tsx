import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { endpoints3b, qk3b } from '../../api/endpoints3b';
import { isApiError } from '../../api/client';
import { endpoints4, qk4 } from '../../api/endpoints4';
import type { AwsAccess, AwsConnection, AwsTestResult } from '../../api/types';
import { reentryFromError, type ConnReentry } from '../../lib/assistant';
import { formatDateTime } from '../../lib/format';
import { cardAnchor } from '../../lib/settingsIndex';
import { CheckIcon, PlusIcon, XIcon } from '../icons';
import {
  Button,
  Card,
  ConfirmDialog,
  cx,
  Empty,
  ErrorBox,
  Loading,
  Modal,
  Notice,
  Table,
  TAG,
  TAG_TONE,
  td,
  th,
  TR_SELECTED,
} from '../ui';
import { AwsConnectionForm, AwsTestResultView } from './AwsConnectionForm';
import {
  EMPTY_REENTRY,
  ReentryFields,
  reentryBlocked,
  reentryBody,
  type ReentryValues,
  withoutKey,
} from './ReentryFields';

function DefaultBadge() {
  const { t } = useTranslation();
  return (
    <span className={cx(TAG, TAG_TONE.accent, 'ms-1.5')} data-testid="default-badge">
      {t('aws.connections.defaultBadge')}
    </span>
  );
}

/** Why *Delete* is not possible right now (null: it is). */
function deleteBlock(c: AwsConnection, count: number, t: TFunction): string | null {
  if (c.used_by.length > 0)
    return t('aws.connections.deleteUsed', {
      list: c.used_by
        .map((u) => t(`aws.connections.consumer.${u.kind}`, { defaultValue: u.name, name: u.name }))
        .join(', '),
    });
  if (c.is_default && count > 1) return t('aws.connections.deleteDefault');
  return null;
}

/** `422 test_required` with `reason: "implicit_default"` (the default switch needs a Test). */
function implicitDefaultError(e: unknown): boolean {
  return (
    isApiError(e) &&
    e.code === 'test_required' &&
    (e.details ?? []).some((d) => (d as { reason?: unknown }).reason === 'implicit_default')
  );
}

/**
 * *Set as default*: while the assistant is ON and uses "the default connection" (`connection_id:
 * null`), the new default is tested first (with the assistant's hop) and changed only after a
 * successful Test — the configure-first rule (coordinator decision for 4-0a). The server's
 * `422 test_required` (`reason: "implicit_default"`) switches the dialog to that mode as well.
 * [1.10.0] When the assistant has endpoint overrides, the new default's stored secret / session
 * token is entered again (`422 credentials_required_for_endpoint_change`; never stored).
 */
function SetDefaultDialog({
  c,
  implicitAccess,
  onClose,
}: {
  c: AwsConnection;
  /** the access of an ON consumer that uses the default implicitly; null when there is none */
  implicitAccess: AwsAccess | null;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [result, setResult] = useState<AwsTestResult | null>(null);
  // the server said a Test is needed although the page did not know (e.g. turned on meanwhile)
  const [serverNeedsTest, setServerNeedsTest] = useState(false);
  const [needed, setNeeded] = useState<ConnReentry[]>([]);
  const [confirm, setConfirm] = useState<ReentryValues>(EMPTY_REENTRY);
  const testFirst = !!implicitAccess || serverNeedsTest;
  const access = implicitAccess ?? { mode: 'direct' as const, role_arn: null, external_id: null };
  const done = (list: AwsConnection[]) => {
    qc.setQueryData(qk4.connections, list);
    void qc.invalidateQueries({ queryKey: qk3b.settings });
    onClose();
  };
  const run = useMutation({
    mutationFn: async () => {
      const body = reentryBody(needed, confirm);
      if (!testFirst) return endpoints4.setDefault(c.id, null, body);
      setResult(null);
      const r = await endpoints4.test({
        connection_id: c.id,
        connection: null,
        access: access.mode === 'direct' ? null : access,
      });
      setResult(r);
      if (!r.ok || !r.test_id) return null;
      return endpoints4.setDefault(c.id, r.test_id, body);
    },
    onSuccess: (list) => {
      if (list) done(list);
    },
    onError: (e) => {
      if (implicitDefaultError(e)) setServerNeedsTest(true);
      const n = reentryFromError(e);
      if (n) setNeeded(n);
    },
    // [1.10.0] the certificate's private key is kept only until the request is sent
    onSettled: () => setConfirm(withoutKey),
  });
  const quiet = implicitDefaultError(run.error) || !!reentryFromError(run.error);
  return (
    <Modal
      open
      title={t('aws.connections.setDefaultTitle', { name: c.name })}
      onClose={onClose}
      testId="set-default-dialog"
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant="primary"
            busy={run.isPending}
            disabled={reentryBlocked(needed, confirm, c.certificate_key_source)}
            onClick={() => run.mutate()}
            data-testid="set-default-confirm"
          >
            {testFirst
              ? t('aws.connections.testAndSetDefault')
              : needed.length > 0
                ? t('aws.connections.retry')
                : t('aws.connections.setDefault')}
          </Button>
        </>
      }
    >
      <div className="space-y-3 text-sm">
        <p>
          {testFirst
            ? t('aws.connections.setDefaultImplicit', { name: c.name })
            : t('aws.connections.setDefaultPlain', { name: c.name })}
        </p>
        {implicitDefaultError(run.error) && (
          <Notice tone="warning" className="text-[13.5px]">
            <span data-testid="implicit-default">
              {t('aws.connections.implicitDefaultRequired', { name: c.name })}
            </span>
          </Notice>
        )}
        <ReentryFields
          needed={needed}
          values={confirm}
          onChange={setConfirm}
          connectionName={c.name}
          keySource={c.certificate_key_source}
        />
        <ErrorBox error={quiet ? null : run.error} />
        {result && <AwsTestResultView r={result} />}
      </div>
    </Modal>
  );
}

/**
 * [4] Settings → AWS: the shared AWS connections (architecture § 15.1.10) — name, *Default*,
 * authentication, account and ARN of the last test, last test, used by; *Add connection*,
 * *Edit*, *Set as default*, *Delete* (disabled with the reason while used). The editor opens
 * inline under the table.
 */
export function AwsConnectionsCard({
  assistantOn,
  flowLogsOn = false,
}: {
  assistantOn: boolean;
  /** [1.10.0] `aws_flow_logs` ON (endpoint overrides of s3 / logs / ec2) */
  flowLogsOn?: boolean;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: qk4.connections, queryFn: endpoints4.connections });
  // the assistant's access decides whether a new default must be tested first
  const asst = useQuery({
    queryKey: qk3b.settings,
    queryFn: endpoints3b.settings,
    enabled: assistantOn,
  });
  const [editing, setEditing] = useState<number | 'new' | null>(null);
  const [defaulting, setDefaulting] = useState<AwsConnection | null>(null);
  const [deleting, setDeleting] = useState<AwsConnection | null>(null);
  const del = useMutation({
    mutationFn: (id: number) => endpoints4.deleteConnection(id),
    onSuccess: (_r, id) => {
      setDeleting(null);
      if (editing === id) setEditing(null);
      void qc.invalidateQueries({ queryKey: qk4.connections });
    },
  });
  const list = q.data ?? [];
  const current = typeof editing === 'number' ? (list.find((c) => c.id === editing) ?? null) : null;
  const implicitAccess =
    assistantOn && asst.data && asst.data.connection_id === null ? asst.data.access : null;

  return (
    <div className="space-y-4">
      <Card
        title={t('aws.connections.title')}
        anchor={cardAnchor('awsConnections')}
        actions={
          <Button
            size="sm"
            variant="primary"
            onClick={() => setEditing('new')}
            data-testid="aws-add"
          >
            <PlusIcon size={12} /> {t('aws.connections.add')}
          </Button>
        }
        bodyClassName="p-0"
      >
        <p className="px-[22px] pb-2 text-xs text-ink-muted">{t('aws.tabIntro')}</p>
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error} className="m-4" />
        {q.data && list.length === 0 && <Empty>{t('aws.connections.empty')}</Empty>}
        {list.length > 0 && (
          <Table>
            <thead>
              <tr>
                <th className={th}>{t('aws.connections.col.name')}</th>
                <th className={th}>{t('aws.connections.col.auth')}</th>
                <th className={th}>{t('aws.connections.col.identity')}</th>
                <th className={th}>{t('aws.connections.col.lastTest')}</th>
                <th className={th}>{t('aws.connections.col.usedBy')}</th>
                <th className={th} />
              </tr>
            </thead>
            <tbody>
              {list.map((c) => {
                const block = deleteBlock(c, list.length, t);
                const chain = c.chains.find((x) => x.consumer === 'assistant');
                return (
                  <tr
                    key={c.id}
                    data-connection={c.name}
                    data-default={c.is_default}
                    className={cx(editing === c.id && TR_SELECTED)}
                  >
                    <td className={td}>
                      <span className="font-medium">{c.name}</span>
                      {c.is_default && <DefaultBadge />}
                      {c.warnings.length > 0 && (
                        <ul className="mt-0.5 space-y-0.5 text-[11px] text-status-warning">
                          {c.warnings.map((w) => (
                            <li key={w} data-warning={w}>
                              {t(`aws.warning.${w}`, { defaultValue: w })}
                            </li>
                          ))}
                        </ul>
                      )}
                    </td>
                    <td className={td}>
                      <span className="block">{t(`aws.auth.${c.auth_mode}`)}</span>
                      <span className="text-xs text-ink-muted" dir="ltr">
                        {c.region}
                      </span>
                    </td>
                    <td className={cx(td, 'max-w-[22rem]')}>
                      {c.last_test?.account ? (
                        <>
                          <span className="block font-mono text-xs" dir="ltr">
                            {c.last_test.account}
                          </span>
                          <span
                            className="block break-all text-start font-mono text-[11px] text-ink-muted"
                            dir="ltr"
                          >
                            {c.last_test.arn}
                          </span>
                        </>
                      ) : (
                        <span className="text-ink-subtle">—</span>
                      )}
                    </td>
                    <td className={cx(td, 'text-xs')} data-testid="last-test">
                      {!c.last_test ? (
                        <span className="text-ink-subtle">{t('aws.connections.never')}</span>
                      ) : c.last_test.ok ? (
                        <span className="inline-flex items-start gap-1 text-status-up">
                          <CheckIcon size={12} className="mt-0.5 shrink-0" />
                          {t('aws.connections.lastOk', { time: formatDateTime(c.last_test.at) })}
                        </span>
                      ) : (
                        <span className="inline-flex items-start gap-1 text-status-down">
                          <XIcon size={12} className="mt-0.5 shrink-0" />
                          {t('aws.connections.lastFail', {
                            code: c.last_test.error_code ?? '',
                            time: formatDateTime(c.last_test.at),
                          })}
                        </span>
                      )}
                    </td>
                    <td className={cx(td, 'text-xs')}>
                      {c.used_by.length === 0 ? (
                        <span className="text-ink-subtle">—</span>
                      ) : (
                        c.used_by.map((u) => (
                          <span key={`${u.kind}-${u.id ?? ''}`} className="block">
                            {t(`aws.connections.consumer.${u.kind}`, {
                              defaultValue: u.name,
                              name: u.name,
                            })}{' '}
                            · {t(`aws.connections.accessShort.${u.access_mode}`)}
                            {chain && u.kind === 'assistant' && (
                              <span
                                className={cx(
                                  'ms-1',
                                  chain.state === 'ok' && 'text-status-up',
                                  chain.state === 'error' && 'text-status-down',
                                  chain.state === 'idle' && 'text-ink-subtle',
                                )}
                              >
                                ({t(`aws.connections.chainState.${chain.state}`)})
                              </span>
                            )}
                          </span>
                        ))
                      )}
                    </td>
                    <td className={cx(td, 'text-end')}>
                      <div className="flex justify-end gap-1 whitespace-nowrap">
                        <Button size="sm" onClick={() => setEditing(c.id)} data-testid="aws-edit">
                          {t('common.edit')}
                        </Button>
                        {!c.is_default && (
                          <Button
                            size="sm"
                            onClick={() => setDefaulting(c)}
                            data-testid="aws-set-default"
                          >
                            {t('aws.connections.setDefault')}
                          </Button>
                        )}
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={!!block}
                          title={block ?? undefined}
                          onClick={() => setDeleting(c)}
                          data-testid="aws-delete"
                        >
                          {t('common.delete')}
                        </Button>
                      </div>
                      {block && (
                        <p
                          className="mt-1 max-w-[16rem] text-start text-[11px] text-ink-muted ms-auto"
                          data-testid="delete-reason"
                        >
                          {block}
                        </p>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
        )}
      </Card>
      {editing !== null && (editing === 'new' || current) && (
        <AwsConnectionForm
          key={editing}
          connection={current}
          connections={list}
          assistantOn={assistantOn}
          flowLogsOn={flowLogsOn}
          onClose={() => setEditing(null)}
          onCreated={(c) => {
            qc.setQueryData<AwsConnection[]>(qk4.connections, (old) => [
              ...(old ?? []).filter((x) => x.id !== c.id),
              c,
            ]);
            setEditing(c.id);
          }}
        />
      )}
      {defaulting && (
        <SetDefaultDialog
          c={defaulting}
          implicitAccess={implicitAccess}
          onClose={() => setDefaulting(null)}
        />
      )}
      <ConfirmDialog
        open={!!deleting}
        title={t('common.delete')}
        message={deleting ? t('aws.connections.deleteConfirm', { name: deleting.name }) : ''}
        onConfirm={() => deleting && del.mutate(deleting.id)}
        onClose={() => {
          setDeleting(null);
          del.reset();
        }}
        busy={del.isPending}
        error={del.error}
      />
    </div>
  );
}
