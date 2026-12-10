// [idea-S2] One Find for the whole system (api.md "[idea-S2] Find across the system"): an IP or a
// name -> devices, vCenter VMs / ESXi hosts, Windows servers, AWS inventory. Each part is present
// only while its feature is ON; the endpoint answers 409 while every one of them is OFF.
import { api } from './client';

export type FindDevice = {
  id: number;
  name: string;
  host: string;
  group_name: string | null;
  windows_server: boolean;
  os: string | null;
};
export type FindVsphere = {
  id: number;
  type: 'vm' | 'host';
  name: string;
  ip: string | null;
  power_state: string | null;
  device_id: number | null;
  source_device_id: number;
  source_name: string;
};
/** By address: the flow views' CloudRef (the owner behind the ENI). */
export type FindCloudRef = {
  ip: string | null;
  eni_id: string | null;
  subnet_id: string | null;
  vpc_id: string | null;
  account_id: string;
  region: string;
  name: string | null;
  owner_kind: string;
  owner_id: string | null;
  ip_kind: string | null;
  deleted_at: string | null;
  /** the inventory row to open (the owner when it is in the inventory, else the ENI) */
  resource_pk: number | null;
};
/** By name: an inventory row. */
export type FindCloudRow = {
  id: number;
  account_id: string;
  region: string;
  vpc_id: string | null;
  name: string | null;
  type: string;
  resource_id: string;
  state: string | null;
};
export type FindPart<T> = { items: T[]; truncated: boolean };
export type FindResult = {
  query: { q: string; ip: string | null };
  parts: {
    devices: FindPart<FindDevice>;
    vsphere?: FindPart<FindVsphere>;
    cloud?: FindPart<FindCloudRef | FindCloudRow>;
  };
};

export const qkf = { objects: (q: string) => ['find-objects', q] as const };
export const findApi = {
  objects: (q: string) => api.get<FindResult>('/search/objects', { q }),
};

export function isCloudRef(x: FindCloudRef | FindCloudRow): x is FindCloudRef {
  return 'owner_kind' in x;
}
