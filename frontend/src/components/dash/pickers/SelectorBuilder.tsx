// [dash-D1] D1-F8: the selector builder (data-model § Bindings `selector`): what (sensors / devices /
// groups), where, sensor types, a name pattern checked as you type, statuses, a channel.
import { useTranslation } from 'react-i18next';
import type { DashSelector, DashVariable } from '../../../api/dashboards';
import type { Status } from '../../../api/types';
import { useSensorTypes } from '../../../hooks/queries';
import { useInfraT } from '../../../i18n/infra';
import { STATUSES } from '../../../lib/status';
import { Checkbox, Field, FieldGroup, Input, Select } from '../../ui';
import { regexValid } from '../palette/defaults';
import { ScopePicker } from './SensorPicker';

export function SelectorBuilder({
  value,
  onChange,
  variables,
  sensorsOnly,
  needChannel,
}: {
  value: DashSelector;
  onChange: (s: DashSelector) => void;
  variables: readonly DashVariable[];
  /** chart / top_n: always `of: sensors` */
  sensorsOnly?: boolean;
  needChannel?: boolean;
}) {
  const ti = useInfraT();
  const { t } = useTranslation();
  const types = useSensorTypes();
  const set = (p: Partial<DashSelector>) => onChange({ ...value, ...p });
  const regexBad = !!value.name_regex && !regexValid(value.name_regex);
  // channel keys of the chosen types (all types when none is chosen)
  const channelKeys = [
    ...new Set(
      (types.data ?? [])
        .filter((d) => !value.sensor_types.length || value.sensor_types.includes(d.type))
        .flatMap((d) => d.channels.map((c) => c.key)),
    ),
  ].sort();
  return (
    <div className="grid gap-3" data-testid="selector-builder">
      {!sensorsOnly && (
        <Field label={ti('dash.set.of')}>
          <Select
            data-testid="sel-of"
            value={value.of}
            onChange={(e) =>
              set({
                of: e.target.value as DashSelector['of'],
                sensor_types: [],
                channel: null,
              })
            }
          >
            <option value="sensors">{ti('dash.set.ofSensors')}</option>
            <option value="devices">{ti('dash.set.ofDevices')}</option>
            <option value="groups">{ti('dash.set.ofGroups')}</option>
          </Select>
        </Field>
      )}
      <ScopePicker
        testId="sel-scope"
        value={value.scope}
        onChange={(scope) => set({ scope })}
        variables={variables}
      />
      {value.of === 'sensors' && (
        <FieldGroup label={`${ti('dash.set.types')} (${ti('dash.set.typesAll')})`}>
          <div className="flex max-h-36 flex-wrap gap-x-4 gap-y-1 overflow-auto">
            {(types.data ?? []).map((d) => (
              <Checkbox
                key={d.type}
                label={t(`sensorType.${d.type}`, { defaultValue: d.type })}
                checked={value.sensor_types.includes(d.type)}
                onChange={(on) =>
                  set({
                    sensor_types: on
                      ? [...value.sensor_types, d.type].slice(0, 16)
                      : value.sensor_types.filter((x) => x !== d.type),
                  })
                }
              />
            ))}
          </div>
        </FieldGroup>
      )}
      <Field label={ti('dash.set.regex')} hint={regexBad ? undefined : ti('dash.set.regexHint')}>
        <Input
          dir="ltr"
          data-testid="sel-regex"
          aria-invalid={regexBad || undefined}
          maxLength={200}
          value={value.name_regex ?? ''}
          onChange={(e) => set({ name_regex: e.target.value || null })}
        />
        {regexBad && (
          <span role="alert" className="mt-1 block text-[13px] text-status-down">
            {ti('dash.code.regex_invalid')}
          </span>
        )}
      </Field>
      <FieldGroup label={`${ti('dash.set.statuses')} (${ti('dash.set.statusesAll')})`}>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {STATUSES.map((s: Status) => (
            <Checkbox
              key={s}
              label={t(`status.${s}`)}
              checked={value.status.includes(s)}
              onChange={(on) =>
                set({ status: on ? [...value.status, s] : value.status.filter((x) => x !== s) })
              }
            />
          ))}
        </div>
      </FieldGroup>
      {value.of === 'sensors' && (
        <Field label={ti('dash.set.selChannel')}>
          <Select
            data-testid="sel-channel"
            value={value.channel ?? ''}
            onChange={(e) => set({ channel: e.target.value || null })}
          >
            <option value="">{needChannel ? '—' : ti('dash.set.primary')}</option>
            {value.channel && !channelKeys.includes(value.channel) && (
              <option value={value.channel}>{value.channel}</option>
            )}
            {channelKeys.map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
          </Select>
        </Field>
      )}
    </div>
  );
}
