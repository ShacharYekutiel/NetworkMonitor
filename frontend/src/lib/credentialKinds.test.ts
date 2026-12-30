// [1.11 stage G] the credential sections of the device form by kind
import { describe, expect, it } from 'vitest';
import { credentialKindsFor, credentialShown, NODE_CRED_KINDS } from './credentialKinds';

describe('[1.11 stage G] credentialKindsFor', () => {
  it('maps each kind to its connection types', () => {
    expect(credentialKindsFor(null)).toEqual(['http_api']);
    expect(credentialKindsFor('server')).toEqual(['winrm', 'db', 'ldap', 'psrp', 'http_api']);
    expect(credentialKindsFor('vm')).toEqual(credentialKindsFor('server'));
    expect(credentialKindsFor('hypervisor')).toEqual(['vsphere', 'http_api']);
    expect(credentialKindsFor('storage')).toEqual(['storage_api', 'http_api']);
    // [1.11 stage E] the IPMI section (rendered only while its collector is ON)
    expect(credentialKindsFor('bmc')).toEqual(['http_api', 'ipmi']);
    // [1.11 stage E] Hyper-V: a hypervisor adds WinRM only while that collector is ON
    expect(credentialKindsFor('hypervisor', { hyperv: false })).toEqual(['vsphere', 'http_api']);
    expect(credentialKindsFor('hypervisor', { hyperv: true })).toEqual([
      'vsphere',
      'winrm',
      'http_api',
    ]);
    expect(credentialShown('winrm', 'hypervisor', new Set(), false, { hyperv: true })).toBe(true);
    expect(credentialShown('winrm', 'hypervisor', new Set(), false)).toBe(false);
    expect(credentialKindsFor('service')).toEqual(NODE_CRED_KINDS);
    expect(credentialKindsFor('other' as never)).toEqual(NODE_CRED_KINDS);
  });

  it('a group shows all; a set one is always shown; "show all" shows the rest', () => {
    const none = new Set<string>();
    expect(credentialShown('vsphere', undefined, none, false)).toBe(true);
    expect(credentialShown('vsphere', 'server', none, false)).toBe(false);
    expect(credentialShown('vsphere', 'server', new Set(['vsphere']), false)).toBe(true);
    expect(credentialShown('vsphere', 'server', none, true)).toBe(true);
    expect(credentialShown('winrm', null, none, false)).toBe(false);
    expect(credentialShown('http_api', null, none, false)).toBe(true);
  });
});
