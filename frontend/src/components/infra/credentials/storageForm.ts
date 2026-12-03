// [infra-S2] S2-F1: the `storage_api` credential form, pure (data-model § [infra-S2] Credential kind
// `storage_api`: auth `basic`, username, password, port, TLS exactly as `http_api` / `vsphere`). The
// shape is the vSphere one plus `auth`, so the rules are the S1 ones: the password is write-only (an
// empty field keeps the stored one, "clear" sends "", a typed value replaces it), certificate checks
// off only together with a pin.
import { isApiError } from '../../../api/client';
import type {
  StorageCredentials,
  StorageCredentialsInput,
  StorageTestFailure,
} from '../../../api/infraStorage';
import type { VsphereCredentials } from '../../../api/infraVsphere';
import {
  storedPasswordUnused as vsStoredPasswordUnused,
  vsphereFormErrors,
  vsphereFormFrom,
  vsphereFormToInput,
  type VsphereForm,
  type VsphereFormError,
} from './vsphereForm';

export const STORAGE_DEFAULT_PORT = 443;

/** The same fields as the vSphere form (auth has one value in S2: `basic`). */
export type StorageForm = VsphereForm;
export type StorageFormError = VsphereFormError;

const asVs = (c: StorageCredentials | null | undefined): VsphereCredentials | null =>
  c ? (c as unknown as VsphereCredentials) : null;

export function storageFormFrom(c: StorageCredentials | null | undefined): StorageForm {
  return vsphereFormFrom(asVs(c));
}

export function storageFormErrors(
  f: StorageForm,
  existing: StorageCredentials | null | undefined,
): StorageFormError[] {
  return vsphereFormErrors(f, asVs(existing));
}

/** The request object; the password only when typed or cleared. */
export function storageFormToInput(f: StorageForm): StorageCredentialsInput {
  return { auth: 'basic', ...vsphereFormToInput(f) };
}

export function storedPasswordUnused(
  f: StorageForm,
  existing: StorageCredentials | null | undefined,
): boolean {
  return vsStoredPasswordUnused(f, asVs(existing));
}

/** The failing step, steps and certificate of a `502 storage_api_error` (details[0]). */
export function storageFailureOf(err: unknown): StorageTestFailure | null {
  if (!isApiError(err) || err.code !== 'storage_api_error') return null;
  const d = (err.details as unknown[] | null | undefined)?.[0];
  return d && typeof d === 'object' ? (d as StorageTestFailure) : null;
}
