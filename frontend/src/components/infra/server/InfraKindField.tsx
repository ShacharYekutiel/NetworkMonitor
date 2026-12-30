// [infra-F0] F0-F1: the device form's `infra_kind` field (api.md § [infra-F0] Type changes: POST / PATCH
// /api/devices accept it, admin). Shown only while an infra area is ON; `patch()` carries the key only
// when the value changed, so with every area OFF the form sends exactly today's body.
import { useState, type ReactNode } from 'react';
import { deviceInfraKind, INFRA_KINDS, type InfraKind } from '../../../api/infra';
import { useInfraAreasOn } from '../../../hooks/infraFeatures';
import { useInitOnOpen } from '../../../hooks/initOnOpen';
import { useInfraT } from '../../../i18n/infra';
import { Field, Select } from '../../ui';

export function useInfraKindField(
  device: { id: number } | undefined,
  open: boolean,
): {
  node: ReactNode;
  patch: () => { infra_kind?: InfraKind | null };
  /** [1.11 stage G] the kind chosen in the form (null = a network device) */
  value: InfraKind | null;
} {
  const ti = useInfraT();
  const on = useInfraAreasOn();
  const initial = device ? deviceInfraKind(device) : null;
  const [kind, setKind] = useState<InfraKind | null>(initial);
  // the stored kind as the form was filled from it: "changed" is measured against it, so a kind
  // someone else stored meanwhile is not sent back unchanged
  const [base, setBase] = useState<InfraKind | null>(initial);
  // filled once per open (or when opened for another device), never on a new device object of the
  // same device (a live cache patch, a refetch with another stored kind): the user's choice stays
  useInitOnOpen(open, device?.id ?? null, () => {
    setKind(initial);
    setBase(initial);
  });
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
  return { node, patch: () => (on && kind !== base ? { infra_kind: kind } : {}), value: kind };
}
