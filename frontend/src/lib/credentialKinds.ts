// [1.11 stage G] The add-device form shows only the credentials for the kind (design-1.11 §11.2 item 5).
// Pure: which infrastructure credential sections the device form offers for a device kind (the form's
// "Kind" select, empty = a network device). SNMP and SSH stay on every kind (the network form as
// before). A section whose credential is set on the device is always shown, and "Show all connection
// types" shows the rest; the group form shows every section.
import type { InfraKind } from '../api/infra';

export const NODE_CRED_KINDS = [
  'http_api',
  'vsphere',
  'storage_api',
  'winrm',
  'db',
  'ldap',
  'psrp',
] as const;
export type NodeCredKind = (typeof NODE_CRED_KINDS)[number];

const WINDOWS: NodeCredKind[] = ['winrm', 'db', 'ldap', 'psrp', 'http_api'];
const BY_KIND: Record<InfraKind, readonly NodeCredKind[]> = {
  server: WINDOWS,
  vm: WINDOWS,
  hypervisor: ['vsphere', 'http_api'],
  storage: ['storage_api', 'http_api'],
  bmc: ['http_api'],
  service: NODE_CRED_KINDS,
};

/** The sections offered for a kind (null = a network device: the HTTPS API only). */
export function credentialKindsFor(kind: InfraKind | null): readonly NodeCredKind[] {
  if (kind === null) return ['http_api'];
  return BY_KIND[kind] ?? NODE_CRED_KINDS; // an unknown kind: every section
}

/** Whether a section is shown: always for a group (`kind` undefined), "show all", or a set one. */
export function credentialShown(
  section: NodeCredKind,
  kind: InfraKind | null | undefined,
  set: ReadonlySet<string>,
  showAll: boolean,
): boolean {
  if (kind === undefined || showAll || set.has(section)) return true;
  return credentialKindsFor(kind).includes(section);
}
