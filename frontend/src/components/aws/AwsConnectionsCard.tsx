import { useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { endpoints3b, qk3b } from '../../api/endpoints3b';
import { endpoints4, qk4 } from '../../api/endpoints4';
import type { AwsAccess, AwsConnection, AwsTestResult } from '../../api/types';
import { formatDateTime } from '../../lib/format';
import { cardAnchor } from '../../lib/settingsIndex';
import { EditIcon, PlusIcon, TrashIcon } from '../icons';
import { ColumnsMenu, DataTable, labelOf, useDataTable, type DataColumn } from '../kitTable';
import {
  Button,
  Card,
  ConfirmDialog,
  cx,
  Empty,
  ErrorBox,
  ICON_BUTTON,
  Loading,
  Modal,
  TAG,
  TAG_TONE,
} from '../ui';
import { AwsConnectionForm, AwsTestResultView } from './AwsConnectionForm';

function DefaultBadge() {
  const { t } = useTranslation();
  return (
    <span className={cx(TAG, TAG_TONE.accent)} data-testid="default-badge">
      {t('aws.connections.defaultBadge')}
    </span>
  );
}

/** Why *Delete* is not possible right now (null: it is). */
function deleteBlock(c: AwsConnection, count: number, t: TFunction): string | null {
  if (c.used_by.length > 0)
    return t('aws.connections.deleteUsed', {
      list: c.used_by
        .map((u) => t(`aws.connections.consumer.${u.kind}`, { defaultValue: u.name }))
        .join(', '),
    });
  if (c.is_default && count > 1) return t('aws.connections.deleteDefault');
  return null;
}

/**
 * *Set as default*: while the assistant is ON and uses "the default connection" (`connection_id:
 * null`), the new default is tested first (with the assistant's hop) and changed only after a
 * successful Test — the configure-first rule (coordinator decision for 4-0a).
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
  const done = (list: AwsConnection[]) => {
    qc.setQueryData(qk4.connections, list);
    void qc.invalidateQueries({ queryKey: qk3b.settings });
    onClose();
  };
  const run = useMutation({
    mutationFn: async () => {
      if (!implicitAccess) return endpoints4.setDefault(c.id);
      setResult(null);
      const r = await endpoints4.test({
        connection_id: c.id,
        connection: null,
        access: implicitAccess.mode === 'direct' ? null : implicitAccess,
      });
      setResult(r);
      if (!r.ok || !r.test_id) return null;
      return endpoints4.setDefault(c.id, r.test_id);
    },
    onSuccess: (list) => {
      if (list) done(list);
    },
  });
  return (
    <Modal
      open
      title={t('aws.connections.setDefaultTitle', { name: c.name })}
      onClose={onClose}
      wide={!!result}
      testId="set-default-dialog"
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant="primary"
            busy={run.isPending}
            onClick={() => run.mutate()}
            data-testid="set-default-confirm"
          >
            {implicitAccess
              ? t('aws.connections.testAndSetDefault')
              : t('aws.connections.setDefault')}
          </Button>
        </>
      }
    >
      <div className="space-y-3 text-[14.5px]">
        <p className="m-0">
          {implicitAccess
            ? t('aws.connections.setDefaultImplicit', { name: c.name })
            : t('aws.connections.setDefaultPlain', { name: c.name })}
        </p>
        <ErrorBox error={run.error} />
        {result && <AwsTestResultView r={result} />}
      </div>
    </Modal>
  );
}

function LastTest({ c }: { c: AwsConnection }) {
  const { t } = useTranslation();
  if (!c.last_test)
    return (
      <span className="text-ink-subtle" data-testid="last-test">
        {t('aws.connections.never')}
      </span>
    );
  return c.last_test.ok ? (
    <span className="text-status-up" data-testid="last-test">
      {t('aws.connections.lastOk', { time: formatDateTime(c.last_test.at) })}
    </span>
  ) : (
    <span className="text-status-down" data-testid="last-test">
      {t('aws.connections.lastFail', {
        code: c.last_test.error_code ?? '',
        time: formatDateTime(c.last_test.at),
      })}
    </span>
  );
}

function UsedBy({ c, block }: { c: AwsConnection; block: string | null }) {
  const { t } = useTranslation();
  const chain = c.chains.find((x) => x.consumer === 'assistant');
  return (
    <>
      {c.used_by.length === 0 ? (
        <span className="text-ink-subtle">{t('aws.connections.unused')}</span>
      ) : (
        c.used_by.map((u) => (
          <span key={`${u.kind}-${u.id ?? ''}`} className="block">
            {t(`aws.connections.consumer.${u.kind}`, { defaultValue: u.name })} ·{' '}
            {t(`aws.connections.accessShort.${u.access_mode}`)}
            {chain && (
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
      {block && (
        <span
          id={`aws-delete-reason-${c.id}`}
          className="mt-1 block text-xs text-ink-muted"
          data-testid="delete-reason"
        >
          {block}
        </span>
      )}
    </>
  );
}

/**
 * [4] Settings → AWS: the shared AWS connections (architecture § 15.1.10) — name, *Default*,
 * authentication, account and ARN of the last test, last test, used by; *Add connection*,
 * *Edit*, *Set as default*, *Delete* (disabled with the reason while used). The shared table
 * (one card per connection when it does not fit); the editor opens as a card under it, and
 * closing it returns the focus to the button that opened it.
 */
export function AwsConnectionsCard({ assistantOn }: { assistantOn: boolean }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: qk4.connections, queryFn: endpoints4.connections });
  // the assistant's access decides whether a new default must be tested first
  const asst = useQuery({ queryKey: qk3b.settings, queryFn: endpoints3b.settings });
  const [editing, setEditing] = useState<number | 'new' | null>(null);
  const [defaulting, setDefaulting] = useState<AwsConnection | null>(null);
  const [deleting, setDeleting] = useState<AwsConnection | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const addRef = useRef<HTMLButtonElement>(null);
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
  const open = (id: number | 'new') => {
    opener.current = document.activeElement as HTMLElement | null;
    setEditing(id);
  };
  const close = () => {
    setEditing(null);
    // focus return: the Edit / Add button the editor was opened from (or Add when it is gone)
    const back = opener.current;
    window.setTimeout(() => {
      if (back && document.contains(back)) back.focus();
      else addRef.current?.focus();
    }, 0);
  };

  const cols: DataColumn<AwsConnection>[] = [
    {
      id: 'name',
      label: t('aws.connections.col.name'),
      minWidth: 180,
      wrap: true,
      cell: (c) => (
        <span className="block" data-connection-name={c.name}>
          <span className="flex flex-wrap items-center gap-1.5">
            <bdi className="font-medium">{c.name}</bdi>
            {c.is_default && <DefaultBadge />}
          </span>
          {c.warnings.length > 0 && (
            <ul className="m-0 mt-1 list-none space-y-0.5 p-0 text-xs text-status-warning">
              {c.warnings.map((w) => (
                <li key={w} data-warning={w}>
                  {t(`aws.warning.${w}`, { defaultValue: w })}
                </li>
              ))}
            </ul>
          )}
        </span>
      ),
    },
    {
      id: 'auth',
      label: t('aws.connections.col.auth'),
      minWidth: 150,
      wrap: true,
      cell: (c) => (
        <>
          <span className="block">{t(`aws.auth.${c.auth_mode}`)}</span>
          <bdi dir="ltr" className="text-xs text-ink-muted">
            {c.region}
          </bdi>
        </>
      ),
    },
    {
      id: 'identity',
      label: t('aws.connections.col.identity'),
      minWidth: 200,
      wrap: true,
      cell: (c) =>
        c.last_test?.account ? (
          <>
            <bdi dir="ltr" className="block font-mono text-xs">
              {c.last_test.account}
            </bdi>
            <bdi dir="ltr" className="block break-all font-mono text-[11px] text-ink-muted">
              {c.last_test.arn}
            </bdi>
          </>
        ) : (
          <span className="text-ink-subtle">—</span>
        ),
    },
    {
      id: 'lastTest',
      label: t('aws.connections.col.lastTest'),
      minWidth: 140,
      wrap: true,
      className: 'text-[13px]',
      cell: (c) => <LastTest c={c} />,
    },
    {
      id: 'usedBy',
      label: t('aws.connections.col.usedBy'),
      minWidth: 170,
      wrap: true,
      className: 'text-[13px]',
      cell: (c) => <UsedBy c={c} block={deleteBlock(c, list.length, t)} />,
    },
    {
      id: 'actions',
      label: t('aws.connections.col.actions'),
      pin: 'end',
      fixed: true,
      width: 210,
      cell: (c) => {
        const block = deleteBlock(c, list.length, t);
        return (
          <div className="flex items-center justify-end gap-1">
            {!c.is_default && (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setDefaulting(c)}
                aria-label={t('aws.connections.setDefaultOne', { name: c.name })}
                data-testid="aws-set-default"
              >
                {t('aws.connections.setDefault')}
              </Button>
            )}
            <Button
              size="sm"
              variant="ghost"
              className={ICON_BUTTON.sm}
              onClick={() => open(c.id)}
              aria-label={t('aws.connections.editOne', { name: c.name })}
              title={t('common.edit')}
              data-testid="aws-edit"
            >
              <EditIcon size={14} />
            </Button>
            <Button
              size="sm"
              variant="ghost"
              className={ICON_BUTTON.sm}
              disabled={!!block}
              title={block ?? t('common.delete')}
              aria-label={t('aws.connections.deleteOne', { name: c.name })}
              aria-describedby={block ? `aws-delete-reason-${c.id}` : undefined}
              onClick={() => setDeleting(c)}
              data-testid="aws-delete"
            >
              <TrashIcon size={14} />
            </Button>
          </div>
        );
      },
    },
  ];
  const layout = useDataTable('aws-connections', cols);

  return (
    <div className="space-y-6">
      <Card
        title={t('aws.connections.title')}
        anchor={cardAnchor('awsConnections')}
        actions={
          <>
            {list.length > 0 && <ColumnsMenu layout={layout} labelOf={(id) => labelOf(cols, id)} />}
            <Button
              ref={addRef}
              size="sm"
              variant="primary"
              onClick={() => open('new')}
              data-testid="aws-add"
            >
              <PlusIcon size={14} /> {t('aws.connections.add')}
            </Button>
          </>
        }
      >
        <p className="m-0 mb-4 text-[13.5px] text-ink-muted">{t('aws.tabIntro')}</p>
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error} />
        {q.data && list.length === 0 && <Empty>{t('aws.connections.empty')}</Empty>}
        {list.length > 0 && (
          // the shared table; one card per connection when the columns do not fit (390 px)
          <div className="-mx-[22px]">
            <DataTable
              layout={layout}
              columns={layout.columns}
              rows={list}
              rowKey={(c) => c.id}
              rowProps={(c) => ({
                'data-connection': c.name,
                'data-default': String(c.is_default),
                className: editing === c.id ? '[&>td]:bg-accent-soft' : undefined,
              })}
              testId="aws-connections-table"
              cardsWhenNarrow
            />
          </div>
        )}
      </Card>
      {editing !== null && (editing === 'new' || current) && (
        <AwsConnectionForm
          key={editing}
          connection={current}
          connections={list}
          assistantOn={assistantOn}
          onClose={close}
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
        title={deleting ? t('aws.connections.deleteTitle', { name: deleting.name }) : ''}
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
