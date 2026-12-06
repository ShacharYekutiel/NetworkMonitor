import { useEffect, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../api/client';
import { UserDeleteDashboards } from '../components/dash/UserDeleteDashboards';
import { TeamsTab } from '../components/teams/TeamsTab';
import { UsersTeamsTabs, useUsersTab } from '../components/teams/UsersTeamsTabs';
import { endpoints, qk, type UserInput } from '../api/endpoints';
import type { Language, Role, User } from '../api/types';
import { EditIcon, PlusIcon, TrashIcon } from '../components/icons';
import { useToast } from '../components/toast';
import {
  Button,
  CHIP,
  CHIP_TONE,
  cx,
  Checkbox,
  ConfirmDialog,
  ErrorBox,
  Field,
  GroupList,
  GroupTitle,
  Input,
  Loading,
  Modal,
  ModalActions,
  Notice,
  PageHeader,
  Select,
} from '../components/ui';
import { ActionRow, Avatar } from '../components/kit';
import { useAuth } from '../hooks/auth';
import { formatDateTime, formatRelative } from '../lib/format';
import { TokensTable } from '../components/TokensTable';
import { RevokeTokensCheckbox, activeTokenCount } from '../components/RevokeTokens';

/** [2b-3] Local / AD badge. */
export function SourceBadge({ source }: { source?: User['source'] }) {
  const { t } = useTranslation();
  // [3] oidc users are managed by Entra ID like AD users are by the directory
  const ldap = source === 'ldap' || source === 'oidc';
  return (
    <span className={cx(CHIP, ldap ? CHIP_TONE.accent : CHIP_TONE.neutral)}>
      {t(`user.source.${source === 'ldap' || source === 'oidc' ? source : 'local'}`)}
    </span>
  );
}

const USERNAME_RE = /^[A-Za-z0-9._-]{3,64}$/;

function UserModal({ open, onClose, user }: { open: boolean; onClose: () => void; user?: User }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const { user: me, setUser } = useAuth();
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<Role>('viewer');
  const [language, setLanguage] = useState<Language>('en');
  const [active, setActive] = useState(true);
  const [password, setPassword] = useState('');
  // [1.8.1] an admin password reset revokes the user's API tokens unless unchecked
  const [revoke, setRevoke] = useState(true);
  const resetting = !!user && !!password;
  const allTokens = useQuery({
    queryKey: qk.tokens(true),
    queryFn: () => endpoints.tokens(true),
    enabled: open && !!user,
  });

  useEffect(() => {
    if (!open) return;
    setUsername(user?.username ?? '');
    setEmail(user?.email ?? '');
    setRole(user?.role ?? 'viewer');
    setLanguage(user?.language ?? 'en');
    setActive(user?.is_active ?? true);
    setPassword('');
    setRevoke(true);
  }, [open, user]);

  const m = useMutation({
    mutationFn: (body: UserInput) =>
      user ? endpoints.updateUser(user.id, body) : endpoints.createUser(body),
    onSuccess: (u) => {
      void qc.invalidateQueries({ queryKey: qk.users });
      void qc.invalidateQueries({ queryKey: ['tokens'] });
      if (me && u.id === me.id) setUser(u);
      toast.push('success', t('common.saved'));
      onClose();
    },
  });

  const pwOk = user
    ? !password || (password.length >= 8 && password.length <= 128)
    : password.length >= 8 && password.length <= 128;
  const unameOk = user || USERNAME_RE.test(username);

  const ldap = user?.source === 'ldap' || user?.source === 'oidc';
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (ldap) {
      // [2b-3] AD-managed: only is_active and language may change (else 409 ldap_managed).
      m.mutate({ is_active: active, language });
      return;
    }
    if (!pwOk || !unameOk) return;
    const body: UserInput = { email: email.trim() || null, role, language };
    if (user) {
      body.is_active = active;
      if (password) {
        body.password = password;
        body.revoke_api_tokens = revoke;
      }
    } else {
      body.username = username.trim();
      body.password = password;
    }
    m.mutate(body);
  };

  return (
    <Modal open={open} onClose={onClose} title={user ? t('users.edit') : t('users.add')}>
      <form onSubmit={submit} className="space-y-3">
        {ldap && <Notice>{t('users.ldapManaged')}</Notice>}
        <Field
          label={t('users.username')}
          required
          hint={!unameOk ? t('validation.username') : undefined}
        >
          <Input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            disabled={!!user}
            dir="ltr"
            required
          />
        </Field>
        <Field label={t('users.email')}>
          <Input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            dir="ltr"
            disabled={ldap}
          />
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label={t('users.role')}>
            <Select value={role} onChange={(e) => setRole(e.target.value as Role)} disabled={ldap}>
              <option value="viewer">{t('role.viewer')}</option>
              <option value="admin">{t('role.admin')}</option>
            </Select>
          </Field>
          <Field label={t('users.language')}>
            <Select value={language} onChange={(e) => setLanguage(e.target.value as Language)}>
              <option value="en">English</option>
              <option value="he">עברית</option>
            </Select>
          </Field>
        </div>
        {!ldap && (
          <Field
            label={user ? t('users.newPassword') : t('users.password')}
            hint={user ? t('users.passwordKeepHint') : t('validation.passwordLength')}
            required={!user}
          >
            <Input
              type="password"
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              dir="ltr"
              required={!user}
            />
          </Field>
        )}
        {resetting && !ldap && (
          <RevokeTokensCheckbox
            checked={revoke}
            onChange={setRevoke}
            count={activeTokenCount(allTokens.data?.items, user?.id)}
          />
        )}
        {user && <Checkbox label={t('users.active')} checked={active} onChange={setActive} />}
        <ErrorBox error={m.error} />
        <ModalActions>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            type="submit"
            variant="primary"
            busy={m.isPending}
            disabled={!ldap && (!pwOk || !unameOk)}
          >
            {t('common.save')}
          </Button>
        </ModalActions>
      </form>
    </Modal>
  );
}

export function UsersPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const { user: me } = useAuth();
  const [tab, setTab, teamsOn] = useUsersTab();
  const q = useQuery({ queryKey: qk.users, queryFn: endpoints.users });
  const [editing, setEditing] = useState<User | 'new' | null>(null);
  const [deleting, setDeleting] = useState<User | null>(null);
  const del = useMutation({
    mutationFn: (u: User) => endpoints.deleteUser(u.id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.users });
      setDeleting(null);
    },
  });
  const dashboardsChoice =
    isApiError(del.error) && del.error.code === 'user_has_dashboards'
      ? (del.error.details?.[0] ?? {})
      : null;
  const items = q.data?.items ?? [];
  const admins = items.filter((u) => u.role === 'admin').length;

  return (
    <div>
      <PageHeader
        title={t('users.title')}
        subtitle={t('users.subtitle')}
        meta={
          q.data && (
            <>
              <span>{t('users.countAdmins', { count: admins })}</span>
              <span>{t('users.countViewers', { count: items.length - admins })}</span>
            </>
          )
        }
        actions={
          tab === 'users' ? (
            <Button variant="primary" onClick={() => setEditing('new')}>
              <PlusIcon size={14} /> {t('users.add')}
            </Button>
          ) : undefined
        }
      />
      {/* [teams-T] Users / Teams (only while the feature is on) */}
      {teamsOn && <UsersTeamsTabs value={tab} onChange={setTab} />}
      {tab === 'teams' && <TeamsTab />}
      {tab === 'users' && (
        <>
          {q.isLoading && <Loading />}
          <ErrorBox error={q.error} className="mb-3" />
          {q.data && (
            <GroupList label={t('users.title')}>
              {items.map((u) => (
                <ActionRow
                  key={u.id}
                  testId="user-row"
                  wrap
                  dim={!u.is_active}
                  lead={<Avatar name={u.username} />}
                  onClick={() => setEditing(u)}
                  title={
                    <>
                      <bdi dir="ltr" className="font-display">
                        {u.username}
                      </bdi>
                      {me?.id === u.id && (
                        <span className="ms-1.5 text-[13px] font-normal text-ink-muted">
                          ({t('users.you')})
                        </span>
                      )}
                      {u.display_name && (
                        <span className="ms-2 text-[13px] font-normal text-ink-muted">
                          <bdi dir="auto">{u.display_name}</bdi>
                        </span>
                      )}
                    </>
                  }
                  subtitle={
                    <>
                      {t(`role.${u.role}`)}
                      {' · '}
                      {t(
                        `user.source.${u.source === 'ldap' || u.source === 'oidc' ? u.source : 'local'}`,
                      )}
                      {u.email && (
                        <>
                          {' · '}
                          <bdi dir="ltr">{u.email}</bdi>
                        </>
                      )}
                      {u.language === 'he' ? ' · עברית' : ' · English'}
                      {!u.is_active && ` · ${t('users.inactive')}`}
                    </>
                  }
                  end={
                    <>
                      <span
                        className="num me-2 whitespace-nowrap text-sm font-medium text-ink-muted"
                        title={`${t('users.lastLogin')}: ${formatDateTime(u.last_login_at)}`}
                      >
                        {u.last_login_at
                          ? formatRelative(u.last_login_at)
                          : t('users.neverLoggedIn')}
                      </span>
                      <Button
                        size="sm"
                        variant="ghost"
                        aria-label={t('common.edit')}
                        onClick={() => setEditing(u)}
                      >
                        <EditIcon size={14} />
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        aria-label={t('common.delete')}
                        disabled={me?.id === u.id}
                        onClick={() => setDeleting(u)}
                      >
                        <TrashIcon size={14} />
                      </Button>
                    </>
                  }
                />
              ))}
            </GroupList>
          )}
          <section aria-labelledby="all-tokens" className="mt-[26px]">
            <GroupTitle id="all-tokens">{t('tokens.allTitle')}</GroupTitle>
            <TokensTable all />
          </section>
        </>
      )}
      <UserModal
        open={editing !== null}
        onClose={() => setEditing(null)}
        user={editing && editing !== 'new' ? editing : undefined}
      />
      <ConfirmDialog
        open={!!deleting}
        title={t('users.deleteTitle')}
        message={t('common.deleteConfirm', { name: deleting?.username })}
        onConfirm={() => deleting && del.mutate(deleting)}
        onClose={() => {
          setDeleting(null);
          del.reset();
        }}
        busy={del.isPending}
        error={dashboardsChoice ? null : del.error}
      />
      {/* [dash-D1] the user owns personal dashboards: the admin chooses what happens to them */}
      {deleting && dashboardsChoice && (
        <UserDeleteDashboards
          user={deleting}
          count={Number(dashboardsChoice.count ?? 0)}
          onDone={() => {
            setDeleting(null);
            del.reset();
          }}
          onClose={() => del.reset()}
        />
      )}
    </div>
  );
}
