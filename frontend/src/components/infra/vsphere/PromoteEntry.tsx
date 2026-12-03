// [infra-S1] The VM list's Promote entry point (architecture § IT.6.10: per-row Promote and bulk
// promote of ≤ 100): what the Promote dialog (S1-F4, `PromoteDialog.tsx`) gets of each chosen VM.
import type { InfraObject } from '../../../api/infraVsphere';

/** What the dialog needs of each chosen VM (all of one vCenter: the contract refuses a mix). */
export type PromoteTarget = Pick<InfraObject, 'id' | 'name' | 'binding_id' | 'source_name'>;

export const promoteTarget = (o: InfraObject): PromoteTarget => ({
  id: o.id,
  name: o.name,
  binding_id: o.binding_id,
  source_name: o.source_name,
});
