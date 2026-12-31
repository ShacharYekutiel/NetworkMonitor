import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router';
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { linksApi, qkLinks, type TemplateChoice } from '../api/links';
import { BindDialog } from './infra/bindings/BindingsTab';
import { DeviceKindLine } from './links/DeviceKindLine';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../api/endpoints';
import type {
  ApplyTemplateResult,
  Confidence,
  Device,
  DeviceTemplate,
  SkippedSensor,
} from '../api/types';
import { isSchema1Template } from '../api/types';
import { useInfraT } from '../i18n/infra';
import {
  applyOptions,
  applySummary,
  describeEntry,
  groupSkipped,
  hasInterfacesEntry,
  l10n,
  skipReasonKey,
  type PortsChoice,
} from '../lib/templates';
import { ApplyPortsSection } from './ApplyPorts';
import { CHECKBOX } from './kit';
import { ApplyReplacesSection } from './ApplyReplaces';
import { CheckIcon, TrashIcon } from './icons';
import {
  DialogProgress,
  DialogProgressFooter,
  useOperationDialog,
} from './operations/OperationDialog';
import {
  applyResultFromItems,
  ResultsCapped,
  useOperationResults,
} from './operations/OperationResults';
import type { Operation } from '../api/operations';
import { Button, cx, ErrorBox, Field, Loading, Modal, Notice, Select, TAG, TAG_TONE } from './ui';
import { IncludedList, treeEntries } from './templates/Includes';

/**
 * The templates the "Apply template" flows offer (apply dialog, device page, discovery import): the
 * schema-1 ones. [infra-F0] While an infra area is ON the list also carries schema-2 service templates
 * (api.md: exactly `ServiceTemplateListItem`, no `entries` / `match` / `priority`); those are bound
 * (device › Templates › bind), never applied, and offering them here blanked the page on the owner's
 * "VMware vCenter Server" (`tpl.entries.some` on undefined). The Templates page reads the full list.
 */
export function useDeviceTemplates() {
  return useQuery({
    queryKey: qk.deviceTemplates,
    queryFn: endpoints.deviceTemplates,
    staleTime: Infinity,
    select: (d) => d.items.filter(isSchema1Template).sort((a, b) => b.priority - a.priority),
  });
}

/** [2b-2] The full response (items + library status) of GET /api/device-templates. */
export function useTemplateLibrary() {
  return useQuery({
    queryKey: qk.deviceTemplates,
    queryFn: endpoints.deviceTemplates,
    staleTime: Infinity,
  });
}

const CONFIDENCE_TONE: Record<Confidence, string> = {
  high: 'bg-status-up-soft text-status-up',
  medium: 'bg-status-warning-soft text-status-warning',
  low: 'bg-status-warning-soft text-status-warning',
};

/** [2b-2] Confidence chip of a template entry. */
export function ConfidenceChip({ confidence }: { confidence: Confidence }) {
  const { t } = useTranslation();
  return (
    <span
      title={t('templates.confidenceTitle')}
      className={cx(TAG, 'shrink-0', CONFIDENCE_TONE[confidence] ?? CONFIDENCE_TONE.low)}
    >
      {t(`confidence.${confidence}`)}
    </span>
  );
}

/** [2b-2] Verified (green) / Unverified (gray, tooltip = verified_note) badge. */
export function VerifiedBadge({
  tpl,
}: {
  tpl: Pick<DeviceTemplate, 'verified' | 'verified_note'>;
}) {
  const { t } = useTranslation();
  const ok = tpl.verified === true;
  return (
    <span
      title={tpl.verified_note || (ok ? undefined : t('templates.unverifiedHint'))}
      className={cx(TAG, ok ? TAG_TONE.up : TAG_TONE.neutral)}
    >
      {ok && <CheckIcon size={11} />}
      {ok ? t('templates.verified') : t('templates.unverified')}
    </span>
  );
}

/** Native select of templates with localized names (explicit colours via the base Select). */
export function TemplateSelect({
  templates,
  value,
  onChange,
  className,
  suggested,
  ariaLabel,
  placeholder,
}: {
  templates: DeviceTemplate[];
  value: string;
  onChange: (id: string) => void;
  className?: string;
  suggested?: string;
  ariaLabel?: string;
  /** [1.7.0] shown (not choosable) while nothing is chosen (`value` "") */
  placeholder?: string;
}) {
  const { t, i18n } = useTranslation();
  const known = templates.some((x) => x.id === value);
  return (
    <Select
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className={className}
      aria-label={ariaLabel ?? t('templates.template')}
    >
      {placeholder && !value && (
        <option value="" disabled>
          {placeholder}
        </option>
      )}
      {!known && value && <option value={value}>{value}</option>}
      {templates.map((tpl) => (
        <option key={tpl.id} value={tpl.id}>
          {l10n(tpl.name, i18n.language)}
          {tpl.id === suggested ? ` (${t('templates.suggested')})` : ''}
        </option>
      ))}
    </Select>
  );
}

/** [1.10 fix] the messages of a skipped entry the API gives in a fixed form, translated */
const DUPLICATE_KEPT = /^Duplicate of sensor #(\d+), changed by a user: not removed$/;
function SkipMessage({ message }: { message: string }) {
  const { t } = useTranslation();
  if (message === 'Renamed') return <>{t('templates.renamed')}</>;
  if (message === 'Followed its row') return <>{t('templates.followedRow')}</>;
  if (message === 'No longer present on the device: paused') return <>{t('templates.rowGone')}</>;
  if (message === 'Present on the device again: resumed') return <>{t('templates.rowBack')}</>;
  if (message.startsWith('Its row is at another index now')) {
    return <>{t('templates.notFollowed')}</>;
  }
  const dup = DUPLICATE_KEPT.exec(message);
  if (dup) return <>{t('templates.duplicateKept', { id: dup[1] })}</>;
  return <bdi dir="ltr">{message}</bdi>;
}

/** Skipped template entries, grouped by translated reason. */
export function SkippedList({ skipped, compact }: { skipped: SkippedSensor[]; compact?: boolean }) {
  const { t } = useTranslation();
  if (!skipped.length) return null;
  return (
    <div className={cx('space-y-2', compact && 'text-xs')}>
      {groupSkipped(skipped).map((g) => (
        <div key={g.reason}>
          <div
            className={cx(
              'font-medium',
              g.reason === 'exists' || g.reason === 'not_applicable'
                ? 'text-ink-muted'
                : 'text-status-warning',
            )}
          >
            {t(skipReasonKey(g.reason))} ({g.items.length})
          </div>
          <ul className="ms-4 list-disc space-y-0.5 text-ink-muted">
            {g.items.map((s, i) => (
              <li key={`${s.name}-${i}`}>
                <bdi dir="auto">{s.name}</bdi>{' '}
                <span className="text-ink-muted">({t(`sensorType.${s.type}`)})</span>
                {s.message && (
                  <span className="text-ink-muted">
                    {' '}
                    — <SkipMessage message={s.message} />
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

export function ApplyResultView({ result }: { result: ApplyTemplateResult }) {
  const { t } = useTranslation();
  const sum = applySummary(result);
  // [1.11 H7] a parent's apply: each item says which template of the tree made it
  const nested = !!result.includes?.length;
  return (
    <div className="space-y-3 text-sm" data-testid="apply-result">
      <Notice tone={sum.created ? 'success' : 'info'}>
        {t('templates.applySummary', {
          created: sum.created,
          skipped: sum.skipped,
          existing: sum.existing,
        })}
      </Notice>
      {result.created.length > 0 && (
        <div>
          <div className="mb-1 font-medium">{t('templates.createdTitle')}</div>
          <ul className="space-y-0.5">
            {result.created.map((c) => (
              <li key={c.sensor_id} className="flex items-center gap-1.5">
                <CheckIcon size={14} className="shrink-0 text-status-up" />
                <Link to={`/sensors/${c.sensor_id}`} className="text-accent-ink hover:underline">
                  <bdi dir="auto">{c.name}</bdi>
                </Link>
                <span className="text-ink-muted">({t(`sensorType.${c.type}`)})</span>
                {nested && c.template_id && (
                  <code dir="ltr" className="text-xs text-ink-muted" data-testid="apply-from">
                    {c.template_id}
                  </code>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      {nested && (
        <div data-testid="apply-includes">
          <div className="mb-1 font-medium">{t('templates.includes.resultTitle')}</div>
          <ul className="space-y-0.5">
            {result.includes!.map((x) => (
              <li key={x.template_id} data-include={x.template_id}>
                <code dir="ltr">{x.template_id}</code>{' '}
                <span className="text-ink-muted">
                  {x.linked === 'own'
                    ? t('templates.includes.resultOwn', { created: x.created })
                    : t('templates.includes.resultChild', {
                        created: x.created,
                        parent: x.parent_template_id,
                      })}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {!!result.replaced?.length && (
        <div data-testid="apply-replaced">
          <div className="mb-1 font-medium text-status-down">
            {t('applyReplaces.resultTitle', { count: result.replaced.length })}
          </div>
          <ul className="space-y-0.5">
            {result.replaced.map((r) => (
              <li key={r.sensor_id} className="flex items-center gap-1.5">
                <TrashIcon size={13} className="shrink-0 text-status-down" />
                <bdi dir="auto">{r.name}</bdi>
                <span className="text-ink-muted">({t(`sensorType.${r.type}`)})</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {!!result.removed?.length && (
        <div data-testid="apply-removed">
          <div className="mb-1 font-medium text-status-down">
            {t('applyPorts.removedTitle', { count: result.removed.length })}
          </div>
          <ul className="space-y-0.5">
            {result.removed.map((r) => (
              <li key={r.sensor_id} className="flex items-center gap-1.5">
                <TrashIcon size={13} className="shrink-0 text-status-down" />
                <bdi dir="auto">{r.name}</bdi>
              </li>
            ))}
          </ul>
        </div>
      )}
      {result.skipped.length > 0 && (
        <div>
          <div className="mb-1 font-medium">{t('templates.skippedTitle')}</div>
          <SkippedList skipped={result.skipped} />
        </div>
      )}
    </div>
  );
}

/** [ops] The result of a template.apply operation: the same summary from its counters. */
export function ApplyCountersView({ counters }: { counters: Record<string, number> }) {
  const { t } = useTranslation();
  const created = counters.created ?? 0;
  const removed = counters.removed ?? 0;
  return (
    <div className="space-y-2 text-sm" data-testid="apply-result">
      <Notice tone={created ? 'success' : 'info'}>
        {t('templates.applySummary', {
          created,
          skipped: counters.skipped ?? 0,
          existing: counters.exists ?? 0,
        })}
      </Notice>
      {removed > 0 && (
        <p className="m-0 text-status-down">{t('applyPorts.removedTitle', { count: removed })}</p>
      )}
    </div>
  );
}

/**
 * [ops] The result of a finished template.apply operation: the old lists (sensor links, replaced,
 * removed, skipped) rebuilt from its result items; the counters when no item was kept.
 */
export function ApplyOperationResult({ op }: { op: Operation }) {
  const q = useOperationResults(op);
  if (op.results_stored === 0) return <ApplyCountersView counters={op.counters} />;
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorBox error={q.error} />;
  return (
    <div className="space-y-2">
      <ResultsCapped op={op} />
      <ApplyResultView result={applyResultFromItems(op, q.data ?? [])} />
    </div>
  );
}

/**
 * [1.11 stage B] The templates by kind (`GET /api/devices/{id}/templates`): recommended first, then
 * the rest that fit, then (with "Show all") the others — both schemas in one list.
 */
function ChoiceSelect({
  items,
  value,
  onChange,
  suggested,
}: {
  items: TemplateChoice[];
  value: string;
  onChange: (id: string) => void;
  suggested?: string;
}) {
  const { t, i18n } = useTranslation();
  const name = (x: TemplateChoice) =>
    typeof x.name === 'string' ? x.name : l10n(x.name, i18n.language);
  const groups = [
    { key: 'rec', label: t('links.tpl.groupRecommended'), xs: items.filter((x) => x.recommended) },
    {
      key: 'fit',
      label: t('links.tpl.groupFits'),
      xs: items.filter((x) => !x.recommended && x.fits),
    },
    { key: 'other', label: t('links.tpl.groupOther'), xs: items.filter((x) => !x.fits) },
  ].filter((g) => g.xs.length);
  const option = (x: TemplateChoice) => (
    <option key={x.id} value={x.id}>
      {name(x)}
      {x.id === suggested
        ? ` (${t('templates.suggested')})`
        : x.recommended
          ? ` (${t('links.tpl.recommended')})`
          : ''}
    </option>
  );
  return (
    <Select
      value={value}
      onChange={(e) => onChange(e.target.value)}
      aria-label={t('templates.template')}
      data-testid="tpl-choice"
    >
      {!value && (
        <option value="" disabled>
          {t('templates.choosePlaceholder')}
        </option>
      )}
      {groups.length === 1
        ? groups[0].xs.map(option)
        : groups.map((g) => (
            <optgroup key={g.key} label={g.label}>
              {g.xs.map(option)}
            </optgroup>
          ))}
    </Select>
  );
}

/** "Why: best match for this device, same vendor" — the reason codes in words. */
function WhyLine({ choice }: { choice: TemplateChoice }) {
  const { t } = useTranslation();
  if (!choice.why.length) return null;
  return (
    <p className="m-0 text-xs text-ink-muted" data-testid="tpl-why">
      {t('links.tpl.why', {
        reasons: choice.why
          .map((w) => t(`links.tpl.whyCode.${w}`, { defaultValue: '' }))
          .filter(Boolean)
          .join(', '),
      })}
    </p>
  );
}

export function ApplyTemplateModal({
  open,
  onClose,
  device,
  initialTemplate,
}: {
  open: boolean;
  onClose: () => void;
  device: Device;
  /** [2b-1] preselected template (e.g. the identity's suggestion) */
  initialTemplate?: string;
}) {
  const { t, i18n } = useTranslation();
  const qc = useQueryClient();
  const templates = useDeviceTemplates();
  const library = useTemplateLibrary();
  const hasService = !!library.data?.items.some((x) => !isSchema1Template(x));
  const ti = useInfraT();
  const [id, setId] = useState('');
  const tpl = useMemo(() => templates.data?.find((x) => x.id === id), [templates.data, id]);
  // [1.11 stage B] the one Templates entry point: the templates by the device's kind, both schemas
  // (recommended first, "Show all" = ?all=1). A server without the list → the 1.10 list (schema 1).
  const [showAll, setShowAll] = useState(false);
  const byKind = useQuery({
    queryKey: qkLinks.templates(device.id, showAll),
    queryFn: () => linksApi.templates(device.id, showAll),
    enabled: open,
    retry: false,
    // "Show all" keeps this device's list on screen while the longer one loads
    placeholderData: (prev, prevQuery) =>
      prevQuery?.queryKey[2] === device.id ? keepPreviousData(prev) : undefined,
  });
  const kindList = !byKind.error && Array.isArray(byKind.data?.items) ? byKind.data!.items : null;
  const choice = kindList?.find((x) => x.id === id);
  const service = choice?.schema === 2;
  // a service template is linked with its parameters and preview: the bind dialog, then
  const [binding, setBinding] = useState<string | null>(null);
  // [1.3] ports of the template's snmp_interfaces entry
  // [1.11 H7] of the whole tree: an included template may own the snmp_interfaces entry
  const withPorts = hasInterfacesEntry(tpl ? { entries: treeEntries(tpl, templates.data) } : tpl);
  const [portsChoice, setChoice] = useState<PortsChoice>('important');
  const [picked, setPicked] = useState<Set<number> | null>(null);
  const [removeUnselected, setRemoveUnselected] = useState(false);
  // [template-switch] sensors this template replaces, ticked for deletion
  const [replacePick, setReplacePick] = useState<Set<number> | null>(null);
  // A new template (or reopening) resets the per-template choices. This is done while
  // rendering, not in an effect: an effect runs only after the commit that already shows
  // the new template's Ports section, so a click on it in between was silently undone.
  const [choicesFor, setChoicesFor] = useState({ id, open });
  if (choicesFor.id !== id || choicesFor.open !== open) {
    setChoicesFor({ id, open });
    setChoice('important');
    setPicked(null);
    setRemoveUnselected(false);
    setReplacePick(null);
  }

  // The device's identity suggestion (Identify / discovery), when the list has it.
  const suggestion = device.identity?.suggested_template || undefined;
  useEffect(() => {
    if (!open) return;
    // Each opening starts from the caller's template, else the suggestion / first (below).
    setId(initialTemplate ?? '');
    setShowAll(false);
    setBinding(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  useEffect(() => {
    if (id || !templates.data?.length) return;
    // Opened without a template (the device page's "Apply template", the tree menu): the
    // suggested template when there is one. [1.7.0] Without a suggestion nothing is preselected
    // (the first of the list is an arbitrary guess): the admin chooses, Apply waits for it.
    const suggested = templates.data.find((x) => x.id === suggestion);
    if (suggested) setId(suggested.id);
  }, [templates.data, id, suggestion]);
  // [1.11 stage B] the chosen (caller's / suggested) template does not fit the kind: show all
  useEffect(() => {
    if (!open || !id || showAll || !kindList || kindList.some((x) => x.id === id)) return;
    if (templates.data?.some((x) => x.id === id)) setShowAll(true);
  }, [open, id, showAll, kindList, templates.data]);

  // [ops] one template.apply operation (live progress, "Continue in background"); the old
  // onSuccess invalidations run when it finishes
  const apply = useOperationDialog(open, () => {
    void qc.invalidateQueries({ queryKey: ['sensors'] });
    void qc.invalidateQueries({ queryKey: qk.device(device.id) });
    void qc.invalidateQueries({ queryKey: qk.tree });
    void qc.invalidateQueries({ queryKey: ['apply-interfaces', device.id] });
    void qc.invalidateQueries({ queryKey: ['apply-replaces', device.id] });
    void qc.invalidateQueries({ queryKey: ['links'] });
  });
  const start = () => {
    const replaceIds = [...(replacePick ?? [])].sort((a, b) => a - b);
    const opts = {
      ...(withPorts ? applyOptions(portsChoice, picked ?? new Set(), removeUnselected) : {}),
      ...(replaceIds.length ? { remove_sensor_ids: replaceIds } : {}),
    };
    apply.run('template.apply', { device_id: device.id, template_id: id, ...opts });
  };

  return (
    <>
      <Modal
        open={open && !binding}
        onClose={onClose}
        title={apply.op ? t('templates.resultTitle', { name: device.name }) : t('templates.apply')}
        wide
        footer={
          apply.op ? (
            <DialogProgressFooter onClose={onClose} />
          ) : (
            <>
              <Button onClick={onClose}>{t('common.cancel')}</Button>
              {service ? (
                <Button variant="primary" onClick={() => setBinding(id)} data-testid="tpl-continue">
                  {t('links.tpl.continue')}
                </Button>
              ) : (
                <Button
                  variant="primary"
                  busy={apply.pending}
                  disabled={!tpl || (withPorts && portsChoice === 'choose' && picked === null)}
                  onClick={start}
                >
                  {t('templates.applyButton')}
                </Button>
              )}
            </>
          )
        }
      >
        {apply.op ? (
          <DialogProgress
            dialog={apply}
            onClose={onClose}
            resultText={(op) => <ApplyOperationResult op={op} />}
          />
        ) : (
          <div className="space-y-3">
            {!byKind.error && <DeviceKindLine deviceId={device.id} />}
            {(templates.isLoading || (byKind.isLoading && !byKind.error)) && <Loading />}
            <ErrorBox error={templates.error} />
            {kindList && templates.data && (
              <div className="grid gap-1.5">
                <Field label={t('templates.template')}>
                  <ChoiceSelect
                    items={kindList}
                    value={id}
                    onChange={setId}
                    suggested={suggestion}
                  />
                </Field>
                <label className="inline-flex cursor-pointer items-center gap-2 text-[14px]">
                  <input
                    type="checkbox"
                    className={CHECKBOX}
                    checked={showAll}
                    onChange={(e) => setShowAll(e.target.checked)}
                    data-testid="tpl-show-all"
                  />
                  <span>{t('links.tpl.showAll')}</span>
                </label>
                {!kindList.length && (
                  <p className="m-0 text-xs text-ink-muted" data-testid="tpl-none-fit">
                    {t('links.tpl.noneFit')}
                  </p>
                )}
                {choice && <WhyLine choice={choice} />}
                {!!choice?.links.length && (
                  <p className="m-0 text-xs text-ink-muted" data-testid="tpl-already-linked">
                    {t('links.tpl.alreadyLinked')}
                  </p>
                )}
              </div>
            )}
            {service && choice && (
              <div
                className="rounded-md bg-surface-sunken p-3 text-sm ring-1 ring-inset ring-line"
                data-testid="tpl-service"
              >
                <div className="mb-1 text-xs font-medium text-ink-muted">
                  {t('links.tpl.schema.2')}
                </div>
                {choice.description && (
                  <p className="m-0 text-ink">
                    {typeof choice.description === 'string'
                      ? choice.description
                      : l10n(choice.description, i18n.language)}
                  </p>
                )}
                <p className="mt-2 text-xs text-ink-muted">{t('links.tpl.serviceNext')}</p>
              </div>
            )}
            {!kindList && !(byKind.isLoading && !byKind.error) && templates.data && (
              <Field label={t('templates.template')}>
                <TemplateSelect
                  templates={templates.data}
                  value={id}
                  onChange={setId}
                  suggested={suggestion}
                  placeholder={t('templates.choosePlaceholder')}
                />
              </Field>
            )}
            {/* [infra-F0] service templates are listed while an infra area is ON, but bound, not applied
              (the 1.10 list; the list by kind offers them, linked through the bind dialog) */}
            {!kindList && hasService && (
              <p className="m-0 text-xs text-ink-muted" data-testid="apply-service-hint">
                {ti('f0.applyServiceHint', { tab: ti('f0.tab.bindings'), bind: ti('f0.bind.add') })}
              </p>
            )}
            {tpl && !service && (
              <div className="rounded-md bg-surface-sunken p-3 text-sm ring-1 ring-inset ring-line">
                <p className="text-ink">{l10n(tpl.description, i18n.language)}</p>
                <div className="mt-2 text-xs font-medium text-ink-muted">
                  {t('templates.creates')}
                </div>
                <ul className="ms-4 mt-1 list-disc text-xs text-ink-muted">
                  {tpl.entries.map((e, i) => (
                    <li key={i}>
                      <bdi dir="auto">{describeEntry(e, i18n.language, t)}</bdi>
                    </li>
                  ))}
                </ul>
                <IncludedList tpl={tpl} all={templates.data} compact />
                {tpl.requires_snmp && (
                  <p className="mt-2 text-xs text-ink-muted">
                    {t('sensors.requiresSnmp', {
                      source: t(`snmp.source.${device.effective_snmp_source}`),
                    })}
                  </p>
                )}
              </div>
            )}
            {tpl && !service && withPorts && (
              <ApplyPortsSection
                deviceId={device.id}
                templateId={tpl.id}
                choice={portsChoice}
                onChoice={setChoice}
                picked={picked}
                onPicked={setPicked}
                remove={removeUnselected}
                onRemove={setRemoveUnselected}
              />
            )}
            {tpl && !service && (
              <ApplyReplacesSection
                deviceId={device.id}
                templateId={tpl.id}
                picked={replacePick}
                onPicked={setReplacePick}
                templates={templates.data}
              />
            )}
            {!service && <p className="text-xs text-ink-muted">{t('templates.applyHint')}</p>}
            {apply.pending && <p className="text-xs text-ink-muted">{t('templates.applying')}</p>}
            <ErrorBox error={apply.shownError} />
          </div>
        )}
      </Modal>
      {binding && (
        <BindDialog
          deviceId={device.id}
          initialTemplate={binding}
          viaLinks
          onClose={() => {
            setBinding(null);
            onClose();
          }}
        />
      )}
    </>
  );
}
