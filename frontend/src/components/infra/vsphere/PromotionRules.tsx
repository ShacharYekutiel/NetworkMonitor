// [infra-S1] S1-F3: promotion rules of a vCenter (owner decision D17; api.md § [infra-S1]
// promotion-rules endpoints). A rule is saved off. It is turned on only after a preview of exactly
// that definition (the preview's digest goes with the PATCH; `409 preview_required` otherwise), and
// changing the definition of a rule that is on needs a preview of the new definition first. RE2 and
// other field errors from the server land on their field.
import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { infraApi } from '../../../api/infra';
import {
  qkVcenter,
  VM_POWER,
  vcenterApi,
  type PromotionRule,
  type RuleBody,
  type RulePreview,
  type VmPower,
} from '../../../api/infraVsphere';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { l10n } from '../../dash/widgetUtil';
import { GroupSelect } from '../../EntityForms';
import { ToggleChip } from '../../kit';
import { useToast } from '../../toast';
import {
  Button,
  Checkbox,
  ConfirmDialog,
  ErrorBox,
  Input,
  Loading,
  Modal,
  Notice,
  Textarea,
} from '../../ui';

const MAX_LIST = 20;
const MAX_TEMPLATES = 10;

type Draft = {
  name: string;
  folders: string;
  tags: string;
  regex: string;
  power: VmPower[];
  groupId: number | null;
  templates: string[];
  addPing: boolean;
  sortOrder: string;
};

const lines = (s: string) =>
  s
    .split('\n')
    .map((x) => x.trim())
    .filter(Boolean);

export function draftOf(r: PromotionRule | null): Draft {
  return {
    name: r?.name ?? '',
    folders: (r?.match.folder ?? []).join('\n'),
    tags: (r?.match.tag ?? []).join('\n'),
    regex: r?.match.name_regex ?? '',
    power: r?.match.power ?? [],
    groupId: r?.group_id ?? null,
    templates: r?.templates ?? [],
    addPing: r?.add_ping ?? true,
    sortOrder: String(r?.sort_order ?? 0),
  };
}

/** The request body (null while the draft cannot be sent). */
export function ruleBody(d: Draft): RuleBody | null {
  const folder = lines(d.folders);
  const tag = lines(d.tags);
  const match: RuleBody['match'] = {};
  if (folder.length) match.folder = folder;
  if (tag.length) match.tag = tag;
  if (d.regex.trim()) match.name_regex = d.regex.trim();
  if (d.power.length) match.power = VM_POWER.filter((p) => d.power.includes(p));
  if (!d.name.trim() || d.groupId === null || !Object.keys(match).length) return null;
  if (folder.length > MAX_LIST || tag.length > MAX_LIST || d.templates.length > MAX_TEMPLATES)
    return null;
  return {
    name: d.name.trim(),
    match,
    group_id: d.groupId,
    templates: d.templates,
    add_ping: d.addPing,
    sort_order: Number(d.sortOrder) || 0,
  };
}

/** The definition part (what a preview digest covers): match, group, templates, ping. */
const definitionKey = (b: RuleBody | null) =>
  b ? JSON.stringify([b.match, b.group_id, b.templates, b.add_ping]) : '';

/** 422 messages by field: name, match (and its keys), templates, group_id. */
function fieldErrors(e: unknown): Record<string, string> {
  if (!isApiError(e) || e.status !== 422) return {};
  const out: Record<string, string> = {};
  for (const d of (e.details ?? []) as { loc?: unknown[]; msg?: string }[]) {
    const loc = (d.loc ?? []).filter((x) => x !== 'body');
    const k = loc[0] === 'match' && typeof loc[1] === 'string' ? loc[1] : String(loc[0] ?? '');
    out[k] = d.msg ?? '';
  }
  return out;
}

export function PreviewView({ p }: { p: RulePreview }) {
  const ti = useInfraT();
  return (
    <div
      className="grid gap-1.5 rounded-lg bg-chip px-3 py-2.5 text-[13px]"
      data-testid="vc-rule-preview"
    >
      <span>
        {ti('s1.rules.pv.summary', {
          matched: formatNumber(p.matched, 0),
          would: formatNumber(p.would_promote, 0),
          already: formatNumber(p.already_devices, 0),
          claimed: formatNumber(p.claimed_by_earlier_rules, 0),
        })}
      </span>
      {p.over_cap > 0 && (
        <span className="text-status-warning" data-testid="vc-rule-preview-cap">
          {ti('s1.rules.pv.cap', {
            over: formatNumber(p.over_cap, 0),
            cap: formatNumber(p.cap, 0),
          })}
        </span>
      )}
      {!p.tags_available && <span className="text-ink-muted">{ti('s1.rules.pv.noTags')}</span>}
      {p.sample.length > 0 && (
        <span className="text-ink-muted">
          {ti('s1.rules.pv.sample')}:{' '}
          {p.sample.map((s, i) => (
            <span key={s.object_id}>
              {i > 0 && ', '}
              <bdi dir="auto">{s.name}</bdi>
            </span>
          ))}
        </span>
      )}
    </div>
  );
}

function RuleForm({
  bindingId,
  rule,
  onClose,
}: {
  bindingId: number;
  /** null = a new rule */
  rule: PromotionRule | null;
  onClose: () => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [d, setD] = useState<Draft>(draftOf(rule));
  const templates = useQuery({ queryKey: ['infra', 'templates'], queryFn: infraApi.templates });
  const body = ruleBody(d);
  const defKey = definitionKey(body);
  const changedDef = !!rule && defKey !== definitionKey(ruleBody(draftOf(rule)));
  const needsPreview = !!rule?.enabled && changedDef;
  const [pv, setPv] = useState<{ key: string; p: RulePreview } | null>(null);
  const preview = useMutation({
    mutationFn: () => vcenterApi.previewDraft(bindingId, body!),
    onSuccess: (p) => setPv({ key: defKey, p }),
  });
  const fresh = pv && pv.key === defKey ? pv : null;
  // the request is built by the click handler: the preview (and its digest) arrives asynchronously,
  // and `useMutation` takes a new `mutationFn` only in a passive effect
  const save = useMutation({
    mutationFn: (b: { body: RuleBody; previewDigest: string | null }) =>
      rule
        ? vcenterApi.patchRule(bindingId, rule.id, {
            ...b.body,
            ...(b.previewDigest ? { preview_digest: b.previewDigest } : {}),
          })
        : vcenterApi.createRule(bindingId, b.body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkVcenter.rules(bindingId) });
      if (!rule) toast.push('success', ti('s1.rules.form.savedOff'));
      onClose();
    },
  });
  const errs = { ...fieldErrors(preview.error), ...fieldErrors(save.error) };
  const err = (k: string) =>
    errs[k] ? (
      <span className="mt-1 block text-xs text-status-down" data-testid={`vc-rule-err-${k}`}>
        {errs[k]}
      </span>
    ) : null;
  const noCondition =
    !lines(d.folders).length && !lines(d.tags).length && !d.regex.trim() && !d.power.length;
  const previewRequired = isApiError(save.error) && save.error.code === 'preview_required';
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD({ ...d, [k]: v });
  const field = 'mb-1.5 block text-[13.5px] text-ink-muted';
  return (
    <Modal
      open
      wide
      title={
        rule ? ti('s1.rules.form.titleEdit', { name: rule.name }) : ti('s1.rules.form.titleNew')
      }
      onClose={onClose}
      testId="vc-rule-form"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            disabled={!body}
            busy={preview.isPending}
            onClick={() => preview.mutate()}
            data-testid="vc-rule-form-preview"
          >
            {ti('s1.rules.preview')}
          </Button>
          <Button
            variant="primary"
            disabled={!body || (needsPreview && !fresh)}
            busy={save.isPending}
            onClick={() =>
              body &&
              save.mutate({ body, previewDigest: needsPreview && fresh ? fresh.p.digest : null })
            }
            data-testid="vc-rule-form-save"
          >
            {ti('s1.rules.form.save')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block min-w-0 sm:col-span-2">
          <span className={field}>{ti('s1.rules.form.name')}</span>
          <Input
            value={d.name}
            maxLength={128}
            onChange={(e) => set('name', e.target.value)}
            data-testid="vc-rule-name"
          />
          {err('name')}
        </label>
        <label className="block min-w-0">
          <span className={field}>{ti('s1.rules.form.folders')}</span>
          <Textarea
            rows={3}
            dir="ltr"
            value={d.folders}
            onChange={(e) => set('folders', e.target.value)}
            data-testid="vc-rule-folders"
          />
          {lines(d.folders).length > MAX_LIST && (
            <span className="mt-1 block text-xs text-status-down">
              {ti('s1.rules.form.tooMany', { max: MAX_LIST })}
            </span>
          )}
          {err('folder')}
        </label>
        <label className="block min-w-0">
          <span className={field}>{ti('s1.rules.form.tags')}</span>
          <Textarea
            rows={3}
            value={d.tags}
            onChange={(e) => set('tags', e.target.value)}
            data-testid="vc-rule-tags"
          />
          {lines(d.tags).length > MAX_LIST && (
            <span className="mt-1 block text-xs text-status-down">
              {ti('s1.rules.form.tooMany', { max: MAX_LIST })}
            </span>
          )}
          {err('tag')}
        </label>
        <label className="block min-w-0">
          <span className={field}>{ti('s1.rules.form.regex')}</span>
          <Input
            dir="ltr"
            maxLength={200}
            className="font-mono"
            value={d.regex}
            onChange={(e) => set('regex', e.target.value)}
            aria-invalid={!!errs.name_regex}
            data-testid="vc-rule-regex"
          />
          {err('name_regex')}
        </label>
        <div className="min-w-0">
          <span className={field}>{ti('s1.rules.form.power')}</span>
          <div className="flex flex-wrap gap-2" data-testid="vc-rule-power">
            {VM_POWER.map((p) => (
              <ToggleChip
                key={p}
                label={ti(`s1.power.${p}`)}
                checked={d.power.includes(p)}
                onChange={(on) =>
                  set('power', on ? [...d.power, p] : d.power.filter((x) => x !== p))
                }
              />
            ))}
          </div>
          {err('power')}
        </div>
        {noCondition && (
          <p className="m-0 text-xs text-status-down sm:col-span-2" data-testid="vc-rule-nocond">
            {ti('s1.rules.form.needCondition')}
          </p>
        )}
        {err('match')}
        <label className="block min-w-0">
          <span className={field}>{ti('s1.rules.form.group')}</span>
          <span data-testid="vc-rule-group">
            <GroupSelect
              value={d.groupId}
              onChange={(g) => set('groupId', g)}
              allowRoot
              rootLabel={ti('s1.rules.form.chooseGroup')}
            />
          </span>
          {err('group_id')}
        </label>
        <label className="block min-w-0">
          <span className={field}>{ti('s1.rules.form.order')}</span>
          <Input
            type="number"
            dir="ltr"
            value={d.sortOrder}
            onChange={(e) => set('sortOrder', e.target.value)}
          />
        </label>
        <div className="min-w-0 sm:col-span-2">
          <span className={field}>{ti('s1.rules.form.templates')}</span>
          <div className="flex flex-wrap gap-2" data-testid="vc-rule-templates">
            {(templates.data?.items ?? []).map((t) => (
              <ToggleChip
                key={t.id}
                label={typeof t.name === 'string' ? t.name : l10n(t.name, i18n.language)}
                checked={d.templates.includes(t.id)}
                disabled={!d.templates.includes(t.id) && d.templates.length >= MAX_TEMPLATES}
                onChange={(on) =>
                  set(
                    'templates',
                    on ? [...d.templates, t.id] : d.templates.filter((x) => x !== t.id),
                  )
                }
              />
            ))}
          </div>
          {err('templates')}
        </div>
        <div className="sm:col-span-2">
          <Checkbox
            label={ti('s1.rules.form.ping')}
            checked={d.addPing}
            onChange={(v) => set('addPing', v)}
          />
        </div>
        {needsPreview && !fresh && (
          <Notice tone="warning" className="text-[13px] sm:col-span-2">
            <span data-testid="vc-rule-needs-preview">
              {ti('s1.rules.form.enabledNeedsPreview')}
            </span>
          </Notice>
        )}
        {fresh && (
          <div className="sm:col-span-2">
            <PreviewView p={fresh.p} />
          </div>
        )}
        {previewRequired && (
          <Notice tone="warning" className="text-[13px] sm:col-span-2">
            {ti('s1.rules.previewRequired')}
          </Notice>
        )}
        {!Object.keys(errs).length && !previewRequired && (
          <div className="sm:col-span-2">
            <ErrorBox error={save.error ?? preview.error} />
          </div>
        )}
      </div>
    </Modal>
  );
}

function RuleRow({
  bindingId,
  r,
  admin,
  onEdit,
}: {
  bindingId: number;
  r: PromotionRule;
  admin: boolean;
  onEdit: () => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [pv, setPv] = useState<RulePreview | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [stalePreview, setStalePreview] = useState(false);
  const refresh = () => void qc.invalidateQueries({ queryKey: qkVcenter.rules(bindingId) });
  const preview = useMutation({
    mutationFn: () => vcenterApi.previewRule(bindingId, r.id),
    onSuccess: (p) => {
      setPv(p);
      setStalePreview(false);
    },
  });
  // enabling sends the digest of the preview on screen (it arrives asynchronously; passed by the
  // click handler, never read from a closure)
  const toggle = useMutation({
    mutationFn: (digest: string | null) =>
      vcenterApi.patchRule(
        bindingId,
        r.id,
        digest ? { enabled: true, preview_digest: digest } : { enabled: false },
      ),
    onSuccess: () => {
      setPv(null);
      refresh();
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'preview_required') {
        setPv(null);
        setStalePreview(true);
        refresh();
      }
    },
  });
  const del = useMutation({
    mutationFn: () => vcenterApi.deleteRule(bindingId, r.id),
    onSuccess: refresh,
  });
  const canEnable = !!pv && pv.digest === r.definition_digest;
  const res = r.last_result;
  return (
    <li
      className="grid gap-2 rounded-lg border border-line px-3 py-2.5"
      data-testid="vc-rule"
      data-id={r.id}
      data-enabled={r.enabled}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <bdi dir="auto" className="min-w-0 flex-1 truncate font-medium">
          {r.name}
        </bdi>
        <span
          className={
            r.enabled ? 'text-[13px] font-semibold text-status-up' : 'text-[13px] text-ink-muted'
          }
          data-testid="vc-rule-state"
        >
          {ti(r.enabled ? 's1.rules.on' : 's1.rules.off')}
        </span>
      </div>
      <p className="m-0 text-xs text-ink-muted">
        {r.last_run_at && res
          ? ti('s1.rules.lastRun', {
              time: formatDateTime(r.last_run_at),
              matched: res.matched,
              promoted: res.promoted,
              already: res.already,
              capped: res.capped,
            })
          : ti('s1.rules.never')}
      </p>
      {pv && <PreviewView p={pv} />}
      {stalePreview && (
        <Notice tone="warning" className="text-[13px]">
          <span data-testid="vc-rule-preview-required">{ti('s1.rules.previewRequired')}</span>
        </Notice>
      )}
      {admin && (
        <div className="flex flex-wrap items-center gap-2">
          {!r.enabled && (
            <>
              <Button
                size="sm"
                busy={preview.isPending}
                onClick={() => preview.mutate()}
                data-testid="vc-rule-preview-run"
              >
                {ti('s1.rules.preview')}
              </Button>
              <Button
                size="sm"
                variant="primary"
                disabled={!canEnable}
                busy={toggle.isPending}
                title={canEnable ? undefined : ti('s1.rules.enableHint')}
                onClick={() => pv && toggle.mutate(pv.digest)}
                data-testid="vc-rule-enable"
              >
                {ti('s1.rules.enable')}
              </Button>
            </>
          )}
          {r.enabled && (
            <Button
              size="sm"
              busy={toggle.isPending}
              onClick={() => toggle.mutate(null)}
              data-testid="vc-rule-disable"
            >
              {ti('s1.rules.disable')}
            </Button>
          )}
          <Button size="sm" onClick={onEdit} data-testid="vc-rule-edit">
            {ti('s1.rules.edit')}
          </Button>
          <Button
            size="sm"
            variant="danger"
            onClick={() => setConfirmDelete(true)}
            data-testid="vc-rule-delete"
          >
            {ti('s1.rules.delete')}
          </Button>
          {!r.enabled && !canEnable && (
            <span className="text-xs text-ink-muted">{ti('s1.rules.enableHint')}</span>
          )}
        </div>
      )}
      {!(isApiError(toggle.error) && toggle.error.code === 'preview_required') && (
        <ErrorBox error={toggle.error ?? preview.error} />
      )}
      <ConfirmDialog
        open={confirmDelete}
        title={ti('s1.rules.deleteTitle', { name: r.name })}
        message={ti('s1.rules.deleteBody')}
        confirmLabel={ti('s1.rules.deleteDo')}
        onConfirm={() => {
          setConfirmDelete(false);
          del.mutate();
        }}
        onClose={() => setConfirmDelete(false)}
      />
    </li>
  );
}

export function PromotionRules({ bindingId, admin }: { bindingId: number; admin: boolean }) {
  const ti = useInfraT();
  const q = useQuery({
    queryKey: qkVcenter.rules(bindingId),
    queryFn: () => vcenterApi.rules(bindingId),
  });
  const [editing, setEditing] = useState<PromotionRule | 'new' | null>(null);
  const items = useMemo(() => q.data?.items ?? [], [q.data]);
  return (
    <section className="grid gap-2" data-testid="vc-rules">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="m-0 text-[15px] font-semibold">{ti('s1.rules.title')}</h3>
        {admin && (
          <Button size="sm" onClick={() => setEditing('new')} data-testid="vc-rule-add">
            {ti('s1.rules.add')}
          </Button>
        )}
      </div>
      <p className="m-0 text-[13px] text-ink-muted">{ti('s1.rules.intro')}</p>
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      {q.isSuccess && !items.length && (
        <p className="m-0 text-[13px] text-ink-muted">{ti('s1.rules.none')}</p>
      )}
      <ul className="m-0 grid list-none gap-2 p-0">
        {items.map((r) => (
          <RuleRow
            key={r.id}
            bindingId={bindingId}
            r={r}
            admin={admin}
            onEdit={() => setEditing(r)}
          />
        ))}
      </ul>
      {editing && (
        <RuleForm
          bindingId={bindingId}
          rule={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
        />
      )}
    </section>
  );
}
