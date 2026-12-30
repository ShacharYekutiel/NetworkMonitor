// [1.11 stage E] The `ipmi` credential kind (docs/api.md § [1.11 stage E], data-model § Credential
// kind `ipmi`): an IPMI 2.0 (RMCP+) login at privilege level User. The password is write-only
// (`password_set`); cipher suite 0 (no authentication) is never offered. The kind is listed and
// accepted only while the IPMI collector switch is ON (with "Server and hardware collectors").
import { api } from './client';
import type { HttpApiTestTarget, HttpTestStep } from './infra';

export const IPMI = 'ipmi';
export const IPMI_DEFAULT_PORT = 623;
export const IPMI_CIPHER_SUITES = [17, 12, 8, 3] as const;
export type IpmiCipherSuite = (typeof IPMI_CIPHER_SUITES)[number];

export type IpmiCredentials = {
  username: string | null;
  password: null;
  password_set: boolean;
  port: number;
  cipher_suite: IpmiCipherSuite;
  credentials_unreadable: boolean;
};
export type IpmiCredentialsInput = {
  username?: string;
  /** omitted / null keep the stored one, a string replaces it ("" is refused: a password is required) */
  password?: string | null;
  port?: number | null;
  cipher_suite?: IpmiCipherSuite;
};
export type IpmiTestInput = HttpApiTestTarget & { port?: number };
export type IpmiTestResult = {
  ok: true;
  kind: 'ipmi';
  host: string;
  port: number;
  ms: number;
  steps: HttpTestStep[];
  bmc: {
    firmware: string | null;
    ipmi_version: string | null;
    manufacturer: string | null;
  };
};

export const ipmiCredApi = {
  testProfile: (id: number, body: IpmiTestInput & { credentials?: IpmiCredentialsInput }) =>
    api.post<IpmiTestResult>(`/connection-profiles/${id}/test`, body),
  testCredentials: (body: IpmiTestInput & { credentials: IpmiCredentialsInput }) =>
    api.post<IpmiTestResult>('/connection-profiles/test', { kind: IPMI, ...body }),
};
