// [infra-S1] S1-F6: the dependency mode "Infrastructure: each VM follows its current host" (api.md
// § [infra-S1] `Dependency.mode = "infra"`, `EffectiveDependency.source = "infra"`) in the shared
// device / group dependency editor: offered once infrastructure is in use ([1.11 stage D]: the retired
// `infra_virtualization` toggle reads "in use"); a stored `infra` value stays visible with a note while
// not in use, where it resolves as no parent.
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';

/** Whether the editor lists the mode: feature ON, or the stored value is already `infra`. */
export function useInfraDependencyMode(current: string): boolean {
  const on = useInfraFeature('infra_virtualization').on;
  return on || current === 'infra';
}

export function InfraModeLabel() {
  const ti = useInfraT();
  const on = useInfraFeature('infra_virtualization').on;
  return (
    <>
      {ti('s1.dep.mode')}
      {!on && <span className="text-ink-muted"> {ti('s1.dep.offNote')}</span>}
    </>
  );
}

export function InfraModeHint() {
  const ti = useInfraT();
  return (
    <p className="mt-2 text-xs text-ink-muted" data-testid="dep-infra-hint">
      {ti('s1.dep.hint')}
    </p>
  );
}

/** "(current host from vCenter)" after an effective parent found through the inventory. */
export function InfraEffectiveSuffix() {
  const ti = useInfraT();
  return <span className="text-ink-muted">({ti('s1.dep.effective')})</span>;
}
