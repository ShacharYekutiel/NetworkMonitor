// [dash-D1] The variables bar above a dashboard: one picker per variable (device / group), the
// viewer's choice kept in the account (`dashvars.<id>`). On a phone it collapses into one
// "Filters" button opening a sheet (architecture § IT.2.3 "Phone").
import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { infraApi } from '../../api/infra';
import { useTranslation } from 'react-i18next';
import type { DashboardData, DashVariable } from '../../api/dashboards';
import type { TreeGroup } from '../../api/types';
import { useTree } from '../../hooks/queries';
import { useInfraT } from '../../i18n/infra';
import { allDevices, findGroup, flattenGroups } from '../../lib/tree';
import { Button, Field, Modal, Select } from '../ui';
import { l10n } from './widgetUtil';
import { BindingListPicker, useBindingList } from './pickers/BindingListPicker';

export type VarOption = { id: number; label: string; depth: number };

/**
 * [infra-F0] IT-X21: a binding variable lists the bindings of its `filter.template` (within its
 * group filter) from `GET /api/bindings`, every instance its own choice; a server without that
 * endpoint keeps the device-then-binding flow below.
 */
function BindingPicker({
  v,
  label,
  value,
  resolved,
  onChange,
}: {
  v: DashVariable;
  label: string;
  value: number | null;
  resolved: DashboardData['variables'][string] | undefined;
  onChange: (id: number | null) => void;
}) {
  const ti = useInfraT();
  const f = v.filter as { template?: string; group_id?: number | null };
  const list = useBindingList({ template: f.template ?? '', groupId: f.group_id });
  if (list.older)
    return <DeviceBindingPicker v={v} label={label} resolved={resolved} onChange={onChange} />;
  const gone = resolved && value !== null && resolved.id === value && !resolved.exists;
  return (
    <Field label={<span dir="auto">{label}</span>}>
      <BindingListPicker
        list={list}
        template={f.template ?? ''}
        value={value}
        onChange={onChange}
        testId={`dash-var-${v.key}`}
        label={label}
        emptyOption={ti('dash.vars.choose')}
      />
      {gone && (
        <span className="mt-1 block text-[13px] text-status-warning" data-testid="dash-var-gone">
          {resolved?.name
            ? ti('dash.vars.gone', { name: resolved.name })
            : ti('dash.vars.goneUnnamed')}
        </span>
      )}
    </Field>
  );
}

/** Before IT-X20 (older server): choose the device; its binding of the template is the value. */
function DeviceBindingPicker({
  v,
  label,
  resolved,
  onChange,
}: {
  v: DashVariable;
  label: string;
  resolved: DashboardData['variables'][string] | undefined;
  onChange: (id: number | null) => void;
}) {
  const ti = useInfraT();
  const tree = useTree();
  const template = (v.filter as { template?: string }).template;
  const devices = tree.data
    ? variableOptions(tree.data.groups, {
        ...v,
        type: 'device',
        filter: { group_id: (v.filter as { group_id?: number }).group_id ?? null },
      })
    : [];
  const [device, setDevice] = useState<number | null>(null);
  const [none, setNone] = useState(false);
  const bindings = useQuery({
    queryKey: ['infra', 'bindings', device],
    queryFn: () => infraApi.bindings(device!),
    enabled: device !== null,
  });
  useEffect(() => {
    if (!bindings.data) return;
    const mine = bindings.data.items.filter((b) => !template || b.template_id === template);
    setNone(mine.length === 0);
    if (mine.length === 1) onChange(mine[0].id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bindings.data]);
  const current = device ?? devices.find((d) => d.label === resolved?.name)?.id ?? '';
  return (
    <Field label={<span dir="auto">{label}</span>}>
      <Select
        data-testid={`dash-var-${v.key}`}
        value={current}
        onChange={(e) => {
          setNone(false);
          setDevice(e.target.value ? Number(e.target.value) : null);
          if (!e.target.value) onChange(null);
        }}
      >
        <option value="">{ti('dash.vars.choose')}</option>
        {devices.map((o) => (
          <option key={o.id} value={o.id}>
            {o.label}
          </option>
        ))}
      </Select>
      {none && (
        <span className="mt-1 block text-xs text-status-warning">{ti('dash.vars.notBound')}</span>
      )}
    </Field>
  );
}

export function variableOptions(groups: TreeGroup[], v: DashVariable): VarOption[] {
  const f = v.filter as { group_id?: number | null; parent_group_id?: number | null };
  if (v.type === 'device') {
    const root = typeof f.group_id === 'number' ? findGroup(groups, f.group_id) : null;
    const scope = typeof f.group_id === 'number' ? (root ? [root] : []) : groups;
    return allDevices(scope)
      .map(({ device }) => ({ id: device.id, label: device.name, depth: 0 }))
      .sort((a, b) => a.label.localeCompare(b.label));
  }
  if (v.type === 'group') {
    const parent =
      typeof f.parent_group_id === 'number' ? findGroup(groups, f.parent_group_id) : null;
    const scope = typeof f.parent_group_id === 'number' ? (parent ? parent.children : []) : groups;
    return flattenGroups(scope).map(({ group, depth }) => ({
      id: group.id,
      label: group.name,
      depth,
    }));
  }
  return [];
}

function VarPicker({
  v,
  value,
  resolved,
  onChange,
}: {
  v: DashVariable;
  value: number | null;
  resolved: DashboardData['variables'][string] | undefined;
  onChange: (id: number | null) => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const tree = useTree();
  const options = tree.data && v.type !== 'binding' ? variableOptions(tree.data.groups, v) : [];
  const label = l10n(v.label, i18n.language);
  // [infra-F0] a binding variable: the bindings of the variable's template (IT-X21), else (older
  // server) the device first, then its binding of the template.
  if (v.type === 'binding')
    return (
      <BindingPicker v={v} label={label} value={value} resolved={resolved} onChange={onChange} />
    );
  const missing = value !== null && !options.some((o) => o.id === value);
  const gone = resolved && value !== null && resolved.id === value && !resolved.exists;
  return (
    <Field label={<span dir="auto">{label}</span>}>
      <Select
        data-testid={`dash-var-${v.key}`}
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}
      >
        <option value="">{ti('dash.vars.choose')}</option>
        {missing && <option value={value}>{resolved?.name ?? `#${value}`}</option>}
        {options.map((o) => (
          <option key={o.id} value={o.id}>
            {'  '.repeat(o.depth)}
            {o.label}
          </option>
        ))}
      </Select>
      {gone && (
        <span className="mt-1 block text-[13px] text-status-warning" data-testid="dash-var-gone">
          {resolved?.name
            ? ti('dash.vars.gone', { name: resolved.name })
            : ti('dash.vars.goneUnnamed')}
        </span>
      )}
    </Field>
  );
}

export function VariablesBar({
  variables,
  values,
  resolved,
  onChange,
  phone,
}: {
  variables: DashVariable[];
  /** the effective values (choice, else default) */
  values: Record<string, number | null>;
  resolved: DashboardData['variables'] | undefined;
  onChange: (key: string, id: number | null) => void;
  phone: boolean;
}) {
  const ti = useInfraT();
  const [open, setOpen] = useState(false);
  const shown = variables;
  if (!shown.length) return null;
  const pickers = shown.map((v) => (
    <VarPicker
      key={v.key}
      v={v}
      value={values[v.key] ?? null}
      resolved={resolved?.[v.key]}
      onChange={(id) => onChange(v.key, id)}
    />
  ));
  if (phone)
    return (
      <div className="mb-4" data-testid="dash-vars">
        <Button onClick={() => setOpen(true)} data-testid="dash-vars-open">
          {ti('dash.vars.filters')}
        </Button>
        <Modal
          open={open}
          sheet
          title={ti('dash.vars.filters')}
          onClose={() => setOpen(false)}
          footer={
            <Button variant="primary" onClick={() => setOpen(false)}>
              {ti('dash.vars.apply')}
            </Button>
          }
        >
          <div className="grid gap-4">{pickers}</div>
        </Modal>
      </div>
    );
  return (
    <div
      data-testid="dash-vars"
      className="mb-4 flex flex-wrap items-end gap-4 [&>*]:min-w-[200px]"
    >
      {pickers}
    </div>
  );
}
