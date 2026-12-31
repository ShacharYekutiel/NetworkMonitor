// [1.11 stage E] The `ipmi` credential form, pure: user name (IPMI 2.0: at most 16 bytes), password
// (write-only, at most 20 bytes; an empty field keeps the stored one, a new credential needs one),
// port (empty = 623), cipher suite (17 by default; 0 is never offered).
import {
  IPMI_CIPHER_SUITES,
  IPMI_DEFAULT_PORT,
  type IpmiCipherSuite,
  type IpmiCredentials,
  type IpmiCredentialsInput,
} from '../../../api/infraIpmi';
import { parsePort } from './httpApiForm';

export type IpmiForm = {
  username: string;
  password: string;
  port: string;
  cipher_suite: IpmiCipherSuite;
};
export type IpmiFormError = 'username' | 'password' | 'port';

const bytes = (s: string) => new TextEncoder().encode(s).length;

export function ipmiFormFrom(c: IpmiCredentials | null | undefined): IpmiForm {
  return {
    username: c?.username ?? '',
    password: '',
    port: c && c.port !== IPMI_DEFAULT_PORT ? String(c.port) : '',
    cipher_suite: c && IPMI_CIPHER_SUITES.includes(c.cipher_suite) ? c.cipher_suite : 17,
  };
}

export function ipmiFormErrors(
  f: IpmiForm,
  existing: IpmiCredentials | null | undefined,
): IpmiFormError[] {
  const out: IpmiFormError[] = [];
  const u = f.username.trim();
  if (!u || bytes(u) > 16) out.push('username');
  if (bytes(f.password) > 20 || (!f.password && !existing?.password_set)) out.push('password');
  if (parsePort(f.port) === 'invalid') out.push('port');
  return out;
}

export function ipmiFormToInput(f: IpmiForm): IpmiCredentialsInput {
  const p = parsePort(f.port);
  return {
    username: f.username.trim(),
    ...(f.password ? { password: f.password } : {}),
    port: p === 'invalid' || p === null ? null : p,
    cipher_suite: f.cipher_suite,
  };
}

/** A stored password exists that a test of the typed values cannot use (none typed). */
export function ipmiStoredPasswordUnused(
  f: IpmiForm,
  existing: IpmiCredentials | null | undefined,
): boolean {
  return !!existing?.password_set && !f.password;
}
