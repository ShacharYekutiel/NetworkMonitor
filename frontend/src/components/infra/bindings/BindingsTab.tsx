// [infra-F0] F0-F1: the Templates (bindings) tab of a server's device page: the bound service
// templates with their version badge, queries and state; bind (dry-run preview against the device,
// then apply, with the infra-kind question), update (preview, apply or skip), pause / resume, and
// unbind with the three choices of api.md § Unbind choices.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import {
  infraApi,
  qkInfra,
  type Binding,
  type BindingPreview,
  type UnbindChoice,
} from '../../../api/infra';
import { qk } from '../../../api/endpoints';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { l10n } from '../../dash/widgetUtil';
import { RADIO } from '../../kit';
import { useToast } from '../../toast';
import { Button, Checkbox, Chip, Empty, ErrorBox, Field, Loading, Modal, Notice, Select, Textarea } from '../../ui';
import { bindingHealth, useBindings } from '../server/ServerStrips';
import { VersionBadge } from './VersionBadge';

/** "name = value" lines → params (numbers and true / false typed). */
export function parseParams(text: string): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const line of text.split('\n')) {
    const i = line.indexOf('=');
    if (i < 1) continue;
    const k = line.slice(0, i).trim();
    const raw = line.slice(i + 1).trim();
    if (!k) continue;
    out[k] = raw === 'true' ? true : raw === 'false' ? false : raw !== '' && !Number.isNaN(Number(raw)) ? Number(raw) : raw;
  }
  return out;
}

function PreviewView({ p }: { p: BindingPreview }) {
  const ti = useInfraT();
  return (
    <div className="grid gap-3" data-testid="bind-preview">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        {p.detected_version && <bdi dir="ltr">{p.detected_version}</bdi>}
        <VersionBadge status={p.version_status} />
      </div>
      <section>
        <h3 className="m-0 mb-1 text-[13px] font-semibold text-ink-muted">{ti('f0.bind.queries')}</h3>
        <ul className="m-0 grid list-none gap-1 p-0">
          {p.queries.map((q) => (
            <li key={q.id} className="flex flex-wrap items-baseline gap-2 text-[13.5px]" data-testid="preview-query" data-status={q.status}>
              <bdi dir="ltr" className="font-medium">
                {q.id}
              </bdi>
              <span className={q.status === 'ok' ? 'text-status-up' : 'text-status-down'}>{ti(`f0.health.${q.status}`)}</span>
              {q.status === 'ok' && <span className="text-ink-muted">{ti('f0.bind.rows', { rows: q.rows })}</span>}
              {q.right_to_grant && (
                <span className="text-ink-muted">
                  {ti('f0.bind.grant', { right: '' })}
                  <bdi dir="ltr">{q.right_to_grant}</bdi>
                </span>
              )}
              {q.message && <bdi dir="auto" className="text-ink-muted">{q.message}</bdi>}
            </li>
          ))}
        </ul>
      </section>
      <p className="m-0 text-sm">{ti('f0.bind.sensors', { count: p.sensors.length })}</p>
      {p.sets.length > 0 && (
        <section>
          <h3 className="m-0 mb-1 text-[13px] font-semibold text-ink-muted">{ti('f0.bind.sets')}</h3>
          <ul className="m-0 list-none p-0 text-[13.5px]">
            {p.sets.map((s) => (
              <li key={s.set}>{ti('f0.bind.setLine', { set: s.set, matching: s.matching, with_sensor: s.with_sensor })}</li>
            ))}
          </ul>
        </section>
      )}
      {p.views.length > 0 && (
        <p className="m-0 text-[13.5px]">
          {ti('f0.bind.views')}: <bdi dir="ltr">{p.views.join(', ')}</bdi>
        </p>
      )}
      {p.warnings.length > 0 && (
        <Notice tone="warning">
          <b>{ti('f0.bind.warnings')}</b>
          <ul className="m-0 ps-5">
            {p.warnings.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </Notice>
      )}
    </div>
  );
}

function BindDialog({ deviceId, onClose }: { deviceId: number; onClose: () => void }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const toast = useToast();
  const qc = useQueryClient();
  const templates = useQuery({ queryKey: ['infra', 'templates'], queryFn: infraApi.templates });
  const options = (templates.data?.items ?? []).filter((t) => t.schema === 2);
  const [template, setTemplate] = useState('');
  const [paramsText, setParamsText] = useState('');
  const [preview, setPreview] = useState<BindingPreview | null>(null);
  const [kind, setKind] = useState<'change' | 'keep'>('change');
  const body = () => ({ template_id: template, params: parseParams(paramsText) });
  const dry = useMutation({ mutationFn: () => infraApi.previewBinding(deviceId, body()), onSuccess: setPreview });
  const apply = useMutation({
    mutationFn: () =>
      infraApi.createBinding(deviceId, {
        ...body(),
        // api.md: `infra_kind` = the answer to `infra_kind_change`; omitted = unchanged (the "keep" answer)
        ...(preview?.infra_kind_change && kind === 'change' ? { infra_kind: preview.infra_kind_change.to } : {}),
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkInfra.bindings(deviceId) });
      void qc.invalidateQueries({ queryKey: qk.device(deviceId) });
      toast.push('success', ti('f0.bind.applied'));
      onClose();
    },
  });
  const kc = preview?.infra_kind_change;
  return (
    <Modal
      open
      wide
      title={ti('f0.bind.title')}
      onClose={onClose}
      testId="bind-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          {!preview ? (
            <Button variant="primary" disabled={!template} busy={dry.isPending} onClick={() => dry.mutate()} data-testid="bind-preview-run">
              {ti('f0.bind.preview')}
            </Button>
          ) : (
            <Button variant="primary" busy={apply.isPending} onClick={() => apply.mutate()} data-testid="bind-apply">
              {ti('f0.bind.apply')}
            </Button>
          )}
        </>
      }
    >
      <div className="grid gap-3">
        <Field label={ti('f0.bind.template')}>
          <Select
            data-testid="bind-template"
            value={template}
            onChange={(e) => {
              setTemplate(e.target.value);
              setPreview(null);
            }}
          >
            <option value="">{ti('f0.bind.choose')}</option>
            {options.map((t) => (
              <option key={t.id} value={t.id}>
                {typeof t.name === 'string' ? t.name : l10n(t.name, i18n.language)}
              </option>
            ))}
          </Select>
        </Field>
        <Field label={ti('f0.bind.params')} hint={ti('f0.bind.paramsHint')}>
          <Textarea
            dir="ltr"
            rows={3}
            data-testid="bind-params"
            value={paramsText}
            onChange={(e) => {
              setParamsText(e.target.value);
              setPreview(null);
            }}
          />
        </Field>
        {dry.isPending && <p className="m-0 text-sm text-ink-muted">{ti('f0.bind.previewing')}</p>}
        {/* the backend refuses a duplicate already at the dry run (409 binding_exists) */}
        {isApiError(dry.error) && dry.error.code === 'binding_exists' ? (
          <ErrorBox error={new Error(ti('f0.bind.exists'))} />
        ) : (
          <ErrorBox error={dry.error} />
        )}
        {preview && <PreviewView p={preview} />}
        {kc && (
          <div role="radiogroup" className="grid gap-1.5 text-[14.5px]">
            <b>{ti('f0.bind.kindChange', { to: ti(`f0.kind.${kc.to}`) })}</b>
            {(['change', 'keep'] as const).map((c) => (
              <label key={c} className="flex items-center gap-2">
                <input type="radio" className={RADIO} name="kind" checked={kind === c} onChange={() => setKind(c)} />
                {c === 'change' ? ti(`f0.kind.${kc.to}`) : ti('f0.bind.kindKeep')}
              </label>
            ))}
          </div>
        )}
        {isApiError(apply.error) && apply.error.code === 'binding_exists' ? (
          <ErrorBox error={new Error(ti('f0.bind.exists'))} />
        ) : (
          <ErrorBox error={apply.error} />
        )}
      </div>
    </Modal>
  );
}

function UpgradeDialog({ b, onClose }: { b: Binding; onClose: () => void }) {
  const ti = useInfraT();
  const toast = useToast();
  const qc = useQueryClient();
  const [takeNew, setTakeNew] = useState(false);
  const pv = useQuery({ queryKey: qkInfra.upgrade(b.id), queryFn: () => infraApi.upgradePreview(b.id), retry: false });
  const done = () => {
    void qc.invalidateQueries({ queryKey: qkInfra.bindings(b.device_id) });
    onClose();
  };
  const apply = useMutation({
    mutationFn: () => infraApi.upgrade(b.id, { to_version: pv.data!.to_version, digest: pv.data!.digest, take_new_defaults: takeNew }),
    onSuccess: () => {
      toast.push('success', ti('f0.upg.done'));
      done();
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'upgrade_stale') void pv.refetch();
    },
  });
  const skip = useMutation({ mutationFn: () => infraApi.skipUpgrade(b.id, pv.data!.to_version), onSuccess: done });
  const p = pv.data;
  const list = (label: string, items: string[]) =>
    items.length > 0 && (
      <p className="m-0 text-[13.5px]">
        {label}: <bdi dir="ltr">{items.join(', ')}</bdi>
      </p>
    );
  return (
    <Modal
      open
      wide
      title={ti('f0.upg.title')}
      onClose={onClose}
      testId="upgrade-dialog"
      footer={
        <>
          <Button onClick={() => skip.mutate()} disabled={!p} busy={skip.isPending} data-testid="upgrade-skip">
            {ti('f0.upg.skip')}
          </Button>
          <Button variant="primary" disabled={!p} busy={apply.isPending} onClick={() => apply.mutate()} data-testid="upgrade-apply">
            {ti('f0.upg.apply')}
          </Button>
        </>
      }
    >
      {pv.isLoading ? (
        <Loading />
      ) : pv.error ? (
        <ErrorBox error={pv.error} />
      ) : p ? (
        <div className="grid gap-2" data-testid="upgrade-preview">
          <p className="m-0 font-medium">{ti('f0.upg.from', { from: p.from_version, to: p.to_version })}</p>
          {(['added', 'removed', 'changed'] as const).map((c) =>
            list(ti(`f0.upg.${c}`), p.queries_changed.filter((q) => q.change === c).map((q) => q.id)),
          )}
          {list(ti('f0.upg.sensorsAdded'), p.sensors_added)}
          {list(ti('f0.upg.sensorsUnfed'), p.sensors_unfed)}
          {p.thresholds_changed.length > 0 && (
            <section>
              <h3 className="m-0 text-[13px] font-semibold text-ink-muted">{ti('f0.upg.thresholds')}</h3>
              <ul className="m-0 list-none p-0 text-[13.5px]">
                {p.thresholds_changed.map((t, i) => (
                  <li key={i} data-testid="threshold-change">
                    <bdi dir="ltr">
                      {t.sensor} · {t.channel}: {JSON.stringify(t.from)} → {JSON.stringify(t.to)}
                    </bdi>
                    {t.user_edited && <span className="ms-1 text-status-warning">({ti('f0.upg.edited')})</span>}
                  </li>
                ))}
              </ul>
            </section>
          )}
          {p.thresholds_changed.some((t) => t.user_edited) && (
            <Checkbox label={ti('f0.upg.takeNew')} checked={takeNew} onChange={setTakeNew} />
          )}
          {isApiError(apply.error) && apply.error.code === 'upgrade_stale' ? (
            <ErrorBox error={new Error(ti('f0.upg.stale'))} />
          ) : (
            <ErrorBox error={apply.error ?? skip.error} />
          )}
        </div>
      ) : null}
    </Modal>
  );
}

function UnbindDialog({ b, onClose }: { b: Binding; onClose: () => void }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const qc = useQueryClient();
  const [choice, setChoice] = useState<UnbindChoice>('keep');
  const del = useMutation({
    mutationFn: () => infraApi.unbind(b.id, choice),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkInfra.bindings(b.device_id) });
      void qc.invalidateQueries({ queryKey: ['sensors'] });
      onClose();
    },
  });
  return (
    <Modal
      open
      title={ti('f0.unbind.title', { name: l10n(b.template_name, i18n.language) })}
      onClose={onClose}
      testId="unbind-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button variant="danger" busy={del.isPending} onClick={() => del.mutate()} data-testid="unbind-confirm">
            {ti('f0.unbind.confirm')}
          </Button>
        </>
      }
    >
      <div className="grid gap-2 text-[14.5px]" role="radiogroup">
        <p className="m-0 text-sm">{ti('f0.unbind.body', { count: b.sensor_count })}</p>
        {(['keep', 'pause', 'delete'] as const).map((c) => (
          <label key={c} className="flex items-center gap-2">
            <input type="radio" className={RADIO} name="unbind" checked={choice === c} onChange={() => setChoice(c)} data-choice={c} />
            <span className={c === 'delete' ? 'text-status-down' : undefined}>{ti(`f0.unbind.${c}`)}</span>
          </label>
        ))}
        <ErrorBox error={del.error} />
      </div>
    </Modal>
  );
}

export function BindingsTab({ deviceId }: { deviceId: number }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const b = useBindings(deviceId);
  const [binding, setBinding] = useState(false);
  const [upgrading, setUpgrading] = useState<Binding | null>(null);
  const [unbinding, setUnbinding] = useState<Binding | null>(null);
  const state = useMutation({
    mutationFn: (x: Binding) => infraApi.patchBinding(x.id, { state: x.state === 'active' ? 'paused' : 'active' }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: qkInfra.bindings(deviceId) }),
  });
  if (b.isLoading) return <Loading />;
  const items = b.data?.items ?? [];
  return (
    <div className="grid gap-3" data-testid="bindings-tab">
      <ErrorBox error={b.error ?? state.error} />
      {isAdmin && (
        <div>
          <Button variant="primary" onClick={() => setBinding(true)} data-testid="bind-open">
            {ti('f0.bind.add')}
          </Button>
        </div>
      )}
      {!items.length && <Empty>{ti('f0.bind.none')}</Empty>}
      <ul className="m-0 grid list-none gap-2 p-0">
        {items.map((x) => {
          const h = bindingHealth(x);
          return (
            <li key={x.id} className="grid gap-2 rounded-xl bg-surface p-4 shadow-card" data-testid="binding-row">
              <div className="flex flex-wrap items-center gap-2">
                <b dir="auto">{l10n(x.template_name, i18n.language)}</b>
                <span className="text-[13px] text-ink-muted">v{x.template_version}</span>
                {x.instance_key && <bdi dir="ltr" className="text-[13px] text-ink-muted">{x.instance_key}</bdi>}
                <VersionBadge status={x.version_status} />
                <Chip>{ti(`f0.bind.state.${x.state}`)}</Chip>
                <span className="text-[13px] text-ink-muted">{ti(`f0.health.${h.reason}`)}</span>
                <span className="text-[13px] text-ink-muted">{ti('f0.bind.sensorCount', { count: x.sensor_count })}</span>
                {x.upgrade_available !== null && (
                  <Chip tone="accent">{ti('f0.upg.available', { version: x.upgrade_available })}</Chip>
                )}
              </div>
              <ul className="m-0 flex list-none flex-wrap gap-x-4 gap-y-1 p-0 text-[13px]">
                {x.queries.map((q) => (
                  <li key={q.id} data-testid="binding-query" data-status={q.last_status ?? 'none'}>
                    <bdi dir="ltr">{q.id}</bdi>: {ti(`f0.health.${q.last_status ?? 'none'}`)}
                  </li>
                ))}
              </ul>
              {isAdmin && (
                <div className="flex flex-wrap gap-2">
                  {x.upgrade_available !== null && (
                    <Button size="sm" onClick={() => setUpgrading(x)} data-testid="upgrade-open">
                      {ti('f0.upg.open')}
                    </Button>
                  )}
                  <Button size="sm" onClick={() => state.mutate(x)}>
                    {x.state === 'active' ? ti('f0.bind.pause') : ti('f0.bind.resume')}
                  </Button>
                  <Button size="sm" variant="danger" onClick={() => setUnbinding(x)} data-testid="unbind-open">
                    {ti('f0.unbind.open')}
                  </Button>
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {binding && <BindDialog deviceId={deviceId} onClose={() => setBinding(false)} />}
      {upgrading && <UpgradeDialog b={upgrading} onClose={() => setUpgrading(null)} />}
      {unbinding && <UnbindDialog b={unbinding} onClose={() => setUnbinding(null)} />}
    </div>
  );
}
