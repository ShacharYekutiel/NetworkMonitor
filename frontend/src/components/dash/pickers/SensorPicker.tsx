// [dash-D1] D1-F8: pickers that never ask for an id: a device → its sensor → a channel, a group,
// the scope of a selector.
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../../../api/endpoints';
import type { DashScope, DashVariable } from '../../../api/dashboards';
import { useTree } from '../../../hooks/queries';
import { useInfraT } from '../../../i18n/infra';
import { allDevices, findDevice, flattenGroups } from '../../../lib/tree';
import { Field, Select } from '../../ui';
import { l10n } from '../widgetUtil';

/** Device, then one of its sensors, then (optionally) a channel; sensor_id 0 = not chosen. */
export function SensorPicker({
  value,
  onChange,
  channelRequired,
  idPrefix,
}: {
  value: { sensor_id: number; channel: string | null };
  onChange: (v: { sensor_id: number; channel: string | null }) => void;
  channelRequired?: boolean;
  idPrefix: string;
}) {
  const ti = useInfraT();
  const tree = useTree();
  const groups = tree.data?.groups ?? [];
  const devices = allDevices(groups)
    .map((x) => x.device)
    .sort((a, b) => a.name.localeCompare(b.name));
  const owner = devices.find((d) => d.sensors.some((s) => s.id === value.sensor_id)) ?? null;
  const sensor = useQuery({
    queryKey: qk.sensor(value.sensor_id),
    queryFn: () => endpoints.sensor(value.sensor_id),
    enabled: value.sensor_id > 0,
  });
  const channels = sensor.data?.channels ?? [];
  return (
    <div className="grid gap-3 sm:grid-cols-3">
      <Field label={ti('dash.set.device')}>
        <Select
          data-testid={`${idPrefix}-device`}
          value={owner?.id ?? ''}
          onChange={(e) => {
            const d = e.target.value ? findDevice(groups, Number(e.target.value))?.device : null;
            const first = d?.sensors[0];
            onChange({ sensor_id: first?.id ?? 0, channel: null });
          }}
        >
          <option value="">{ti('dash.set.chooseDevice')}</option>
          {devices.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </Select>
      </Field>
      <Field label={ti('dash.set.sensor')}>
        <Select
          data-testid={`${idPrefix}-sensor`}
          value={value.sensor_id || ''}
          disabled={!owner}
          onChange={(e) => onChange({ sensor_id: Number(e.target.value) || 0, channel: null })}
        >
          <option value="">{ti('dash.set.chooseSensor')}</option>
          {(owner?.sensors ?? []).map((s) => (
            <option key={s.id} value={s.id}>
              {s.name}
            </option>
          ))}
        </Select>
      </Field>
      <Field label={ti('dash.set.channel')}>
        <Select
          data-testid={`${idPrefix}-channel`}
          value={value.channel ?? ''}
          disabled={!value.sensor_id}
          onChange={(e) => onChange({ ...value, channel: e.target.value || null })}
        >
          {!channelRequired && <option value="">{ti('dash.set.primary')}</option>}
          {channelRequired && <option value="">—</option>}
          {channels.map((c) => (
            <option key={c.key} value={c.key}>
              {c.key}
              {c.unit ? ` (${c.unit})` : ''}
            </option>
          ))}
        </Select>
      </Field>
    </div>
  );
}

/** A group (indented), or none. */
export function GroupSelect({
  value,
  onChange,
  noneLabel,
  testId,
}: {
  value: number | null;
  onChange: (id: number | null) => void;
  noneLabel: string;
  testId?: string;
}) {
  const tree = useTree();
  const groups = tree.data ? flattenGroups(tree.data.groups) : [];
  return (
    <Select
      data-testid={testId}
      value={value ?? ''}
      onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}
    >
      <option value="">{noneLabel}</option>
      {groups.map(({ group, depth }) => (
        <option key={group.id} value={group.id}>
          {'  '.repeat(depth)}
          {group.name}
        </option>
      ))}
    </Select>
  );
}

type ScopeKind = 'all' | 'group' | 'device' | `var:${string}`;

/** Where a selector looks: everywhere, a group (and subgroups), a device, or a picker's value. */
export function ScopePicker({
  value,
  onChange,
  variables,
  testId,
}: {
  value: DashScope | null;
  onChange: (s: DashScope | null) => void;
  variables: readonly DashVariable[];
  testId: string;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const tree = useTree();
  const kind: ScopeKind = !value
    ? 'all'
    : 'group_id' in value
      ? 'group'
      : 'device_id' in value
        ? 'device'
        : 'var' in value
          ? `var:${value.var}`
          : 'all';
  const devices = tree.data
    ? allDevices(tree.data.groups)
        .map((x) => x.device)
        .sort((a, b) => a.name.localeCompare(b.name))
    : [];
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <Field label={ti('dash.set.scope')}>
        <Select
          data-testid={testId}
          value={kind}
          onChange={(e) => {
            const k = e.target.value as ScopeKind;
            if (k === 'all') onChange(null);
            else if (k === 'group') onChange({ group_id: 0 });
            else if (k === 'device') onChange({ device_id: 0 });
            else onChange({ var: k.slice(4) });
          }}
        >
          <option value="all">{ti('dash.set.scopeAll')}</option>
          <option value="group">{ti('dash.set.scopeGroup')}</option>
          <option value="device">{ti('dash.set.scopeDevice')}</option>
          {variables
            .filter((v) => v.type !== 'binding')
            .map((v) => (
              <option key={v.key} value={`var:${v.key}`}>
                {ti('dash.set.scopeVar', { label: l10n(v.label, i18n.language) })}
              </option>
            ))}
        </Select>
      </Field>
      {value && 'group_id' in value && (
        <Field label={ti('dash.set.scopeGroup')}>
          <GroupSelect
            testId={`${testId}-group`}
            value={value.group_id || null}
            noneLabel="—"
            onChange={(id) => onChange({ group_id: id ?? 0 })}
          />
        </Field>
      )}
      {value && 'device_id' in value && (
        <Field label={ti('dash.set.scopeDevice')}>
          <Select
            data-testid={`${testId}-device`}
            value={value.device_id || ''}
            onChange={(e) => onChange({ device_id: Number(e.target.value) || 0 })}
          >
            <option value="">—</option>
            {devices.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name}
              </option>
            ))}
          </Select>
        </Field>
      )}
    </div>
  );
}
