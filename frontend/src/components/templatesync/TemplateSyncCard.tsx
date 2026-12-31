// [idea-S5] Device page › Sensors: "Keep templates in sync" (admin only). One row per device template
// that has tables (disks, power supplies, fans, ...): OFF by default; turned on from a preview of what
// the sync would do; then rows that appear get their sensors (marked "new" until acknowledged) and rows
// that are gone are paused "No longer present on the device", never deleted. Shown only for a device
// with such a template (otherwise the page is as before).
import { useState } from 'react';
import { Link } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  qkts,
  templateSyncApi,
  type SyncPreview,
  type TemplateSyncItem,
} from '../../api/templateSync';
import { useTranslation } from 'react-i18next';
import { useInfraT } from '../../i18n/infra';
import { formatDateTime, formatRelative } from '../../lib/format';
import { useToast } from '../toast';
import {
  Button,
  Card,
  Checkbox,
  cx,
  ErrorBox,
  Loading,
  Modal,
  ModalActions,
  TAG,
  TAG_TONE,
} from '../ui';

/** [1.11 H7] a parent's preview with no table rows of its own (only included templates have them) */
const ownless = (p: SyncPreview) =>
  !!p.includes?.length &&
  p.present === 0 &&
  p.new.length === 0 &&
  p.missing.length === 0 &&
  p.capped.length === 0;

function PreviewDialog({
  deviceId,
  item,
  onClose,
}: {
  deviceId: number;
  item: TemplateSyncItem;
  onClose: () => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const toast = useToast();
  const [skip, setSkip] = useState<Set<string>>(new Set());
  const pv = useQuery({
    queryKey: ['template-sync-preview', deviceId, item.template_id],
    queryFn: () => templateSyncApi.preview(deviceId, item.template_id),
    retry: false,
  });
  const on = useMutation({
    mutationFn: (p: SyncPreview) =>
      templateSyncApi.set(deviceId, item.template_id, {
        enabled: true,
        ignored: p.new.filter((r) => skip.has(JSON.stringify(r.key))).map((r) => r.key),
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkts.list(deviceId) });
      void qc.invalidateQueries({ queryKey: ['sensors'] });
      toast.push('success', ti('tsync.turnedOn'));
      onClose();
    },
  });
  const p = pv.data;
  return (
    <Modal open onClose={onClose} title={ti('tsync.previewTitle', { name: item.name })}>
      <div className="space-y-3 text-sm" data-testid="tsync-preview">
        <p className="m-0 text-ink-muted">{ti('tsync.previewIntro')}</p>
        {pv.isLoading && <Loading />}
        <ErrorBox error={pv.error} />
        {p && (
          <>
            {/* [1.11 H7] a parent without tables of its own: only its included templates' lines */}
            {!ownless(p) && <p className="m-0">{ti('tsync.present', { count: p.present })}</p>}
            {ownless(p) ? null : p.new.length > 0 ? (
              <div>
                <div className="font-medium">{ti('tsync.willAdd', { count: p.new.length })}</div>
                <ul className="m-0 mt-1 list-none space-y-1 p-0">
                  {p.new.map((r) => {
                    const k = JSON.stringify(r.key);
                    return (
                      <li key={k}>
                        <Checkbox
                          checked={!skip.has(k)}
                          onChange={(v) => {
                            const next = new Set(skip);
                            if (v) next.delete(k);
                            else next.add(k);
                            setSkip(next);
                          }}
                          label={<bdi dir="auto">{r.name}</bdi>}
                        />
                      </li>
                    );
                  })}
                </ul>
                {skip.size > 0 && (
                  <p className="m-0 mt-1 text-xs text-ink-muted">{ti('tsync.skipHint')}</p>
                )}
              </div>
            ) : (
              <p className="m-0 text-ink-muted">{ti('tsync.nothingNew')}</p>
            )}
            {p.capped.length > 0 && (
              <p className="m-0 text-xs text-ink-muted">
                {ti('tsync.capped', { count: p.capped.length })}
              </p>
            )}
            {p.missing.length > 0 && (
              <div>
                <div className="font-medium">
                  {ti('tsync.willPause', { count: p.missing.length })}
                </div>
                <ul className="m-0 mt-1 list-disc ps-5">
                  {p.missing.map((s) => (
                    <li key={s.sensor_id}>
                      <bdi dir="auto">{s.name}</bdi>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {(p.failed_entries.length > 0 || p.partial_entries.length > 0) && (
              <p className="m-0 text-xs text-status-warning">{ti('tsync.partial')}</p>
            )}
            {/* [1.11 H7] a parent: what its sync does in the templates it includes */}
            {!!p.includes?.length && (
              <div data-testid="tsync-includes">
                <div className="font-medium">{ti('tsync.includesTitle')}</div>
                <ul className="m-0 mt-1 list-disc ps-5">
                  {p.includes.map((c) => (
                    <li key={c.template_id} data-include={c.template_id}>
                      <code dir="ltr">{c.template_id}</code>{' '}
                      {c.error
                        ? ti('tsync.includeNotIncluded')
                        : ti('tsync.includeLine', {
                            added: c.new.length,
                            paused: c.missing.length,
                          })}
                      {(c.new ?? []).length > 0 && (
                        <span className="text-ink-muted">
                          {' '}
                          (<bdi dir="auto">{(c.new ?? []).map((r) => r.name).join(', ')}</bdi>)
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {!!p.include_changes?.removed.length && (
              <p className="m-0 text-xs text-status-warning" data-testid="tsync-include-removed">
                {ti('tsync.includeRemoved', {
                  list: p.include_changes.removed.map((x) => x.template_id).join(', '),
                })}
              </p>
            )}
          </>
        )}
        <ErrorBox error={on.error} />
      </div>
      <ModalActions>
        <Button variant="ghost" onClick={onClose}>
          {ti('tsync.cancel')}
        </Button>
        <Button
          variant="primary"
          disabled={!p || on.isPending}
          onClick={() => p && on.mutate(p)}
          data-testid="tsync-turn-on"
        >
          {ti('tsync.turnOn')}
        </Button>
      </ModalActions>
    </Modal>
  );
}

function Row({ deviceId, item }: { deviceId: number; item: TemplateSyncItem }) {
  const ti = useInfraT();
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [previewing, setPreviewing] = useState(false);
  const done = () => {
    void qc.invalidateQueries({ queryKey: qkts.list(deviceId) });
    void qc.invalidateQueries({ queryKey: ['sensors'] });
  };
  const off = useMutation({
    mutationFn: () => templateSyncApi.set(deviceId, item.template_id, { enabled: false }),
    onSuccess: done,
  });
  const run = useMutation({
    mutationFn: () => templateSyncApi.run(deviceId, item.template_id),
    onSuccess: done,
  });
  const ack = useMutation({
    mutationFn: () => templateSyncApi.acknowledge(deviceId, item.template_id),
    onSuccess: done,
  });
  const lr = item.last_result;
  // [1.11 H7] a paused link (e.g. no longer included) is never synced: nothing claims it is
  const paused = !!item.paused || item.included === false;
  return (
    <li className="py-3" data-testid={`tsync-row-${item.template_id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">
          <bdi dir="auto">{item.name}</bdi>
        </span>
        {paused ? (
          <span className={cx(TAG, TAG_TONE.warning)} data-testid="tsync-paused">
            {item.included === false ? t('links.tab.notIncluded') : t('links.disc.linkPaused')}
          </span>
        ) : (
          <span className={cx(TAG, item.enabled ? TAG_TONE.up : TAG_TONE.neutral)}>
            {item.enabled ? ti('tsync.on') : ti('tsync.off')}
          </span>
        )}
        {item.included_by && (
          <span className="text-xs text-ink-muted" data-testid="tsync-included-by">
            {item.included === false
              ? ti('tsync.notIncludedBy', { parent: item.included_by })
              : ti('tsync.includedBy', { parent: item.included_by })}
          </span>
        )}
        <span className="ms-auto flex gap-1">
          {paused ? null : item.enabled ? (
            <>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => run.mutate()}
                disabled={run.isPending}
              >
                {ti('tsync.runNow')}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => off.mutate()}
                disabled={off.isPending}
              >
                {ti('tsync.turnOff')}
              </Button>
            </>
          ) : (
            <Button size="sm" onClick={() => setPreviewing(true)} data-testid="tsync-preview-btn">
              {ti('tsync.previewBtn')}
            </Button>
          )}
        </span>
      </div>
      {item.last_sync_at && (
        <div className="mt-1 text-xs text-ink-muted" title={formatDateTime(item.last_sync_at)}>
          {lr?.error ? (
            <span data-testid="tsync-last-error" className="text-status-down">
              {ti('tsync.lastError', { when: formatRelative(item.last_sync_at) })}{' '}
              {lr.error === 'no_answer' ? ti('tsync.cause.noAnswer') : ti('tsync.cause.other')}
            </span>
          ) : (
            ti('tsync.last', {
              when: formatRelative(item.last_sync_at),
              added: lr?.added ?? 0,
              missing: lr?.missing ?? 0,
            })
          )}
        </div>
      )}
      {!lr?.error && !!lr?.stuck && (
        <div className="mt-1 text-xs text-status-warning" data-testid="tsync-stuck">
          {ti('tsync.stuck', { count: lr.stuck })}
        </div>
      )}
      {item.new.length > 0 && (
        <div className="mt-2 text-sm" data-testid="tsync-new">
          <span className={cx(TAG, TAG_TONE.accent)}>{ti('tsync.newTag')}</span>{' '}
          {item.new.map((s, i) => (
            <span key={s.sensor_id}>
              {i > 0 && ', '}
              <Link to={`/sensors/${s.sensor_id}`} className="text-accent-ink hover:underline">
                <bdi dir="auto">{s.name}</bdi>
              </Link>
            </span>
          ))}{' '}
          <Button size="sm" variant="ghost" onClick={() => ack.mutate()} disabled={ack.isPending}>
            {ti('tsync.acknowledge')}
          </Button>
        </div>
      )}
      {item.missing.length > 0 && (
        <div className="mt-2 text-sm" data-testid="tsync-missing">
          <span className={cx(TAG, TAG_TONE.paused)}>{ti('tsync.missingTag')}</span>{' '}
          {item.missing.map((s, i) => (
            <span key={s.sensor_id}>
              {i > 0 && ', '}
              <Link to={`/sensors/${s.sensor_id}`} className="text-accent-ink hover:underline">
                <bdi dir="auto">{s.name}</bdi>
              </Link>
            </span>
          ))}
          <div className="mt-1 text-xs text-ink-muted">{ti('tsync.missingHint')}</div>
        </div>
      )}
      <ErrorBox error={off.error ?? run.error ?? ack.error} />
      {previewing && (
        <PreviewDialog deviceId={deviceId} item={item} onClose={() => setPreviewing(false)} />
      )}
    </li>
  );
}

export function TemplateSyncCard({ deviceId }: { deviceId: number }) {
  const ti = useInfraT();
  const q = useQuery({
    queryKey: qkts.list(deviceId),
    queryFn: () => templateSyncApi.list(deviceId),
    retry: false,
    staleTime: 30_000,
  });
  const items = (q.data?.items ?? []).filter((i) => i.syncable || i.enabled);
  // no device template with tables (or an older server): nothing shown, the page as before
  if (!items.length) return null;
  return (
    <Card title={ti('tsync.title')}>
      <p className="m-0 mb-2 text-[13.5px] text-ink-muted">{ti('tsync.intro')}</p>
      <ul className="m-0 list-none divide-y divide-line p-0" data-testid="template-sync">
        {items.map((it) => (
          <Row key={it.template_id} deviceId={deviceId} item={it} />
        ))}
      </ul>
    </Card>
  );
}
