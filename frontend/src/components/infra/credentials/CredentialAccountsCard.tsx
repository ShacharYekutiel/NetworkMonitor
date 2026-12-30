// [idea-S9] Settings › Connection profiles › Shared accounts ([1.11 stage G] rows of the profiles
// table, kind "Shared login"; this file keeps their form and used-by cell): one login (username + write-only
// password) that WinRM, LDAP, PowerShell (Exchange) and SQL Server profiles can sign in with. Changing
// the password here changes it for every profile that uses the account (in the same save). Shown
// while an area whose profiles can use an account is ON (servers: WinRM; applications: LDAP,
// PowerShell, SQL Server), or while accounts exist (never hidden then); otherwise = as before. The
// intro names only the protocols of the areas that are ON (nothing of an OFF area shows).
import { useState, type FormEvent } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  accountsApi,
  qka,
  type AccountUse,
  type CredentialAccount,
} from '../../../api/credentialAccounts';
import { qkp } from '../../../api/profiles';
import { useInfraT } from '../../../i18n/infra';
import { useToast } from '../../toast';
import { Button, ErrorBox, Field, Input, Modal, ModalActions, Textarea } from '../../ui';

type Form = { name: string; description: string; username: string; password: string };
const EMPTY: Form = { name: '', description: '', username: '', password: '' };

/** The form of an account as loaded; the password stays empty (it is never returned or shown). */
function fromAccount(a: CredentialAccount | null): Form {
  return a
    ? { name: a.name, description: a.description, username: a.username ?? '', password: '' }
    : EMPTY;
}

/** The form's problems: a name and a username always; a password for a new account. */
export function accountFormErrors(f: Form, isNew: boolean): (keyof Form)[] {
  const e: (keyof Form)[] = [];
  if (!f.name.trim() || f.name.trim().length > 128) e.push('name');
  if (!f.username.trim() || f.username.trim().length > 256) e.push('username');
  if (isNew && !f.password) e.push('password');
  if (f.password.length > 1024) e.push('password');
  return e;
}

/** A field's error in place of its hint. */
function errText(msg: string | false): React.ReactNode | undefined {
  return msg ? (
    <span className="text-status-down" role="alert">
      {msg}
    </span>
  ) : undefined;
}

/** The profiles that sign in with an account (the used-by cell of its row). */
export function AccountUsedBy({ uses }: { uses: AccountUse[] }) {
  const { t } = useTranslation();
  const ti = useInfraT();
  if (!uses.length) return <span className="text-ink-muted">{ti('acct.unused')}</span>;
  return (
    <ul className="m-0 list-none p-0" data-testid="account-used-by">
      {uses.map((u) => (
        <li key={u.id}>
          <bdi>{u.name}</bdi>{' '}
          <span className="text-xs text-ink-muted">({t(`profiles.kind.${u.kind}`)})</span>
        </li>
      ))}
    </ul>
  );
}

/** The add / edit dialog of a shared account (exported for its tests). */
export function AccountForm({
  open,
  account,
  onClose,
}: {
  open: boolean;
  account: CredentialAccount | null;
  onClose: () => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const toast = useToast();
  // [1.10] The form is filled from the account while the dialog opens (during render, so the
  // first frame already holds it), never by a late effect: a reset that landed after the first
  // keystrokes emptied the name and username. Data loaded again while open fills only the fields
  // the user has not edited; the password is never filled (write-only).
  const [state, setState] = useState<{
    shown: { open: boolean; account: CredentialAccount | null };
    form: Form;
    edited: Partial<Record<keyof Form, true>>;
  }>(() => ({ shown: { open, account }, form: fromAccount(account), edited: {} }));
  const [tried, setTried] = useState(false);
  if (state.shown.open !== open || state.shown.account !== account) {
    const reopened = open && (!state.shown.open || state.shown.account?.id !== account?.id);
    const loaded = fromAccount(account);
    const keep = reopened ? {} : state.edited;
    setState({
      shown: { open, account },
      form: {
        name: keep.name ? state.form.name : loaded.name,
        description: keep.description ? state.form.description : loaded.description,
        username: keep.username ? state.form.username : loaded.username,
        password: reopened ? '' : state.form.password,
      },
      edited: keep,
    });
    if (reopened) setTried(false);
  }
  const form = state.form;
  const set = (k: keyof Form, v: string) =>
    setState((st) => ({
      ...st,
      form: { ...st.form, [k]: v },
      edited: { ...st.edited, [k]: true },
    }));
  const errs = accountFormErrors(form, !account);
  const save = useMutation({
    mutationFn: () => {
      const base = {
        name: form.name.trim(),
        description: form.description,
        username: form.username.trim(),
      };
      if (!account) return accountsApi.create({ ...base, password: form.password });
      return accountsApi.update(
        account.id,
        form.password ? { ...base, password: form.password } : base,
      );
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qka.all });
      // the profiles that use the account were refreshed with it
      void qc.invalidateQueries({ queryKey: qkp.all });
      toast.push('success', ti('acct.saved'));
      onClose();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTried(true);
    if (errs.length) return;
    save.mutate();
  };
  const bad = (k: keyof Form) => tried && errs.includes(k);
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={account ? ti('acct.editTitle') : ti('acct.addTitle')}
    >
      <form onSubmit={submit} noValidate data-testid="account-form">
        <div className="grid grid-cols-1 gap-3">
          <Field label={ti('acct.name')} hint={errText(bad('name') && ti('acct.err.name'))}>
            <Input
              value={form.name}
              maxLength={128}
              onChange={(e) => set('name', e.target.value)}
              aria-invalid={bad('name')}
              data-testid="account-name"
            />
          </Field>
          <Field label={ti('acct.description')}>
            <Textarea
              value={form.description}
              maxLength={1000}
              rows={2}
              onChange={(e) => set('description', e.target.value)}
            />
          </Field>
          <Field
            label={ti('acct.username')}
            hint={errText(bad('username') && ti('acct.err.username')) ?? ti('acct.usernameHint')}
          >
            <Input
              value={form.username}
              maxLength={256}
              dir="ltr"
              autoComplete="off"
              placeholder="netmon@example.test"
              onChange={(e) => set('username', e.target.value)}
              aria-invalid={bad('username')}
              data-testid="account-username"
            />
          </Field>
          <Field
            label={ti('acct.password')}
            hint={
              errText(bad('password') && ti('acct.err.password')) ??
              (account ? ti('acct.passwordKeep') : undefined)
            }
          >
            <Input
              type="password"
              autoComplete="new-password"
              dir="ltr"
              value={form.password}
              placeholder={account?.password_set ? ti('acct.savedHidden') : ''}
              onChange={(e) => set('password', e.target.value)}
              aria-invalid={bad('password')}
              data-testid="account-password"
            />
          </Field>
          {account && account.used_by.length > 0 && (
            <p className="m-0 text-xs text-ink-muted" data-testid="account-follows">
              {ti('acct.follows', { count: account.used_by.length })}
            </p>
          )}
          <ErrorBox error={save.error} />
        </div>
        <ModalActions>
          <Button type="button" variant="ghost" onClick={onClose}>
            {ti('acct.cancel')}
          </Button>
          <Button type="submit" variant="primary" disabled={save.isPending}>
            {ti('acct.save')}
          </Button>
        </ModalActions>
      </form>
    </Modal>
  );
}

// [1.11 stage G] The Shared accounts card is gone: the shared logins are rows of Settings ›
// Connection profiles (ConnectionProfilesTab, kind "Shared login"), which opens this form.
