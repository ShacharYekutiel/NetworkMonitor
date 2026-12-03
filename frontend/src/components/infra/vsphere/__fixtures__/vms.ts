// [infra-S1] Test fixtures of the VM list (Vitest only; never imported by the app). Shapes as
// docs/api.md § [infra-S1] `InfraObject` / `ObjectPage` / `VsphereSource`.
import type { InfraObject, ObjectPage, VsphereSource } from '../../../../api/infraVsphere';

export function mkVm(id: number, extra: Partial<InfraObject> = {}): InfraObject {
  return {
    id,
    binding_id: 7,
    source_device_id: 3,
    source_name: 'vc1',
    type: 'vm',
    ref: `vm-${id}`,
    name: `vm${String(id).padStart(4, '0')}`,
    attributes: { power: 'on' },
    host: null,
    cluster: null,
    datastores: [],
    conditions: {},
    status: 'up',
    device: null,
    first_seen: '2026-12-01T00:00:00Z',
    last_seen: '2026-12-03T00:00:00Z',
    deleted_at: null,
    ...extra,
  };
}

export function mkPage(items: InfraObject[], extra: Partial<ObjectPage> = {}): ObjectPage {
  return {
    items,
    total: items.length,
    capped: false,
    next_cursor: null,
    facets: { power: { on: items.length, off: 0, suspended: 0 }, condition: {}, promoted: 0 },
    stale: false,
    ...extra,
  };
}

export function mkSource(bindingId: number, name: string): VsphereSource {
  return {
    binding_id: bindingId,
    device_id: bindingId * 10,
    device_name: name,
    api_type: 'VirtualCenter',
    version: '8.0.3',
    build: '1',
    version_status: 'supported',
    privileges: {
      state: 'read_only',
      method: 'has_privilege_on_entities',
      excess: [],
      digest: null,
      checked_at: null,
      blocking: false,
      message_l10n: { en: '', he: '' },
    },
    risk: { accepted: false, accepted_at: null, accepted_by: null, digest: null, current: false },
    hosts: {
      confirmed: true,
      group_id: 1,
      group_name: 'ESXi',
      auto_add: true,
      devices: 3,
      not_added_limit: 0,
      needs_decision: 0,
      removed_with_device: 0,
      cap: 200,
    },
    counts: { vm: 10, host: 3, cluster: 1, datastore: 2, removed_vm: 0, promoted_vm: 0 },
    promote_cap: 200,
    stale: false,
    last_update_at: null,
    collection: {
      device_id: bindingId * 10,
      source: 'vsphere',
      state: 'ok',
      last_success_at: null,
      last_attempt_at: null,
      error_step: null,
      error_class: null,
      error: null,
      backoff_until: null,
      credential: null,
    },
  };
}
