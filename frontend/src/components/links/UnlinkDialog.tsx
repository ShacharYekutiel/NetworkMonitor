// [1.11 stage B] Unlink a template link with a preview (api.md § Unlink: preview, then apply with the
// preview's token). The admin chooses keep / pause / remove; the preview lists every sensor of the
// link and what happens to it; Unlink sends the preview's token. `409 preview_changed` (the link or
// its sensors changed meanwhile): nothing was changed, the preview is read again and the dialog says so.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { isApiError } from '../../api/client';
import { qk } from '../../api/endpoints';
import { qkInfra } from '../../api/infra';
import {
  linksApi,
  qkLinks,
  type TemplateLink,
  type UnlinkAction,
  type UnlinkChoice,
} from '../../api/links';
import { l10n } from '../../lib/templates';
import { RADIO } from '../kit';
import { useToast } from '../toast';
import { Button, ErrorBox, Loading, Modal, Notice, TAG, TAG_TONE, cx } from '../ui';

const CHOICES: UnlinkChoice[] = ['keep', 'pause', 'remove'];
const ACTION_TONE: Record<UnlinkAction, string> = {
  standalone: TAG_TONE.neutral,
  standalone_paused: TAG_TONE.paused,
  delete: TAG_TONE.down,
};

export function linkName(name: TemplateLink['template_name'], lang: string): string {
  return typeof name === 'string' ? name : l10n(name, lang);
}

export function UnlinkDialog({
  link,
  deviceId,
  onClose,
}: {
  link: TemplateLink;
  deviceId: number;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [choice, setChoice] = useState<UnlinkChoice>('keep');
  const [changed, setChanged] = useState(false);
  const preview = useQuery({
    queryKey: qkLinks.preview(link.link_id, choice),
    queryFn: () => linksApi.unlinkPreview(link.link_id, choice),
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
  const p = preview.data;
  const apply = useMutation({
    mutationFn: (v: { choice: UnlinkChoice; token: string }) =>
      linksApi.unlink(link.link_id, v.choice, v.token),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkLinks.links(deviceId) });
      void qc.invalidateQueries({ queryKey: ['links', 'templates', deviceId] });
      void qc.invalidateQueries({ queryKey: qkInfra.bindings(deviceId) });
      void qc.invalidateQueries({ queryKey: ['sensors'] });
      void qc.invalidateQueries({ queryKey: qk.device(deviceId) });
      void qc.invalidateQueries({ queryKey: qk.tree });
      toast.push('success', t('links.unlink.done'));
      onClose();
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'preview_changed') {
        setChanged(true);
        void preview.refetch();
      }
    },
  });
  const stale = isApiError(apply.error) && apply.error.code === 'preview_changed';
  const name = linkName(p?.template_name ?? link.template_name, i18n.language);
  return (
    <Modal
      open
      wide
      title={t('links.unlink.title', { name })}
      onClose={onClose}
      testId="unlink-dialog"
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant="danger"
            busy={apply.isPending}
            disabled={!p || preview.isFetching || p.choice !== choice}
            onClick={() => p && apply.mutate({ choice, token: p.token })}
            data-testid="unlink-confirm"
          >
            {t('links.unlink.confirm')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3 text-[14.5px]">
        <p className="m-0">{t('links.unlink.intro')}</p>
        <div className="grid gap-1.5" role="radiogroup" aria-label={t('links.unlink.intro')}>
          {CHOICES.map((c) => (
            <label key={c} className="flex items-center gap-2">
              <input
                type="radio"
                className={RADIO}
                name="unlink-choice"
                checked={choice === c}
                onChange={() => {
                  setChoice(c);
                  setChanged(false);
                  apply.reset();
                }}
                data-choice={c}
              />
              <span className={c === 'remove' ? 'text-status-down' : undefined}>
                {t(`links.unlink.choice.${c}`)}
              </span>
            </label>
          ))}
        </div>
        {changed && (
          <Notice tone="warning" className="text-[13.5px]">
            <span data-testid="unlink-changed">{t('links.unlink.changed')}</span>
          </Notice>
        )}
        {preview.isLoading && (
          <p className="m-0 text-sm text-ink-muted">{t('links.unlink.loading')}</p>
        )}
        <ErrorBox error={preview.error} />
        {preview.isLoading && <Loading />}
        {p && (
          <section className="grid gap-2" data-testid="unlink-preview" data-choice={p.choice}>
            <p className="m-0 text-[13.5px] font-medium" data-testid="unlink-summary">
              {t('links.unlink.summary', {
                standalone: p.counts.standalone,
                paused: p.counts.standalone_paused,
                deleted: p.counts.delete,
              })}
            </p>
            <h3 className="m-0 text-[14px] font-semibold">{t('links.unlink.sensors')}</h3>
            <ul className="m-0 grid max-h-72 list-none gap-1 overflow-y-auto p-0 text-[13.5px]">
              {p.sensors.map((s) => (
                <li
                  key={s.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-surface-sunken px-3 py-1.5"
                  data-testid="unlink-sensor"
                  data-action={s.action}
                >
                  <span className="min-w-0">
                    <Link to={`/sensors/${s.id}`} className="text-accent-ink hover:underline">
                      <bdi dir="auto">{s.name}</bdi>
                    </Link>{' '}
                    <span className="text-ink-muted">
                      ({t(`sensorType.${s.type}`, { defaultValue: s.type })})
                    </span>
                  </span>
                  <span className={cx(TAG, ACTION_TONE[s.action])}>
                    {t(`links.unlink.action.${s.action}`)}
                  </span>
                </li>
              ))}
            </ul>
            {p.status_sensors.length > 0 && (
              <div data-testid="unlink-status-sensors">
                <h3 className="m-0 mb-1 text-[14px] font-semibold">
                  {t('links.unlink.statusSensors')}
                </h3>
                <ul className="m-0 grid list-none gap-1 p-0 text-[13.5px]">
                  {p.status_sensors.map((s) => (
                    <li
                      key={s.id}
                      className="flex flex-wrap items-center justify-between gap-2 px-3"
                    >
                      <bdi dir="auto">{s.name}</bdi>
                      <span className={cx(TAG, TAG_TONE.down)}>
                        {t('links.unlink.action.delete')}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {!!p.child_links?.length && (
              <div data-testid="unlink-child-links">
                <h3 className="m-0 mb-1 text-[14px] font-semibold">
                  {t('links.unlink.childLinks')}
                </h3>
                <p className="m-0 mb-1 text-[13px] text-ink-muted">
                  {t('links.unlink.childLinksHint')}
                </p>
                <ul className="m-0 grid list-none gap-2 p-0 text-[13.5px]">
                  {p.child_links.map((c) => (
                    <li
                      key={c.link_id}
                      className="grid gap-1 rounded-lg bg-surface-sunken px-3 py-1.5"
                      data-testid="unlink-child-link"
                      data-template={c.template_id}
                    >
                      <b dir="auto">{linkName(c.template_name, i18n.language)}</b>
                      <ul className="m-0 grid list-none gap-0.5 p-0">
                        {[...c.sensors, ...c.status_sensors].map((s) => (
                          <li
                            key={s.id}
                            className="flex flex-wrap items-center justify-between gap-2"
                            data-testid="unlink-sensor"
                            data-action={s.action}
                          >
                            <bdi dir="auto">{s.name}</bdi>
                            <span className={cx(TAG, ACTION_TONE[s.action])}>
                              {t(`links.unlink.action.${s.action}`)}
                            </span>
                          </li>
                        ))}
                      </ul>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <p className="m-0 text-[13px] text-ink-muted" data-testid="unlink-history">
              {p.history === 'kept_until_retention'
                ? t('links.unlink.historyRetention')
                : t('links.unlink.historyKept')}
            </p>
            {p.keep_in_sync_turned_off && (
              <p className="m-0 text-[13px] text-ink-muted" data-testid="unlink-sync-off">
                {t('links.unlink.syncOff')}
              </p>
            )}
            {p.devices_kept && (
              <p className="m-0 text-[13px] text-ink-muted" data-testid="unlink-devices-kept">
                {t('links.unlink.devicesKept')}
              </p>
            )}
          </section>
        )}
        {!stale && <ErrorBox error={apply.error} />}
      </div>
    </Modal>
  );
}
