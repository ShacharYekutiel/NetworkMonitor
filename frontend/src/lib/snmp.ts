import type {
  SnmpAuthProtocol,
  SnmpCredentials,
  SnmpCredentialsInput,
  SnmpPrivProtocol,
  SnmpSecurityLevel,
  SnmpVersion,
} from '../api/types';

export type SnmpFormState = {
  inherit: boolean;
  version: SnmpVersion;
  port: string;
  timeout_s: string;
  retries: string;
  community: string;
  community_set: boolean;
  community_clear: boolean;
  /**
   * [1.7.0] the stored secrets cannot be decrypted (`credentials_unreadable`): something is
   * stored although `community_set` is false, so nothing is sent unless the user enters a value
   */
  unreadable: boolean;
  v3_username: string;
  v3_security_level: SnmpSecurityLevel;
  v3_auth_protocol: SnmpAuthProtocol;
  v3_auth_key: string;
  v3_auth_key_clear: boolean;
  v3_priv_protocol: SnmpPrivProtocol;
  v3_priv_key: string;
  v3_priv_key_clear: boolean;
};

/** [help] SNMP credential ranges and defaults (backend schemas SnmpCredentials; helpRanges.test.ts) */
export const SNMP_RANGES = {
  port: { min: 1, max: 65535, def: 161 },
  timeout_s: { min: 1, max: 30, def: 2 },
  retries: { min: 0, max: 5, def: 1 },
};

export function snmpFormFrom(c: SnmpCredentials | null): SnmpFormState {
  return {
    inherit: c === null,
    version: c?.version ?? 'v2c',
    port: String(c?.port ?? SNMP_RANGES.port.def),
    timeout_s: String(c?.timeout_s ?? SNMP_RANGES.timeout_s.def),
    retries: String(c?.retries ?? SNMP_RANGES.retries.def),
    community: '',
    community_set: c?.community_set ?? false,
    community_clear: false,
    unreadable: c?.credentials_unreadable ?? false,
    v3_username: c?.v3_username ?? '',
    v3_security_level: c?.v3_security_level ?? 'authPriv',
    v3_auth_protocol: c?.v3_auth_protocol ?? 'SHA',
    v3_auth_key: '',
    v3_auth_key_clear: false,
    v3_priv_protocol: c?.v3_priv_protocol ?? 'AES128',
    v3_priv_key: '',
    v3_priv_key_clear: false,
  };
}

/**
 * Builds the request value. Secrets follow api.md: omitted/null keeps the stored value,
 * "" clears it, any other string replaces it.
 */
export function snmpFormToInput(f: SnmpFormState): SnmpCredentialsInput | null {
  if (f.inherit) return null;
  const out: SnmpCredentialsInput = {
    version: f.version,
    port: Number(f.port),
    timeout_s: Number(f.timeout_s),
    retries: Number(f.retries),
    v3_username: null,
    v3_security_level: null,
    v3_auth_protocol: null,
    v3_priv_protocol: null,
  };
  // community is write-only too: empty keeps the stored value; with nothing stored, "public".
  // [1.7.0] An unreadable stored community counts as stored: an untouched (or partly edited)
  // save never replaces it with "public"; only a typed value or "clear" changes it.
  if (f.version === 'v3') {
    if (f.community_set) out.community = '';
  } else if (f.community_clear) out.community = '';
  else if (f.community) out.community = f.community;
  else if (!f.community_set && !f.unreadable) out.community = 'public';
  if (f.version === 'v3') {
    out.v3_username = f.v3_username || null;
    out.v3_security_level = f.v3_security_level;
    const auth = f.v3_security_level !== 'noAuthNoPriv';
    const priv = f.v3_security_level === 'authPriv';
    out.v3_auth_protocol = auth ? f.v3_auth_protocol : null;
    out.v3_priv_protocol = priv ? f.v3_priv_protocol : null;
    if (f.v3_auth_key_clear || !auth) out.v3_auth_key = '';
    else if (f.v3_auth_key) out.v3_auth_key = f.v3_auth_key;
    if (f.v3_priv_key_clear || !priv) out.v3_priv_key = '';
    else if (f.v3_priv_key) out.v3_priv_key = f.v3_priv_key;
  }
  return out;
}
