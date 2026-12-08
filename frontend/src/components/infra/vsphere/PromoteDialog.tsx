// [infra-S1] S1-F4: the Promote dialog of the VM list (single and bulk ≤ 100, one vCenter; api.md
// § [infra-S1] `POST /api/infra/objects/promote`). Group (required), templates (≤ 10), ping; a dry
// run shows what will be created with each template's outcome, the link suggestions (a unique
// existing device, offered and sent in `link`; an ambiguous match is never linked), the skipped
// VMs with their reason, and the count against the per-vCenter cap (manual promote is not capped).
import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { infraApi } from '../../../api/infra';
import { vsphereApi, type PromoteRequest, type PromoteResult } from '../../../api/infraVsphere';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { l10n } from '../../dash/widgetUtil';
import { GroupSelect } from '../../EntityForms';
import { ToggleChip } from '../../kit';
import { StatusGlyph } from '../../Status';
import { useToast } from '../../toast';
import { Button, Checkbox, ErrorBox, Modal, Notice } from '../../ui';
import type { PromoteTarget } from './PromoteEntry';

export const PROMOTE_TEMPLATES_MAX = 10;

type Form = { groupId: number | null; templates: string[]; addPing: boolean };

/** The request; `link` = the suggestions the user kept (object id → device id). */
export function promoteBody(
  targets: PromoteTarget[],
  f: Form,
  links: Record<number, number>,
  dryRun: boolean,
): PromoteRequest {
  return {
    object_ids: targets.map((t) => t.id),
    group_id: f.groupId!,
    templates: f.templates,
    add_ping: f.addPing,
    ...(Object.keys(links).length
      ? { link: Object.fromEntries(Object.entries(links).map(([k, v]) => [String(k), v])) }
      : {}),
    dry_run: dryRun,
  };
}

/** The suggestions of a dry run, all taken by default (unique matches only). */
export function defaultLinks(r: PromoteResult): Record<number, number> {
  const out: Record<number, number> = {};
  for (const c of r.created) if (c.match && !c.ambiguous) out[c.object_id] = c.match.device_id;
  return out;
}

function DryRun({
  r,
  links,
  setLinks,
  names,
}: {
  r: PromoteResult;
  links: Record<number, number>;
  setLinks: (l: Record<number, number>) => void;
  names: Map<number, string>;
}) {
  const ti = useInfraT();
  return (
    <div className="grid gap-3" data-testid="vm-promote-result">
      {r.created.length > 0 && (
        <section className="grid gap-1.5">
          <h3 className="m-0 text-[14px] font-semibold">{ti('s1.promoteDlg.create')}</h3>
          <ul className="m-0 grid max-h-64 list-none gap-1.5 overflow-y-auto p-0 text-[13.5px]">
            {r.created.map((c) => (
              <li
                key={c.object_id}
                data-testid="vm-promote-created"
                data-id={c.object_id}
                className="grid gap-0.5"
              >
                <bdi dir="auto" className="font-medium">
                  {c.name}
                </bdi>
                {c.match && !c.ambiguous && (
                  <span data-testid="vm-promote-link">
                    <Checkbox
                      label={ti('s1.promoteDlg.linkTo', {
                        name: c.match.device_name,
                        by: ti(`s1.promoteDlg.by.${c.match.by}`),
                      })}
                      checked={links[c.object_id] === c.match.device_id}
                      onChange={(on) => {
                        const n = { ...links };
                        if (on) n[c.object_id] = c.match!.device_id;
                        else delete n[c.object_id];
                        setLinks(n);
                      }}
                    />
                  </span>
                )}
                {c.ambiguous && (
                  <span className="text-xs text-status-warning" data-testid="vm-promote-ambiguous">
                    {ti('s1.promoteDlg.ambiguous')}
                  </span>
                )}
                {c.templates
                  .filter((tp) => !tp.ok)
                  .map((tp) => (
                    <span
                      key={tp.id}
                      className="inline-flex items-center gap-1 text-xs text-status-warning"
                      data-testid="vm-promote-tpl-fail"
                    >
                      <StatusGlyph status="warning" />
                      {ti('s1.promoteDlg.tplFail', { id: tp.id, message: tp.message ?? '' })}
                    </span>
                  ))}
              </li>
            ))}
          </ul>
        </section>
      )}
      {r.linked.length > 0 && (
        <p className="m-0 text-[13.5px]" data-testid="vm-promote-linked">
          {ti('s1.promoteDlg.linked')}:{' '}
          {r.linked.map((l, i) => (
            <span key={l.object_id}>
              {i > 0 && ', '}
              <bdi dir="auto">{names.get(l.object_id) ?? l.object_id}</bdi>
            </span>
          ))}
        </p>
      )}
      {r.skipped.length > 0 && (
        <section className="grid gap-1">
          <h3 className="m-0 text-[14px] font-semibold">{ti('s1.promoteDlg.skipped')}</h3>
          <ul className="m-0 grid list-none gap-0.5 p-0 text-[13.5px]">
            {r.skipped.map((s) => (
              <li key={s.object_id} data-testid="vm-promote-skipped" data-reason={s.reason}>
                <bdi dir="auto">{names.get(s.object_id) ?? s.object_id}</bdi>
                <span className="text-ink-muted"> — {ti(`s1.promoteDlg.reason.${s.reason}`)}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <p className="m-0 text-[13px] text-ink-muted" data-testid="vm-promote-cap">
        {ti('s1.promoteDlg.cap', {
          count: formatNumber(r.count_after, 0),
          cap: formatNumber(r.cap, 0),
        })}
      </p>
    </div>
  );
}

export function PromoteDialog({
  targets,
  onClose,
  onDone,
}: {
  targets: PromoteTarget[];
  onClose: () => void;
  onDone?: () => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const toast = useToast();
  const [f, setF] = useState<Form>({ groupId: null, templates: [], addPing: true });
  const [dry, setDry] = useState<PromoteResult | null>(null);
  const [links, setLinks] = useState<Record<number, number>>({});
  const templates = useQuery({ queryKey: ['infra', 'templates'], queryFn: infraApi.templates });
  const names = new Map(targets.map((t) => [t.id, t.name]));
  const edit = (n: Form) => {
    setF(n);
    setDry(null);
    setLinks({});
  };
  const preview = useMutation({
    mutationFn: () => vsphereApi.promote(promoteBody(targets, f, {}, true)),
    onSuccess: (r) => {
      setDry(r);
      setLinks(defaultLinks(r));
    },
  });
  // the body is built by the click handler: `links` come with the dry run's answer (asynchronous)
  const apply = useMutation({
    mutationFn: (body: PromoteRequest) => vsphereApi.promote(body),
    onSuccess: (r) => {
      toast.push(
        'success',
        ti('s1.promoteDlg.done', {
          created: formatNumber(r.created.length, 0),
          linked: formatNumber(r.linked.length, 0),
        }),
      );
      onDone?.();
      onClose();
    },
  });
  const title = ti('s1.promoteDlg.title', { count: targets.length });
  return (
    <Modal
      open
      wide
      title={title}
      onClose={onClose}
      testId="vm-promote-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            disabled={f.groupId === null}
            busy={preview.isPending}
            onClick={() => preview.mutate()}
            data-testid="vm-promote-preview"
          >
            {ti('s1.promoteDlg.preview')}
          </Button>
          <Button
            variant="primary"
            disabled={f.groupId === null || !dry}
            busy={apply.isPending}
            onClick={() => apply.mutate(promoteBody(targets, f, links, false))}
            data-testid="vm-promote-apply"
          >
            {ti('s1.promoteDlg.promote')}
          </Button>
        </>
      }
    >
      <div className="grid gap-4">
        <section className="grid gap-1">
          <span className="text-xs font-medium text-ink-muted">{ti('s1.promoteDlg.chosen')}</span>
          <ul className="m-0 flex max-h-28 list-none flex-wrap gap-x-3 gap-y-1 overflow-y-auto p-0 text-sm">
            {targets.map((x) => (
              <li key={x.id} data-testid="vm-promote-target" data-id={x.id}>
                <bdi dir="auto">{x.name}</bdi>
              </li>
            ))}
          </ul>
        </section>
        <label className="block min-w-0 sm:max-w-sm">
          <span className="mb-1.5 block text-[13.5px] text-ink-muted">
            {ti('s1.promoteDlg.group')}
            <span className="ms-0.5 text-status-down">*</span>
          </span>
          <span data-testid="vm-promote-group">
            <GroupSelect
              value={f.groupId}
              onChange={(g) => edit({ ...f, groupId: g })}
              allowRoot
              rootLabel={ti('s1.promoteDlg.chooseGroup')}
            />
          </span>
          {f.groupId === null && (
            <span className="mt-1 block text-xs text-status-down">
              {ti('s1.promoteDlg.groupRequired')}
            </span>
          )}
        </label>
        <div className="grid gap-1.5">
          <span className="text-[13.5px] text-ink-muted">{ti('s1.promoteDlg.templates')}</span>
          <div className="flex flex-wrap gap-2" data-testid="vm-promote-templates">
            {(templates.data?.items ?? []).map((t) => (
              <ToggleChip
                key={t.id}
                label={typeof t.name === 'string' ? t.name : l10n(t.name, i18n.language)}
                checked={f.templates.includes(t.id)}
                disabled={
                  !f.templates.includes(t.id) && f.templates.length >= PROMOTE_TEMPLATES_MAX
                }
                onChange={(on) =>
                  edit({
                    ...f,
                    templates: on ? [...f.templates, t.id] : f.templates.filter((x) => x !== t.id),
                  })
                }
              />
            ))}
          </div>
          <span className="text-xs text-ink-subtle">
            {ti('s1.promoteDlg.templatesHint', { max: PROMOTE_TEMPLATES_MAX })}
          </span>
        </div>
        <div className="grid gap-1">
          <Checkbox
            label={ti('s1.promoteDlg.ping')}
            checked={f.addPing}
            onChange={(v) => edit({ ...f, addPing: v })}
          />
          <span className="text-xs text-ink-subtle">{ti('s1.promoteDlg.pingHint')}</span>
        </div>
        {!dry && f.groupId !== null && (
          <Notice tone="neutral" className="text-[13px]">
            {ti('s1.promoteDlg.previewFirst')}
          </Notice>
        )}
        {dry && <DryRun r={dry} links={links} setLinks={setLinks} names={names} />}
        <ErrorBox error={preview.error ?? apply.error} />
      </div>
    </Modal>
  );
}
