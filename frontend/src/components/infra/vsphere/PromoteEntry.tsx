// [infra-S1] The VM list's Promote entry point (architecture § IT.6.10: per-row Promote and bulk
// promote of ≤ 100). The dialog itself is task S1-F4 (`PromoteDialog.tsx`): it replaces
// `PromoteStub` below by rendering its own component for the same `PromoteTarget` list, and calls
// `onDone` after a promotion so the list refetches.
import type { InfraObject } from '../../../api/infraVsphere';
import { useInfraT } from '../../../i18n/infra';
import { Button, Modal, ModalActions } from '../../ui';

/** What the dialog needs of each chosen VM (all of one vCenter: the contract refuses a mix). */
export type PromoteTarget = Pick<InfraObject, 'id' | 'name' | 'binding_id' | 'source_name'>;

export const promoteTarget = (o: InfraObject): PromoteTarget => ({
  id: o.id,
  name: o.name,
  binding_id: o.binding_id,
  source_name: o.source_name,
});

/** Placeholder until S1-F4: names the chosen VMs and closes. Sends nothing. */
export function PromoteStub({
  targets,
  onClose,
}: {
  targets: PromoteTarget[];
  onClose: () => void;
  onDone?: () => void;
}) {
  const ti = useInfraT();
  return (
    <Modal open title={ti('s1.promoteStub.title')} onClose={onClose} testId="vm-promote-dialog">
      <p className="m-0 mb-2 text-sm text-ink-muted">{ti('s1.promoteStub.body')}</p>
      <ul className="m-0 mb-3 grid max-h-60 list-none gap-1 overflow-y-auto p-0 text-sm">
        {targets.map((x) => (
          <li key={x.id} data-testid="vm-promote-target" data-id={x.id}>
            <bdi dir="auto">{x.name}</bdi>
          </li>
        ))}
      </ul>
      <p className="m-0 text-sm text-ink-muted">{ti('s1.promoteStub.next')}</p>
      <ModalActions>
        <Button onClick={onClose}>{ti('s1.promoteStub.close')}</Button>
      </ModalActions>
    </Modal>
  );
}
