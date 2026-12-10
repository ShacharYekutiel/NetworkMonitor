// [1.8.0] The alert-rule scope editor: all sensors, or a chosen set built from sensor types,
// groups (a group covers everything below it), devices and specific sensors, with a live preview.
import { useMemo, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../../api/endpoints';
import type { AlertRule, AlertRuleScope, ScopePreview, TreeGroup } from '../../api/types';
import { SENSOR_TYPES } from '../../api/types';
import { useTree } from '../../hooks/queries';
import {
  countMatches,
  flattenSensors,
  matchesQuery,
  scopeFromRule,
  scopeHasNoChoice,
  scopeSummary,
  scopeToInput,
  typesInTree,
  type FlatSensor,
  type ScopeNames,
} from '../../lib/ruleScope';
import { allDevices, flattenGroups } from '../../lib/tree';
import { ChevronIcon } from '../icons';
import { StatusDot } from '../Status';
import { CHECKBOX, OptionCard, ToggleChip } from '../kit';
import { SearchMultiPicker, type PickerOption } from '../SearchMultiPicker';
import { cx, ErrorBox, FieldGroup, Input, Notice, Spinner, TAG, TAG_TONE } from '../ui';
import { useDebounced } from './ExistingProblems';

/** The tree, flattened once for the pickers, the names and the local count. */
export function useScopeData() {
  const tree = useTree();
  return useMemo(() => {
    const groups = tree.data?.groups ?? [];
    const sensors = flattenSensors(groups);
    const groupRows = flattenGroups(groups);
    const devices = allDevices(groups);
    const groupName = new Map(groupRows.map(({ group }) => [group.id, group.name]));
    const deviceName = new Map(devices.map(({ device }) => [device.id, device.name]));
    const sensorName = new Map(
      sensors.map((x) => [x.sensor.id, `${x.device.name} / ${x.sensor.name}`]),
    );
    const names: ScopeNames = {
      group: (id) => groupName.get(id),
      device: (id) => deviceName.get(id),
      sensor: (id) => sensorName.get(id),
    };
    return { loaded: !!tree.data, groups, sensors, groupRows, devices, names };
  }, [tree.data]);
}

/** "Configuration backup sensors in Switches (42 sensors)" for a rule row; a warning when empty. */
export function RuleScopeSummary({ rule }: { rule: AlertRule }) {
  const { t } = useTranslation();
  const { names } = useScopeData();
  const scope = scopeFromRule(rule);
  const text = scopeSummary(t, scope, names);
  const count = rule.matched_sensor_count;
  const empty =
    scope.mode === 'selected' &&
    (rule.scope_empty === true || count === 0 || scopeHasNoChoice(scope));
  return (
    <span className="inline-flex flex-wrap items-center gap-x-1.5" data-testid="rule-scope">
      <bdi dir="auto">{text}</bdi>
      {count !== undefined && !empty && (
        <span className="whitespace-nowrap">({t('ruleScope.count', { count })})</span>
      )}
      {empty && (
        <span className={cx(TAG, TAG_TONE.warning)} data-testid="rule-scope-empty">
          {t('ruleScope.matchesNothing')}
        </span>
      )}
    </span>
  );
}

function GroupPicker({
  rows,
  value,
  onChange,
}: {
  rows: { group: TreeGroup; depth: number }[];
  value: number[];
  onChange: (v: number[]) => void;
}) {
  const { t } = useTranslation();
  const [q, setQ] = useState('');
  // groups under a chosen group are covered already: shown ticked and locked
  const covered = useMemo(() => {
    const out = new Set<number>();
    const walk = (g: TreeGroup, inside: boolean) => {
      if (inside) out.add(g.id);
      for (const c of g.children) walk(c, inside || value.includes(g.id));
    };
    for (const { group, depth } of rows) if (depth === 0) walk(group, false);
    return out;
  }, [rows, value]);
  const path = useMemo(() => {
    const parent = new Map<number, number | null>(
      rows.map(({ group }) => [group.id, group.parent_id]),
    );
    const name = new Map(rows.map(({ group }) => [group.id, group.name]));
    return (id: number) => {
      const out: string[] = [];
      for (let p = parent.get(id) ?? null; p != null; p = parent.get(p) ?? null)
        out.unshift(name.get(p) ?? '');
      return out.join(' / ');
    };
  }, [rows]);
  const LIMIT = 200;
  const shown = q.trim() ? rows.filter(({ group }) => matchesQuery(q, group.name)) : rows;
  if (!rows.length)
    return <p className="m-0 text-[13px] text-ink-muted">{t('ruleScope.nothingToPick')}</p>;
  return (
    <div className="grid gap-2">
      {rows.length > 8 && (
        <Input
          type="search"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder={t('ruleScope.searchGroups')}
          aria-label={t('ruleScope.searchGroups')}
        />
      )}
      <ul
        className="m-0 max-h-52 list-none space-y-0.5 overflow-y-auto rounded-lg p-2 ring-1 ring-inset ring-line"
        data-testid="scope-groups"
      >
        {shown.slice(0, LIMIT).map(({ group, depth }) => {
          const on = value.includes(group.id);
          const inherited = covered.has(group.id);
          const p = q.trim() ? path(group.id) : '';
          return (
            <li key={group.id} style={{ paddingInlineStart: q.trim() ? 0 : depth * 16 }}>
              <label
                className={cx(
                  'inline-flex max-w-full cursor-pointer items-center gap-2 py-0.5 text-[14px]',
                  inherited && !on && 'cursor-default text-ink-muted',
                )}
              >
                <input
                  type="checkbox"
                  className={CHECKBOX}
                  checked={on || inherited}
                  disabled={inherited && !on}
                  onChange={(e) =>
                    onChange(
                      e.target.checked ? [...value, group.id] : value.filter((x) => x !== group.id),
                    )
                  }
                />
                <bdi dir="auto" className="truncate">
                  {group.name}
                </bdi>
                {p && <span className="truncate text-xs text-ink-muted">({p})</span>}
                {inherited && !on && <span className="text-xs">{t('ruleScope.groupCovered')}</span>}
              </label>
            </li>
          );
        })}
        {shown.length > LIMIT && (
          <li className="pt-1 text-xs text-ink-muted">
            {t('ruleScope.showingOf', { shown: LIMIT, count: shown.length })}
          </li>
        )}
        {!shown.length && <li className="text-[13px] text-ink-muted">{t('ruleScope.noMatch')}</li>}
      </ul>
    </div>
  );
}

export type ScopePreviewState = {
  /** the server's answer (kept while a newer scope loads); a scope with no choice is 0 at once */
  data: ScopePreview | undefined;
  loading: boolean;
  error: unknown;
  /** the server's count for exactly the current scope (undefined while debouncing or loading) */
  currentCount: number | undefined;
};

/** The debounced preview of a scope (POST /api/alert-rules/scope-preview). */
export function useScopePreview(scope: AlertRuleScope, enabled = true): ScopePreviewState {
  const input = scopeToInput(scope);
  const body = useDebounced(input);
  const none = scopeHasNoChoice(body);
  const q = useQuery({
    queryKey: qk.scopePreview(body),
    queryFn: () => endpoints.alertRuleScopePreview(body),
    enabled: enabled && !none,
    placeholderData: keepPreviousData,
  });
  const data: ScopePreview | undefined = none
    ? { matched_sensor_count: 0, scope_empty: true, sensors: [], truncated: false }
    : q.data;
  const current = JSON.stringify(input) === JSON.stringify(body);
  const settled = none || (q.isSuccess && !q.isPlaceholderData && !q.isFetching);
  return {
    data,
    loading: !none && q.isFetching,
    error: none ? null : q.error,
    currentCount: current && settled ? data?.matched_sensor_count : undefined,
  };
}

/** The preview: "Applies to N sensors", the first matches on request, a warning at 0. */
function ScopePreviewBox({
  preview,
  localCount,
}: {
  preview: ScopePreviewState;
  localCount: number;
}) {
  const { t } = useTranslation();
  const [list, setList] = useState(false);
  const { data, loading, error } = preview;
  if (error) return <ErrorBox error={error} />;
  const count = data?.matched_sensor_count ?? localCount;
  if (count === 0 && !loading)
    return (
      <Notice tone="warning">
        <div data-testid="scope-empty" role="status">
          <b className="block">{t('ruleScope.emptyTitle')}</b>
          <span className="text-[13.5px]">{t('ruleScope.emptyHint')}</span>
        </div>
      </Notice>
    );
  return (
    <div className="rounded-lg bg-chip px-3 py-2" data-testid="scope-preview">
      <div className="flex flex-wrap items-center gap-2">
        <span role="status" className="text-[14px] font-semibold" data-testid="scope-count">
          {t('ruleScope.appliesTo', { count })}
        </span>
        {loading && <Spinner />}
        {!!data?.sensors.length && (
          <button
            type="button"
            className="ms-auto inline-flex items-center gap-1 text-[13px] font-medium text-accent-ink hover:underline"
            aria-expanded={list}
            onClick={() => setList((x) => !x)}
          >
            <ChevronIcon
              size={12}
              className={
                list ? 'rotate-90 transition-transform' : 'transition-transform rtl:rotate-180'
              }
            />
            {list ? t('ruleScope.hideList') : t('ruleScope.showList')}
          </button>
        )}
      </div>
      {list && data && data.sensors.length > 0 && (
        <>
          <ul
            className="m-0 mt-2 max-h-52 list-none space-y-0.5 overflow-y-auto p-0 text-[13px]"
            data-testid="scope-preview-list"
            aria-label={t('ruleScope.previewList')}
          >
            {data.sensors.map((it) => (
              <li key={it.sensor_id} className="flex min-w-0 items-center gap-2">
                <StatusDot status={it.status} />
                <bdi dir="auto" className="min-w-0 truncate">
                  {it.device_name} / {it.sensor_name}
                </bdi>
                <span className="shrink-0 text-xs text-ink-muted">
                  {t(`sensorType.${it.sensor_type}`)}
                </span>
              </li>
            ))}
          </ul>
          {data.matched_sensor_count > data.sensors.length && (
            <p className="m-0 mt-1 text-xs text-ink-muted">
              {t('ruleScope.andMore', { count: data.matched_sensor_count - data.sensors.length })}
            </p>
          )}
        </>
      )}
    </div>
  );
}

export function RuleScopeField({
  value,
  onChange,
  preview,
}: {
  value: AlertRuleScope;
  onChange: (v: AlertRuleScope) => void;
  /** useScopePreview(value), owned by the form (it also decides the save check) */
  preview: ScopePreviewState;
}) {
  const { t } = useTranslation();
  const data = useScopeData();
  const set = (p: Partial<AlertRuleScope>) => onChange({ ...value, ...p });
  const types = useMemo(() => typesInTree(data.sensors, SENSOR_TYPES), [data.sensors]);
  // a type chosen earlier that no sensor has now stays visible (so it can be removed)
  const typeRows = useMemo(() => {
    const have = new Set(types.map((x) => x.type));
    return [
      ...types,
      ...value.sensor_types.filter((x) => !have.has(x)).map((type) => ({ type, count: 0 })),
    ];
  }, [types, value.sensor_types]);
  const deviceOptions: PickerOption[] = useMemo(
    () =>
      data.devices
        .map(({ device, group }) => ({
          id: device.id,
          label: device.name,
          hint: `${device.host} · ${group.name}`,
        }))
        .sort((a, b) => a.label.localeCompare(b.label)),
    [data.devices],
  );
  const sensorOptions: PickerOption[] = useMemo(
    () =>
      data.sensors
        .map((x: FlatSensor) => ({
          id: x.sensor.id,
          label: `${x.device.name} / ${x.sensor.name}`,
          hint: t(`sensorType.${x.sensor.type}`),
          search: x.device.host,
        }))
        .sort((a, b) => a.label.localeCompare(b.label)),
    [data.sensors, t],
  );
  const localCount = useMemo(() => countMatches(value, data.sensors), [value, data.sensors]);

  return (
    <FieldGroup label={t('rules.scope')} help="help.alertRule.scope">
      <div className="grid gap-3" data-testid="rule-scope-field">
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <OptionCard
            name="rule-scope-mode"
            value="all"
            checked={value.mode === 'all'}
            onChange={() => set({ mode: 'all' })}
            title={t('ruleScope.modeAll')}
            hint={t('ruleScope.modeAllHint')}
          />
          <OptionCard
            name="rule-scope-mode"
            value="selected"
            checked={value.mode === 'selected'}
            onChange={() => set({ mode: 'selected' })}
            title={t('ruleScope.modeSelected')}
            hint={t('ruleScope.modeSelectedHint')}
          />
        </div>
        {value.mode === 'selected' && (
          <div className="grid gap-4 rounded-lg p-3 ring-1 ring-inset ring-line">
            <p className="m-0 text-[13px] text-ink-muted" data-testid="scope-explain">
              {t('ruleScope.explain')}
            </p>
            <FieldGroup
              label={t('ruleScope.types')}
              hint={t('ruleScope.typesHint')}
              help="help.alertRule.scopeTypes"
            >
              {typeRows.length ? (
                <div className="flex flex-wrap gap-2" data-testid="scope-types">
                  {typeRows.map(({ type, count }) => (
                    <ToggleChip
                      key={type}
                      label={
                        <>
                          {t(`sensorType.${type}`)}
                          <span className="text-xs opacity-70" aria-hidden="true">
                            {count}
                          </span>
                        </>
                      }
                      checked={value.sensor_types.includes(type)}
                      onChange={(v) =>
                        set({
                          sensor_types: v
                            ? [...value.sensor_types, type]
                            : value.sensor_types.filter((x) => x !== type),
                        })
                      }
                    />
                  ))}
                </div>
              ) : (
                <p className="m-0 text-[13px] text-ink-muted">{t('ruleScope.nothingToPick')}</p>
              )}
            </FieldGroup>
            <FieldGroup
              label={t('ruleScope.groups')}
              hint={t('ruleScope.groupsHint')}
              help="help.alertRule.scopeGroups"
            >
              <GroupPicker
                rows={data.groupRows}
                value={value.group_ids}
                onChange={(group_ids) => set({ group_ids })}
              />
            </FieldGroup>
            <FieldGroup label={t('ruleScope.devices')} help="help.alertRule.scopeDevices">
              <SearchMultiPicker
                label={t('ruleScope.devices')}
                options={deviceOptions}
                value={value.device_ids}
                onChange={(device_ids) => set({ device_ids })}
                placeholder={t('ruleScope.searchDevices')}
                labelOf={(id) => data.names.device(id)}
                testId="scope-devices"
              />
            </FieldGroup>
            <FieldGroup
              label={t('ruleScope.specificSensors')}
              hint={t('ruleScope.specificHint')}
              help="help.alertRule.scopeSensors"
            >
              <SearchMultiPicker
                label={t('ruleScope.specificSensors')}
                options={sensorOptions}
                value={value.sensor_ids}
                onChange={(sensor_ids) => set({ sensor_ids })}
                placeholder={t('ruleScope.searchSensors')}
                labelOf={(id) => data.names.sensor(id)}
                testId="scope-sensors"
              />
            </FieldGroup>
          </div>
        )}
        <ScopePreviewBox preview={preview} localCount={localCount} />
      </div>
    </FieldGroup>
  );
}
