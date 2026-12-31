// [profiles] Settings → Connection profiles (admin; always present, no feature toggle).
// [1.11 stage G] Credentials in one list (dup 4): the shared logins are rows of this table (kind
// "Shared login") with the same filter, search, used-by and row actions, and "Add profile" offers
// them as a kind; the separate Shared accounts card is gone. LDAP connections in one list (dup 5):
// while the LDAP kind is offered, the sign-in directory (Settings › Active Directory) is a read-only
// row of the same table. A network-only installation with no shared login sees today's table.
import { useMemo, useState } from 'react';
import { Link } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import { profilesApi, qkp } from '../../api/profiles';
import type { ConnectionProfile } from '../../api/types';
import type { ProfileKind } from '../../api/infra';
import { cardAnchor } from '../../lib/settingsIndex';
import { ModeRadios } from '../CredentialModePicker';
import { ColumnsMenu, DataTable, labelOf, useDataTable, type DataColumn } from '../kitTable';
import { EditIcon, PlayIcon, PlusIcon, TrashIcon } from '../icons';
import { useToast } from '../toast';
import { Button, Card, ConfirmDialog, Empty, ErrorBox, ICON_BUTTON, Input, Loading } from '../ui';
import { ProfileForm } from './ProfileForm';
import { ProfileTestDialog } from './ProfileTestDialog';
import { ProfileUsageDialog } from './ProfileUsageDialog';
// [infra-F0] F0-F3: the `http_api` kind (filter offered while an infra area is ON; profiles always listed)
import {
  InfraProfileTestDialog,
  isInfraProfile,
  useProfileKinds,
} from '../infra/credentials/profiles';
import { AccountForm, AccountUsedBy } from '../infra/credentials/CredentialAccountsCard';
import { useCredentialAccounts } from '../infra/credentials/accountLogin';
import { accountsApi, qka, type CredentialAccount } from '../../api/credentialAccounts';
import { endpoints, qk } from '../../api/endpoints';
import type { LdapSettings } from '../../api/types';
import { useInfraFeature } from '../../hooks/infraFeatures';

type KindFilter = 'all' | ProfileKind | 'account';

/** [1.11 stage G] one row of the one list: a profile, a shared login or the sign-in directory. */
export type CredentialRow =
  | { type: 'profile'; key: string; kind: string; name: string; profile: ConnectionProfile }
  | { type: 'account'; key: string; kind: 'account'; name: string; account: CredentialAccount }
  | { type: 'signin'; key: string; kind: 'ldap'; name: string; servers: string[]; domain: string };

/** The rows of the one list, profiles first (as listed by the server), then the shared logins,
 * then the sign-in directory; filtered by kind and name. */
export function credentialRows(
  profiles: ConnectionProfile[],
  accounts: CredentialAccount[],
  signin: { servers: string[]; domain: string; name: string } | null,
  kind: KindFilter,
  q: string,
): CredentialRow[] {
  const rows: CredentialRow[] = [
    ...profiles.map((p) => ({
      type: 'profile' as const,
      key: `p${p.id}`,
      kind: p.kind,
      name: p.name,
      profile: p,
    })),
    ...accounts.map((a) => ({
      type: 'account' as const,
      key: `a${a.id}`,
      kind: 'account' as const,
      name: a.name,
      account: a,
    })),
    ...(signin
      ? [
          {
            type: 'signin' as const,
            key: 'signin',
            kind: 'ldap' as const,
            name: signin.name,
            servers: signin.servers,
            domain: signin.domain,
          },
        ]
      : []),
  ];
  const needle = q.trim().toLowerCase();
  return rows.filter(
    (r) =>
      (kind === 'all' || r.kind === kind) && (!needle || r.name.toLowerCase().includes(needle)),
  );
}

/** Profiles matching the filters (the list is small; filtered client-side). */
export function filterProfiles(
  items: ConnectionProfile[],
  kind: KindFilter,
  q: string,
): ConnectionProfile[] {
  const needle = q.trim().toLowerCase();
  return items.filter(
    (p) =>
      (kind === 'all' || (p.kind as ProfileKind) === kind) &&
      (!needle || p.name.toLowerCase().includes(needle)),
  );
}

export function usageTotal(p: ConnectionProfile): number {
  return p.usage.groups + p.usage.devices + p.usage.discovery_profiles;
}

function UsedBy({ p, onOpen }: { p: ConnectionProfile; onOpen: () => void }) {
  const { t } = useTranslation();
  if (!usageTotal(p)) return <span className="text-ink-muted">{t('profiles.unused')}</span>;
  return (
    <button
      type="button"
      onClick={onOpen}
      className="text-start text-accent-ink hover:underline"
      aria-label={t('profiles.showUsage', { name: p.name })}
    >
      {t('profiles.usedByText', {
        groups: t('profiles.usedGroups', { count: p.usage.groups }),
        devices: t('profiles.usedDevices', { count: p.usage.devices }),
        discovery: t('profiles.usedDiscovery', { count: p.usage.discovery_profiles }),
      })}
    </button>
  );
}

function RowActions({
  p,
  onTest,
  onEdit,
  onDelete,
}: {
  p: ConnectionProfile;
  onTest: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="flex items-center justify-end gap-1">
      <Button
        size="sm"
        variant="ghost"
        className={ICON_BUTTON.sm}
        aria-label={t('profiles.testOne', { name: p.name })}
        title={t('profiles.test')}
        onClick={onTest}
      >
        <PlayIcon size={14} className="rtl:rotate-180" />
      </Button>
      <Button
        size="sm"
        variant="ghost"
        className={ICON_BUTTON.sm}
        aria-label={t('profiles.edit', { name: p.name })}
        title={t('common.edit')}
        onClick={onEdit}
      >
        <EditIcon size={14} />
      </Button>
      <Button
        size="sm"
        variant="ghost"
        className={ICON_BUTTON.sm}
        aria-label={t('profiles.delete', { name: p.name })}
        title={t('common.delete')}
        onClick={onDelete}
      >
        <TrashIcon size={14} />
      </Button>
    </div>
  );
}

export function ConnectionProfilesTab() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [kind, setKind] = useState<KindFilter>('all');
  const kinds = useProfileKinds();
  const [q, setQ] = useState('');
  const [editing, setEditing] = useState<ConnectionProfile | 'new' | null>(null);
  const [testing, setTesting] = useState<ConnectionProfile | null>(null);
  const [usage, setUsage] = useState<{ p: ConnectionProfile; blocked: boolean } | null>(null);
  const [deleting, setDeleting] = useState<ConnectionProfile | null>(null);
  const list = useQuery({ queryKey: qkp.list(), queryFn: () => profilesApi.list() });
  // [1.11 stage G] the shared logins in the same list (offered while WinRM / LDAP / SQL Server /
  // PowerShell profiles are; listed whenever one exists)
  const serversOn = useInfraFeature('infra_servers').on;
  const appsOn = useInfraFeature('infra_applications').on;
  const accountsOn = serversOn || appsOn;
  const accountsQ = useCredentialAccounts(true);
  const accounts = useMemo(() => accountsQ.data?.items ?? [], [accountsQ.data]);
  const showAccounts = accountsOn || accounts.length > 0;
  // [1.11 stage G] the sign-in directory, while the LDAP kind is offered and it is configured
  const ldapOffered = kinds.includes('ldap');
  const settings = useQuery({
    queryKey: qk.settings,
    queryFn: endpoints.settings,
    enabled: ldapOffered,
  });
  const ldap = (settings.data as { ldap?: LdapSettings } | undefined)?.ldap;
  const signinOn = ldapOffered && !!ldap && (ldap.servers.length > 0 || !!ldap.domain);
  const signinName = t('profiles.unified.signin');
  const signin = useMemo(
    () =>
      signinOn && ldap ? { servers: ldap.servers, domain: ldap.domain, name: signinName } : null,
    [signinOn, ldap, signinName],
  );
  const rows = useMemo(
    () => credentialRows(list.data?.items ?? [], showAccounts ? accounts : [], signin, kind, q),
    [list.data, accounts, showAccounts, signin, kind, q],
  );
  const [accountEditing, setAccountEditing] = useState<CredentialAccount | 'new' | null>(null);
  const [accountDeleting, setAccountDeleting] = useState<CredentialAccount | null>(null);
  const delAccount = useMutation({
    mutationFn: (a: CredentialAccount) => accountsApi.remove(a.id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qka.all });
      toast.push('success', t('profiles.deleted'));
      setAccountDeleting(null);
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'account_in_use')
        void qc.invalidateQueries({ queryKey: qka.all });
    },
  });

  const del = useMutation({
    mutationFn: (p: ConnectionProfile) => profilesApi.remove(p.id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkp.all });
      toast.push('success', t('profiles.deleted'));
      setDeleting(null);
    },
    onError: (e, p) => {
      // refused by the server (a use appeared meanwhile): show where it is used
      if (isApiError(e) && e.code === 'profile_in_use') {
        setDeleting(null);
        setUsage({ p, blocked: true });
        void qc.invalidateQueries({ queryKey: qkp.all });
      }
    },
  });
  const askDelete = (p: ConnectionProfile) => {
    del.reset();
    if (usageTotal(p) > 0) setUsage({ p, blocked: true });
    else setDeleting(p);
  };

  const all = [
    ...(list.data?.items ?? []),
    ...(showAccounts ? accounts : []),
    ...(signin ? [1] : []),
  ];
  const cols: DataColumn<CredentialRow>[] = [
    {
      id: 'name',
      label: t('profiles.name'),
      minWidth: 200,
      wrap: true,
      cell: (r) => {
        const description =
          r.type === 'profile'
            ? r.profile.description
            : r.type === 'account'
              ? r.account.description
              : t('profiles.unified.signinHint');
        const unreadable =
          r.type === 'profile'
            ? r.profile.credentials.credentials_unreadable
            : r.type === 'account' && r.account.credentials_unreadable;
        return (
          <>
            <div className="font-medium">
              <bdi>{r.name}</bdi>
            </div>
            {r.type === 'account' && r.account.username && (
              <div className="mt-0.5 text-xs text-ink-muted" dir="ltr">
                {r.account.username}
              </div>
            )}
            {r.type === 'signin' && (
              <div className="mt-0.5 text-xs text-ink-muted" dir="ltr">
                {r.servers.length ? r.servers.join(', ') : r.domain}
              </div>
            )}
            {description && (
              <div className="mt-0.5 max-w-[28rem] text-xs text-ink-muted" dir="auto">
                {description}
              </div>
            )}
            {unreadable && (
              <div className="mt-0.5 text-xs text-status-down">{t('profiles.unreadable')}</div>
            )}
          </>
        );
      },
    },
    {
      id: 'kind',
      label: t('profiles.kindLabel'),
      width: 140, // [infra-F0] fits "HTTPS API" / "API ב-HTTPS"; [1.11 stage G] and "Shared login" / "התחברות משותפת"
      cell: (r) => t(`profiles.kind.${r.kind}`),
    },
    {
      id: 'usedBy',
      label: t('profiles.usedBy'),
      minWidth: 220,
      wrap: true,
      cell: (r) =>
        r.type === 'profile' ? (
          <UsedBy p={r.profile} onOpen={() => setUsage({ p: r.profile, blocked: false })} />
        ) : r.type === 'account' ? (
          <AccountUsedBy uses={r.account.used_by} />
        ) : (
          <div>
            <span>{t('profiles.unified.signinUse')}</span>
            <Link
              to="/settings?tab=ldap"
              className="mt-0.5 block text-[13px] text-accent-ink hover:underline"
              data-testid="signin-open"
            >
              {t('profiles.unified.signinOpen')}
            </Link>
          </div>
        ),
    },
    {
      id: 'devices',
      label: t('profiles.devicesAffected'),
      numeric: true,
      width: 150,
      cell: (r) =>
        r.type === 'profile' ? r.profile.usage.devices_effective : r.type === 'account' ? '—' : '',
    },
    {
      id: 'actions',
      label: t('profiles.actions'),
      pin: 'end',
      fixed: true,
      width: 130,
      cell: (r) =>
        r.type === 'profile' ? (
          <RowActions
            p={r.profile}
            onTest={() => setTesting(r.profile)}
            onEdit={() => setEditing(r.profile)}
            onDelete={() => askDelete(r.profile)}
          />
        ) : r.type === 'account' ? (
          <div className="flex items-center justify-end gap-1">
            {accountsOn && (
              <Button
                size="sm"
                variant="ghost"
                className={ICON_BUTTON.sm}
                aria-label={t('profiles.unified.accountEdit', { name: r.name })}
                title={t('common.edit')}
                onClick={() => setAccountEditing(r.account)}
              >
                <EditIcon size={14} />
              </Button>
            )}
            <Button
              size="sm"
              variant="ghost"
              className={ICON_BUTTON.sm}
              aria-label={t('profiles.unified.accountDelete', { name: r.name })}
              title={
                r.account.used_by.length ? t('profiles.unified.accountInUse') : t('common.delete')
              }
              disabled={r.account.used_by.length > 0}
              onClick={() => {
                delAccount.reset();
                setAccountDeleting(r.account);
              }}
            >
              <TrashIcon size={14} />
            </Button>
          </div>
        ) : null,
    },
  ];
  const layout = useDataTable('connection-profiles', cols);
  return (
    <>
      <Card
        title={t('profiles.title')}
        anchor={cardAnchor('connectionProfiles')}
        keepTitleWords
        actions={
          <>
            <ColumnsMenu layout={layout} labelOf={(id) => labelOf(cols, id)} />
            <Button
              variant="primary"
              size="sm"
              onClick={() => (kind === 'account' ? setAccountEditing('new') : setEditing('new'))}
            >
              <PlusIcon size={14} /> {t('profiles.add')}
            </Button>
          </>
        }
      >
        <p className="m-0 mb-4 text-[13.5px] text-ink-muted">
          {kinds.length > 2 || showAccounts ? t('profiles.unified.intro') : t('profiles.intro')}
        </p>
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <ModeRadios
            label={t('profiles.kindLabel')}
            value={kind}
            onChange={setKind}
            options={[
              { value: 'all' as KindFilter, label: t('profiles.allKinds') },
              ...kinds.map((k) => ({
                value: k as KindFilter,
                label: t(`profiles.kind.${k}`),
              })),
              ...(showAccounts
                ? [{ value: 'account' as KindFilter, label: t('profiles.kind.account') }]
                : []),
            ]}
            testId="profiles-kind-filter"
          />
          <Input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder={t('profiles.search')}
            aria-label={t('profiles.search')}
            className="w-full sm:w-56"
          />
        </div>
        {list.isLoading && <Loading />}
        <ErrorBox error={list.error} />
        {list.isSuccess && !all.length && (
          <Empty>
            {t('profiles.none')} {t('profiles.noneHint')}
          </Empty>
        )}
        {list.isSuccess && all.length > 0 && !rows.length && <Empty>{t('profiles.noMatch')}</Empty>}
        {rows.length > 0 && (
          <>
            {/* 1.5.1 convention: the shared table, one card per profile when it does not fit */}
            <div className="-mx-[22px]">
              <DataTable
                layout={layout}
                columns={layout.columns}
                rows={rows}
                rowKey={(r) => r.key}
                rowProps={(r) => ({
                  'data-testid':
                    r.type === 'profile'
                      ? `profile-row-${r.profile.id}`
                      : r.type === 'account'
                        ? `account-row-${r.account.id}`
                        : 'signin-row',
                })}
                testId="profiles-table"
                cardsWhenNarrow
              />
            </div>
          </>
        )}

        <ProfileForm
          open={editing !== null}
          onClose={() => setEditing(null)}
          profile={editing && editing !== 'new' ? editing : undefined}
          defaultKind={kind === 'all' || kind === 'account' ? 'snmp' : kind}
          onPickAccount={
            accountsOn
              ? () => {
                  setEditing(null);
                  setAccountEditing('new');
                }
              : undefined
          }
        />
        <AccountForm
          open={accountEditing !== null}
          account={accountEditing && accountEditing !== 'new' ? accountEditing : null}
          onClose={() => setAccountEditing(null)}
        />
        <ConfirmDialog
          open={accountDeleting !== null}
          title={accountDeleting ? t('profiles.deleteTitle', { name: accountDeleting.name }) : ''}
          message={t('profiles.deleteConfirm')}
          onConfirm={() => accountDeleting && delAccount.mutate(accountDeleting)}
          onClose={() => setAccountDeleting(null)}
          busy={delAccount.isPending}
          error={delAccount.error}
        />
        {testing && isInfraProfile(testing) && (
          <InfraProfileTestDialog profile={testing} onClose={() => setTesting(null)} />
        )}
        {testing && !isInfraProfile(testing) && (
          <ProfileTestDialog
            open
            onClose={() => setTesting(null)}
            kind={testing.kind}
            name={testing.name}
            profileId={testing.id}
          />
        )}
        <ProfileUsageDialog
          profile={usage?.p ?? null}
          blocked={usage?.blocked}
          onClose={() => setUsage(null)}
        />
        <ConfirmDialog
          open={deleting !== null}
          title={deleting ? t('profiles.deleteTitle', { name: deleting.name }) : ''}
          message={t('profiles.deleteConfirm')}
          onConfirm={() => deleting && del.mutate(deleting)}
          onClose={() => setDeleting(null)}
          busy={del.isPending}
          error={del.error}
        />
      </Card>
    </>
  );
}
