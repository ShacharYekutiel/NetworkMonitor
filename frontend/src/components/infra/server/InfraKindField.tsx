// [infra-F0] F0-F1: the device form's `infra_kind` field (api.md § [infra-F0] Type changes: POST / PATCH
// /api/devices accept it, admin). Shown only while an infra area is ON; `patch()` carries the key only
// when the value changed, so with every area OFF the form sends exactly today's body.
import { useEffect, useState, type ReactNode } from 'react';
import { deviceInfraKind, INFRA_KINDS, type InfraKind } from '../../../api/infra';
import { useInfraAreasOn } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { Field, Select } from '../../ui';

export function useInfraKindField(
  device: object | undefined,
  open: boolean,
): { node: ReactNode; patch: () => { infra_kind?: InfraKind | null } } {
  const ti = useInfraT();
  const on = useInfraAreasOn();
  const initial = device ? deviceInfraKind(device) : null;
  const [kind, setKind] = useState<InfraKind | null>(initial);
  useEffect(() => {
    if (open) setKind(initial);
  }, [open, initial]);
  const node = on ? (
    <Field label={ti('f0.kindField')}>
      <Select
        data-testid="device-infra-kind"
        value={kind ?? ''}
        onChange={(e) => setKind((e.target.value || null) as InfraKind | null)}
      >
        <option value="">{ti('f0.kindNone')}</option>
        {INFRA_KINDS.map((k) => (
          <option key={k} value={k}>
            {ti(`f0.kind.${k}`)}
          </option>
        ))}
      </Select>
    </Field>
  ) : null;
  return { node, patch: () => (on && kind !== initial ? { infra_kind: kind } : {}) };
}
