// [idea-S9] "Sign in with": the profile's own username / password, or a shared account (Settings ›
// Connection profiles › Shared accounts) for the kinds winrm, ldap, psrp and db. With an account the
// username / password inputs are hidden and not sent; everything else stays the profile's own. A
// profile without an account sends exactly what it sent before (no `account_id` key).
import { useEffect, useId, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { accountsApi, qka, type CredentialAccount } from '../../../api/credentialAccounts';
import { useInfraT } from '../../../i18n/infra';
import { Select } from '../../ui';

/** The form errors an account answers (its username / password); other errors stay. */
export const LOGIN_ERRORS: readonly string[] = ['username', 'password', 'kerberosSecret', 'secret'];

export function withoutLoginErrors<E extends string>(errs: E[], fromAccount: boolean): E[] {
  return fromAccount ? errs.filter((e) => !LOGIN_ERRORS.includes(e)) : errs;
}

/** The request value: with an account, no username / password and `account_id`; a profile that had
 * one and is set back to its own login sends `account_id: null` (it keeps that login as its own). */
export function withAccount<T extends object>(
  input: T,
  accountId: number | null,
  hadAccount: boolean,
): T & { account_id?: number | null } {
  if (accountId !== null) {
    const rest = { ...input } as Record<string, unknown>;
    delete rest.username;
    delete rest.password;
    return { ...(rest as T), account_id: accountId };
  }
  return hadAccount ? { ...input, account_id: null } : input;
}

/** The shared accounts (admin-only API: the forms and the card that read it are admin-only; a
 * refusal or an older server just means no account, so nothing changes in the form). No auth
 * context needed: the profile form also renders outside the app shell. */
export function useCredentialAccounts(enabled: boolean) {
  return useQuery({
    queryKey: qka.all,
    queryFn: accountsApi.list,
    enabled,
    staleTime: 30_000,
    retry: false,
  });
}

export type AccountLogin = {
  /** the picker (null when there is no account to pick and none is stored: the form is as before) */
  picker: React.ReactNode;
  /** the login comes from the picked account */
  on: boolean;
  accountId: number | null;
  hadAccount: boolean;
};

/** The account choice of one profile form (reset per opening / profile). */
export function useAccountLogin(
  profile: { id: number; account_id?: number } | undefined,
  open: boolean,
  onTouch: () => void,
): AccountLogin {
  const stored = profile?.account_id ?? null;
  const [accountId, setAccountId] = useState<number | null>(stored);
  useEffect(() => {
    if (open) setAccountId(stored);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset per opening / profile only
  }, [open, profile?.id]);
  const list = useCredentialAccounts(open);
  const items = list.data?.items ?? [];
  const picker =
    items.length || stored !== null ? (
      <AccountPicker
        accounts={items}
        value={accountId}
        onChange={(v) => {
          setAccountId(v);
          onTouch();
        }}
      />
    ) : null;
  return { picker, on: accountId !== null, accountId, hadAccount: stored !== null };
}

export function AccountPicker({
  accounts,
  value,
  onChange,
}: {
  accounts: CredentialAccount[];
  value: number | null;
  onChange: (v: number | null) => void;
}) {
  const ti = useInfraT();
  const id = useId();
  const picked = accounts.find((a) => a.id === value);
  return (
    <div className="min-w-0 sm:col-span-2" data-testid="account-login">
      <label className="block min-w-0 sm:max-w-sm" htmlFor={id}>
        <span className="mb-1.5 block text-[13.5px] text-ink-muted">{ti('acct.signInWith')}</span>
      </label>
      <Select
        id={id}
        className="sm:max-w-sm"
        value={value === null ? '' : String(value)}
        onChange={(e) => onChange(e.target.value === '' ? null : Number(e.target.value))}
        aria-describedby={`${id}-h`}
        data-testid="account-login-select"
      >
        <option value="">{ti('acct.ownLogin')}</option>
        {accounts.map((a) => (
          <option key={a.id} value={String(a.id)}>
            {ti('acct.option', { name: a.name, username: a.username ?? '' })}
          </option>
        ))}
        {value !== null && !picked && (
          <option value={String(value)}>{ti('acct.unknown', { id: value })}</option>
        )}
      </Select>
      <span id={`${id}-h`} className="mt-1.5 block text-xs text-ink-subtle">
        {value === null ? ti('acct.ownHint') : ti('acct.sharedHint', { name: picked?.name ?? '' })}
      </span>
    </div>
  );
}
