// [infra-S3] S3-F5: the AD computer import wizard under Discovery (api.md § [infra-S3]
// `/api/discovery/ad-import/*`, architecture § IT.8.8, design § 6.5 item 2). Steps:
// 0. [18fe6ab] Connection: a winrm credential (below), or the AD login settings' own connection
//    (`GET /api/discovery/ad-import/sources`; offered disabled with its reason when not available):
//    then no DC / TLS / credential / password field — the domain and servers are shown read-only, a
//    TLS failure (`login_settings_tls`) points to Settings › Active Directory, and a `409
//    login_settings_unavailable` says why.
// 1. Source — domain controller, LDAPS or StartTLS (plain LDAP is never offered), port, the `winrm`
//    credential (a profile, or a device's effective one: its UPN is the bind name), certificate check
//    or pin; the password only when the server asks for it (`422 secret_required`: the stored one
//    goes only to a DC that is a device using that credential). Typed for this wizard only: held in
//    memory while it is open, cleared when the DC or the credential changes, never stored or shown.
// 2. Scope — the OU (read one level at a time from the OU tree, or typed; empty = the domain root the
//    server reads from the RootDSE, shown as `root_dn`) and the filter terms.
// TLS (8ea4947): the system store, an optional DC CA (else the credential's own CA), or a pin with
//    the check off (no unverified mode); a `tls` failure offers the pin of the DC's certificate.
//    The password is asked only when `secret_required` names ["body","password"].
// 3. Preview — nothing stored: each computer with its match and the proposed action, changeable per
//    row (an ambiguous match is never linked; an existing device is not offered again); a capped
//    result says so and names the setting to raise (`infra_ad_import_max`), never cut silently.
// 4. Import — group and templates (≤ 10); the click builds the body; then the result counts.
import { useEffect, useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { qk } from '../../../api/endpoints';
import { infraApi } from '../../../api/infra';
import {
  AD_IMPORT_TEMPLATES_MAX,
  AD_PORT,
  adImportApi,
  type AdAction,
  type AdImportApply,
  type AdImportItem,
  type AdImportPreview,
  type AdAnyRequest,
  type AdImportSources,
  type AdLdapProfile,
  type AdImportResult,
  type AdOu,
  type AdTls,
} from '../../../api/infraServers';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { ModeRadios } from '../../CredentialModePicker';
import { DevicePicker } from '../../Dependency';
import { l10n } from '../../dash/widgetUtil';
import { GroupSelect } from '../../EntityForms';
import { RADIO, ToggleChip } from '../../kit';
import { StatusGlyph } from '../../Status';
import {
  Button,
  Checkbox,
  cx,
  ErrorBox,
  Field,
  Input,
  Modal,
  Notice,
  Select,
  Textarea,
} from '../../ui';
import { PinOffer } from '../credentials/HttpApiTestDialog';
import { normalisePin } from '../credentials/httpApiForm';
import { useWinrmProfiles } from '../credentials/profiles';
import { limitAnchor } from '../settings/InfraLimits';
import {
  AD_FORM_DEFAULT,
  adActions,
  adChosen,
  adImportBody,
  adLdapFailureOf,
  adLoginSettingsUnavailable,
  adRequest,
  adScopeErrors,
  adSecretRequired,
  adSource,
  adSourceErrors,
  type AdForm,
} from './adImport';

type Step = 'source' | 'scope' | 'preview' | 'import' | 'done';
const STEPS: Step[] = ['source', 'scope', 'preview', 'import'];
/** Sign-in methods whose credential has a UPN and password for the LDAP simple bind. */
const BIND_AUTHS = ['kerberos', 'ntlm', 'basic'];

/** A failed directory call: the server's reason in the viewer's language, else the error box. */
/**
 * A failed directory call: the step (connect / tls / rootdse / bind / search) and the server's reason
 * in the viewer's language, else the error box. A certificate check failure (`tls`) with the DC's
 * fingerprint offers the pin (it sets the pin and turns the check off: no unverified mode) and the
 * hint to use the DC's FQDN.
 */
function LdapError({
  error,
  pinned,
  onPin,
}: {
  error: unknown;
  /** the form's current pin (normalised) */
  pinned: string;
  onPin: (sha: string) => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  if (!error || adSecretRequired(error)) return null;
  const unavailable = adLoginSettingsUnavailable(error);
  if (unavailable)
    return (
      <Notice tone="warning" className="text-[13px]">
        <span data-testid="ad-login-unavailable" data-reason={unavailable}>
          {ti('s3.ad.ls.unavailable', {
            reason: ti(`s3.ad.ls.reason.${unavailable}`, { defaultValue: unavailable }),
          })}{' '}
          <Link to="/settings?tab=ldap" className="text-accent-ink underline underline-offset-2">
            {ti('s3.ad.ls.settingsLink')}
          </Link>
        </span>
      </Notice>
    );
  const f = adLdapFailureOf(error);
  if (f?.reason === 'login_settings_tls')
    return (
      <Notice tone="warning" className="text-[13px]">
        <span data-testid="ad-ldap-error" data-step={f.step ?? ''} data-reason={f.reason}>
          <strong>{ti('s3.ad.ldapStep.tls')}: </strong>
          {ti('s3.ad.ls.tls')}{' '}
          <Link
            to="/settings?tab=ldap"
            className="text-accent-ink underline underline-offset-2"
            data-testid="ad-ls-settings-link"
          >
            {ti('s3.ad.ls.settingsLink')}
          </Link>
        </span>
      </Notice>
    );
  const text = f?.message_l10n ? serverText('', f.message_l10n, i18n.language) : '';
  if (f && (text || f.step)) {
    const sha = f.step === 'tls' ? (f.certificate_sha256 ?? null) : null;
    return (
      <div className="grid gap-2">
        <Notice tone="warning" className="text-[13px]">
          <span data-testid="ad-ldap-error" data-step={f.step ?? ''} data-reason={f.reason ?? ''}>
            {f.step && (
              <strong>{ti(`s3.ad.ldapStep.${f.step}`, { defaultValue: f.step })}: </strong>
            )}
            {text || ti('s3.ad.ldapFailed')}
            {f.step === 'tls' && <> {ti('s3.ad.tlsHint')}</>}
          </span>
        </Notice>
        {sha && <PinOffer sha={sha} pinned={pinned === sha} onPin={onPin} testIdPrefix="ad" />}
        {sha && pinned === sha && (
          <span className="text-xs text-ink-muted" data-testid="ad-pinned-retry">
            {ti('s3.ad.pinnedRetry')}
          </span>
        )}
      </div>
    );
  }
  return <ErrorBox error={error} />;
}

/**
 * [18fe6ab] the connection. [1.11 stage G] LDAP connections in one list: first an LDAP connection
 * profile of Settings › Connection profiles (`ldap_profile`), then the sign-in directory (the AD
 * login settings' own, when available), then — as before 1.11 — a domain controller typed here
 * with a WinRM credential (deprecated, still served).
 */
function SourceChoice({
  value,
  onChange,
  sources,
  loading,
}: {
  value: AdForm['source'];
  onChange: (v: AdForm['source']) => void;
  sources: AdImportSources | undefined;
  loading: boolean;
}) {
  const ti = useInfraT();
  const ls = sources?.login_settings;
  const lsOk = ls?.available === true;
  const profiles = sources?.ldap_profiles ?? [];
  return (
    <div
      role="radiogroup"
      aria-label={ti('s3.ad.ls.choose')}
      className="grid gap-1.5 text-[14px]"
      data-testid="ad-source"
    >
      <span className="text-[13.5px] text-ink-muted">{ti('s3.ad.ls.choose')}</span>
      {sources?.ldap_profiles !== undefined && (
        <label className={cx('flex items-start gap-2', !profiles.length && 'opacity-60')}>
          <input
            type="radio"
            className={RADIO}
            name="ad-source"
            disabled={!profiles.length}
            checked={value === 'ldap_profile'}
            onChange={() => onChange('ldap_profile')}
            data-testid="ad-source-profile"
          />
          <span>
            {ti('s3.ad.ls.profile')}
            {!loading && !profiles.length && (
              <span className="block text-xs text-ink-muted" data-testid="ad-source-profile-none">
                {ti('s3.ad.ls.profileNone')}
              </span>
            )}
          </span>
        </label>
      )}
      {sources?.ldap_profiles !== undefined && (
        <>
          <label className={cx('flex items-start gap-2', !lsOk && 'opacity-60')}>
            <input
              type="radio"
              className={RADIO}
              name="ad-source"
              disabled={!lsOk}
              checked={value === 'login_settings'}
              onChange={() => onChange('login_settings')}
              data-testid="ad-source-login"
            />
            <span>
              {sources?.ldap_profiles !== undefined ? ti('s3.ad.ls.signin') : ti('s3.ad.ls.login')}
              {!loading && ls && !lsOk && (
                <span
                  className="block text-xs text-ink-muted"
                  data-testid="ad-source-login-reason"
                  data-reason={ls.reason ?? ''}
                >
                  {ti('s3.ad.ls.notAvailable', {
                    reason: ti(`s3.ad.ls.reason.${ls.reason ?? 'not_configured'}`, {
                      defaultValue: ls.reason ?? '',
                    }),
                  })}
                </span>
              )}
            </span>
          </label>
          <label className="flex items-start gap-2">
            <input
              type="radio"
              className={RADIO}
              name="ad-source"
              checked={value === 'winrm_credential'}
              onChange={() => onChange('winrm_credential')}
              data-testid="ad-source-credential"
            />
            <span>
              {sources?.ldap_profiles !== undefined
                ? ti('s3.ad.ls.other')
                : ti('s3.ad.ls.credential')}
            </span>
          </label>
        </>
      )}
      {!(sources?.ldap_profiles !== undefined) && (
        <>
          <label className="flex items-start gap-2">
            <input
              type="radio"
              className={RADIO}
              name="ad-source"
              checked={value === 'winrm_credential'}
              onChange={() => onChange('winrm_credential')}
              data-testid="ad-source-credential"
            />
            <span>
              {sources?.ldap_profiles !== undefined
                ? ti('s3.ad.ls.other')
                : ti('s3.ad.ls.credential')}
            </span>
          </label>
          <label className={cx('flex items-start gap-2', !lsOk && 'opacity-60')}>
            <input
              type="radio"
              className={RADIO}
              name="ad-source"
              disabled={!lsOk}
              checked={value === 'login_settings'}
              onChange={() => onChange('login_settings')}
              data-testid="ad-source-login"
            />
            <span>
              {sources?.ldap_profiles !== undefined ? ti('s3.ad.ls.signin') : ti('s3.ad.ls.login')}
              {!loading && ls && !lsOk && (
                <span
                  className="block text-xs text-ink-muted"
                  data-testid="ad-source-login-reason"
                  data-reason={ls.reason ?? ''}
                >
                  {ti('s3.ad.ls.notAvailable', {
                    reason: ti(`s3.ad.ls.reason.${ls.reason ?? 'not_configured'}`, {
                      defaultValue: ls.reason ?? '',
                    }),
                  })}
                </span>
              )}
            </span>
          </label>
        </>
      )}
    </div>
  );
}

/** [1.11 stage G] which LDAP connection of the list, and where it goes (never its account). */
function LdapProfilePick({
  profiles,
  value,
  onChange,
}: {
  profiles: AdLdapProfile[];
  value: number | null;
  onChange: (id: number) => void;
}) {
  const ti = useInfraT();
  const cur = profiles.find((p) => p.id === value);
  return (
    <div className="grid gap-2" data-testid="ad-ldap-profile">
      <Field label={ti('s3.ad.ls.profilePick')} required help="help.adImport.ldapProfile">
        <Select
          value={value === null ? '' : String(value)}
          onChange={(e) => onChange(Number(e.target.value))}
          className="sm:max-w-sm"
          data-testid="ad-ldap-profile-select"
        >
          {profiles.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </Select>
      </Field>
      {cur && (
        <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-[13.5px]">
          <dt className="text-ink-muted">{ti('s3.ad.ls.profileServers')}</dt>
          <dd className="m-0" data-testid="ad-ldap-profile-servers">
            {cur.source === 'login_settings' ? (
              ti('s3.ad.ls.signin')
            ) : cur.hosts.length ? (
              <bdi dir="ltr">{cur.hosts.join(', ')}</bdi>
            ) : (
              ti('s3.ad.ls.fromDns', { domain: cur.domain ?? '' })
            )}
          </dd>
          <dd className="col-span-2 m-0 text-xs text-ink-subtle">{ti('s3.ad.ls.profileHint')}</dd>
        </dl>
      )}
    </div>
  );
}

/** The login settings' connection, read-only (never the bind DN or the password). */
function LoginSettingsInfo({ ls }: { ls: AdImportSources['login_settings'] }) {
  const ti = useInfraT();
  return (
    <dl
      className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-[13.5px]"
      data-testid="ad-ls-info"
    >
      <dt className="text-ink-muted">{ti('s3.ad.ls.domain')}</dt>
      <dd className="m-0">
        <bdi dir="ltr">{ls.domain ?? '—'}</bdi>
      </dd>
      <dt className="text-ink-muted">{ti('s3.ad.ls.servers')}</dt>
      <dd className="m-0" data-testid="ad-ls-servers">
        {ls.servers_from_dns || ls.servers.length === 0 ? (
          ti('s3.ad.ls.fromDns', { domain: ls.domain ?? '' })
        ) : (
          <bdi dir="ltr">{ls.servers.join(', ')}</bdi>
        )}
      </dd>
      <dt className="text-ink-muted">{ti('s3.ad.tls')}</dt>
      <dd className="m-0">
        {ti(`s3.ad.${ls.security}`, { port: AD_PORT[ls.security] })}
        {' · '}
        {ls.tls_verify ? ti('s3.ad.ls.verifyOn') : ti('s3.ad.ls.verifyOff')}
      </dd>
      <dd className="col-span-2 m-0 text-xs text-ink-subtle">{ti('s3.ad.ls.hint')}</dd>
    </dl>
  );
}

function StepBar({ step }: { step: Step }) {
  const ti = useInfraT();
  const at = STEPS.indexOf(step === 'done' ? 'import' : step);
  return (
    <ol
      className="m-0 flex list-none flex-wrap gap-x-3 gap-y-1 p-0 text-[12.5px]"
      data-testid="ad-steps"
    >
      {STEPS.map((s, i) => (
        <li
          key={s}
          aria-current={i === at ? 'step' : undefined}
          className={cx(i === at ? 'font-semibold text-ink' : 'text-ink-muted')}
        >
          {formatNumber(i + 1, 0)}. {ti(`s3.ad.step.${s}`)}
        </li>
      ))}
    </ol>
  );
}

/** One OU with its children read on demand (one level per request). */
function OuNode({
  ou,
  tree,
  open,
  loading,
  selected,
  onToggle,
  onPick,
}: {
  ou: AdOu;
  tree: Record<string, AdOu[]>;
  open: Set<string>;
  loading: string | null;
  selected: string;
  onToggle: (dn: string) => void;
  onPick: (dn: string) => void;
}) {
  const ti = useInfraT();
  const isOpen = open.has(ou.dn);
  const kids = tree[ou.dn];
  return (
    <li data-testid="ad-ou" data-dn={ou.dn}>
      <div className="flex min-w-0 items-center gap-1.5">
        {ou.children ? (
          <button
            type="button"
            className="w-6 shrink-0 rounded text-ink-muted hover:bg-surface-2"
            aria-expanded={isOpen}
            aria-label={isOpen ? ti('s3.ad.collapse') : ti('s3.ad.expand')}
            onClick={() => onToggle(ou.dn)}
            data-testid="ad-ou-toggle"
          >
            {loading === ou.dn ? '…' : isOpen ? '−' : '+'}
          </button>
        ) : (
          <span className="w-6 shrink-0" />
        )}
        <button
          type="button"
          className={cx(
            'min-w-0 truncate rounded px-1.5 py-0.5 text-start hover:bg-surface-2',
            selected === ou.dn && 'bg-accent-soft font-medium text-accent-ink',
          )}
          onClick={() => onPick(ou.dn)}
          title={ou.dn}
          data-testid="ad-ou-pick"
        >
          <bdi dir="auto">{ou.name}</bdi>
        </button>
      </div>
      {isOpen && kids && kids.length > 0 && (
        <ul className="m-0 list-none ps-5">
          {kids.map((k) => (
            <OuNode
              key={k.dn}
              ou={k}
              tree={tree}
              open={open}
              loading={loading}
              selected={selected}
              onToggle={onToggle}
              onPick={onPick}
            />
          ))}
        </ul>
      )}
    </li>
  );
}

/** "Showing N of M — narrow the OU or the filter; the limit is <setting>" (never a silent cut). */
export function AdCapLine({ p }: { p: AdImportPreview }) {
  const ti = useInfraT();
  if (!p.capped) return null;
  return (
    <div
      className="flex items-start gap-1.5 text-[13px] text-status-warning"
      data-testid="ad-capped"
    >
      <span className="mt-0.5 shrink-0">
        <StatusGlyph status="warning" size={14} />
      </span>
      <span className="min-w-0">
        {ti('s3.ad.capped', {
          shown: formatNumber(p.items.length, 0),
          total: formatNumber(p.total, 0),
          cap: formatNumber(p.cap, 0),
        })}{' '}
        <span className="text-ink-muted">
          {ti('s3.ad.raise')}{' '}
          <Link
            to={`/settings?tab=features#${limitAnchor(p.setting)}`}
            className="text-accent-ink underline underline-offset-2"
            data-testid="ad-capped-setting"
          >
            {ti(`limits.name.${p.setting}`)}
          </Link>
        </span>
      </span>
    </div>
  );
}

function PreviewTable({
  p,
  choices,
  setChoice,
}: {
  p: AdImportPreview;
  choices: Record<string, AdAction>;
  setChoice: (guid: string, a: AdAction) => void;
}) {
  const ti = useInfraT();
  const sk = p.skipped;
  return (
    <div className="grid gap-2" data-testid="ad-preview">
      <p className="m-0 text-[13px] text-ink-muted" data-testid="ad-preview-counts">
        {ti('s3.ad.found', { count: p.items.length, n: formatNumber(p.items.length, 0) })}
        {sk.disabled + sk.stale + sk.not_server > 0 && (
          <>
            {' · '}
            {ti('s3.ad.skippedCounts', {
              disabled: formatNumber(sk.disabled, 0),
              stale: formatNumber(sk.stale, 0),
              notServer: formatNumber(sk.not_server, 0),
            })}
          </>
        )}
      </p>
      <AdCapLine p={p} />
      {p.items.length === 0 ? (
        <p className="m-0 text-sm text-ink-muted" data-testid="ad-preview-empty">
          {ti('s3.ad.none')}
        </p>
      ) : (
        <div className="max-h-[50vh] overflow-auto rounded-lg border border-line">
          <table className="w-full min-w-[36rem] border-collapse text-[13px]">
            <thead className="sticky top-0 bg-surface-2 text-start text-xs text-ink-muted">
              <tr>
                <th className="px-2 py-1.5 text-start font-medium">{ti('s3.ad.col.name')}</th>
                <th className="px-2 py-1.5 text-start font-medium">{ti('s3.ad.col.os')}</th>
                <th className="px-2 py-1.5 text-start font-medium">{ti('s3.ad.col.lastLogon')}</th>
                <th className="px-2 py-1.5 text-start font-medium">{ti('s3.ad.col.match')}</th>
                <th className="px-2 py-1.5 text-start font-medium">{ti('s3.ad.col.action')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {p.items.map((it) => (
                <PreviewRow
                  key={it.guid}
                  it={it}
                  choice={adChosen(it, choices)}
                  setChoice={setChoice}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function PreviewRow({
  it,
  choice,
  setChoice,
}: {
  it: AdImportItem;
  choice: AdAction | null;
  setChoice: (guid: string, a: AdAction) => void;
}) {
  const ti = useInfraT();
  const actions = adActions(it);
  return (
    <tr
      data-testid="ad-row"
      data-guid={it.guid}
      data-proposed={it.proposed}
      data-choice={choice ?? ''}
    >
      <td className="px-2 py-1.5 align-top">
        <bdi dir="ltr" className="font-medium">
          {it.name}
        </bdi>
        {it.dns_host_name && (
          <span className="block text-xs text-ink-muted">
            <bdi dir="ltr">{it.dns_host_name}</bdi>
          </span>
        )}
      </td>
      <td className="px-2 py-1.5 align-top">
        {it.os ? <bdi dir="ltr">{it.os}</bdi> : <span className="text-ink-subtle">—</span>}
        {it.os_version && (
          <span className="block text-xs text-ink-muted">
            <bdi dir="ltr">{it.os_version}</bdi>
          </span>
        )}
      </td>
      <td className="whitespace-nowrap px-2 py-1.5 align-top">
        {it.last_logon ? formatDateTime(it.last_logon) : <span className="text-ink-subtle">—</span>}
      </td>
      <td className="px-2 py-1.5 align-top">
        {it.ambiguous ? (
          <span className="text-xs text-status-warning" data-testid="ad-ambiguous">
            {ti('s3.ad.ambiguous')}
          </span>
        ) : it.match ? (
          <span data-testid="ad-match">
            <bdi dir="auto">{it.match.device_name}</bdi>{' '}
            <span className="text-xs text-ink-muted">
              ({ti(`s1.promoteDlg.by.${it.match.by}`)})
            </span>
          </span>
        ) : (
          <span className="text-ink-subtle">—</span>
        )}
      </td>
      <td className="px-2 py-1.5 align-top">
        {actions.length === 0 ? (
          <span className="text-xs text-ink-muted" data-testid="ad-existing">
            {ti('s3.ad.existing')}
          </span>
        ) : (
          <Select
            value={choice ?? ''}
            onChange={(e) => setChoice(it.guid, e.target.value as AdAction)}
            aria-label={ti('s3.ad.actionFor', { name: it.name })}
            className="min-w-[8rem] py-1 text-[13px]"
            data-testid="ad-action"
          >
            {actions.map((a) => (
              <option key={a} value={a}>
                {ti(`s3.ad.action.${a}`)}
              </option>
            ))}
          </Select>
        )}
      </td>
    </tr>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="grid gap-3">
      <h3 className="m-0 text-[14px] font-semibold">{title}</h3>
      {children}
    </section>
  );
}

export function AdImportDialog({ onClose }: { onClose: () => void }) {
  const ti = useInfraT();
  const { t, i18n } = useTranslation();
  const qc = useQueryClient();
  const [step, setStep] = useState<Step>('source');
  const [f, setF] = useState<AdForm>(AD_FORM_DEFAULT);
  // the stored-secret rule: asked only after the server says so; never kept past this dialog
  const [needPassword, setNeedPassword] = useState(false);
  const [password, setPassword] = useState('');
  const [tree, setTree] = useState<Record<string, AdOu[]>>({});
  // the domain root as the server resolved it (RootDSE), from the OU tree or the preview
  const [rootDn, setRootDn] = useState<string | null>(null);
  const [openOus, setOpenOus] = useState<Set<string>>(new Set());
  const [ouLoading, setOuLoading] = useState<string | null>(null);
  const [ouError, setOuError] = useState<unknown>(null);
  const [preview, setPreview] = useState<AdImportPreview | null>(null);
  const [choices, setChoices] = useState<Record<string, AdAction>>({});
  const [groupId, setGroupId] = useState<number | null>(null);
  const [templates, setTemplates] = useState<string[]>([]);
  const [result, setResult] = useState<AdImportResult | null>(null);

  // [18fe6ab] whether the AD login settings' connection can be used (asked while the dialog is open)
  const sources = useQuery({
    queryKey: ['infra', 'adImportSources'],
    queryFn: adImportApi.sources,
  });
  const profiles = useWinrmProfiles(true);
  const usable = (profiles.data?.items ?? []).filter((p) =>
    BIND_AUTHS.includes(p.credentials?.auth ?? ''),
  );
  const chosenHasCa =
    f.credKind === 'profile' &&
    !!usable.find((p) => p.id === f.profileId)?.credentials?.ca_pem &&
    !f.caPem.trim();
  const pinNow = normalisePin(f.pin);
  // the pin offer of a tls failure: pin this certificate and turn the check off (only with a pin)
  const pinIt = (sha: string) => setF((v) => ({ ...v, pin: sha, verifyTls: false }));
  const tpl = useQuery({
    queryKey: ['infra', 'templates'],
    queryFn: infraApi.templates,
    enabled: step === 'import',
  });

  // [1.11 stage G] the LDAP list first: with a connection there, it is the starting choice (once,
  // before the user picked anything; a later pick is never changed)
  const [picked, setPicked] = useState(false);
  const firstProfile = sources.data?.ldap_profiles?.[0]?.id ?? null;
  useEffect(() => {
    if (!picked && firstProfile !== null)
      setF((v) =>
        v.source === 'winrm_credential' && !v.dcHost
          ? { ...v, source: 'ldap_profile', ldapProfileId: firstProfile }
          : v,
      );
  }, [picked, firstProfile]);
  // another DC or credential: a typed password never goes to it, and what was read no longer applies
  const sourceKey = `${f.source}|${f.dcHost.trim()}|${f.tls}|${f.port}|${f.credKind}|${f.profileId}|${f.deviceId}|${f.ldapProfileId}`;
  useEffect(() => {
    setPassword('');
    setNeedPassword(false);
    setTree({});
    setRootDn(null);
    setOpenOus(new Set());
    setOuError(null);
    setPreview(null);
  }, [sourceKey]);
  // (the dialog is unmounted on close, which drops a typed password with the rest of its state)

  // the scope step always runs a new preview before going on, so its edits need no reset
  const edit = (x: Partial<AdForm>) => setF((v) => ({ ...v, ...x }));
  const pw = needPassword && password ? password : null;
  const srcErrs = adSourceErrors(f);
  const scopeErrs = adScopeErrors(f);
  const passwordMissing = needPassword && !password;
  const onSecret = (e: unknown) => {
    if (adSecretRequired(e)) setNeedPassword(true);
  };

  const loadOu = async (parent?: string) => {
    if (srcErrs.length || passwordMissing) return;
    setOuLoading(parent ?? '');
    setOuError(null);
    try {
      const r = await adImportApi.ouTree({
        ...adSource(f, pw, false),
        ...(parent ? { parent_dn: parent } : {}),
      });
      setTree((x) => ({ ...x, [parent ?? '']: r.items }));
      if (!parent && r.root_dn) setRootDn(r.root_dn);
      if (parent) setOpenOus((o) => new Set(o).add(parent));
    } catch (e) {
      onSecret(e);
      setOuError(e);
    } finally {
      setOuLoading(null);
    }
  };
  const toggleOu = (dn: string) => {
    if (openOus.has(dn)) {
      setOpenOus((o) => {
        const n = new Set(o);
        n.delete(dn);
        return n;
      });
    } else if (tree[dn]) setOpenOus((o) => new Set(o).add(dn));
    else void loadOu(dn);
  };

  const runPreview = useMutation({
    mutationFn: (body: AdAnyRequest) => adImportApi.preview(body),
    onSuccess: (r) => {
      setPreview(r);
      if (r.root_dn && !f.baseDn.trim()) setRootDn(r.root_dn);
      setChoices({});
      setStep('preview');
    },
    onError: onSecret,
  });
  const runImport = useMutation({
    mutationFn: (body: AdImportApply) => adImportApi.apply(body),
    onSuccess: (r) => {
      setResult(r);
      setStep('done');
      setPassword('');
      void qc.invalidateQueries({ queryKey: qk.tree });
    },
    onError: onSecret,
  });

  const importable = (preview?.items ?? []).filter((it) => {
    const c = adChosen(it, choices);
    return c === 'create' || c === 'link';
  }).length;

  const passwordBlock = needPassword && step !== 'done' && (
    <div className="grid gap-2" data-testid="ad-password-block">
      <Notice tone="warning" className="text-[13px]">
        {ti('s3.ad.passwordNeeded')}
      </Notice>
      <Field label={ti('s3.ad.password')} hint={ti('s3.ad.passwordHint')} required>
        <Input
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          className="sm:max-w-sm"
          data-testid="ad-password"
        />
      </Field>
    </div>
  );

  const footer = (() => {
    const cancel = (
      <Button onClick={onClose}>
        {step === 'done' ? t('common.close') : ti('dash.set.cancel')}
      </Button>
    );
    const back = (to: Step) => (
      <Button onClick={() => setStep(to)} data-testid="ad-back">
        {ti('s3.ad.back')}
      </Button>
    );
    switch (step) {
      case 'source':
        return (
          <>
            {cancel}
            <Button
              variant="primary"
              disabled={
                srcErrs.length > 0 ||
                passwordMissing ||
                (f.source === 'login_settings' && sources.data?.login_settings.available !== true)
              }
              onClick={() => {
                setStep('scope');
                if (!tree['']) void loadOu();
              }}
              data-testid="ad-next"
            >
              {ti('s3.ad.next')}
            </Button>
          </>
        );
      case 'scope':
        return (
          <>
            {cancel}
            {back('source')}
            <Button
              variant="primary"
              disabled={scopeErrs.length > 0 || srcErrs.length > 0 || passwordMissing}
              busy={runPreview.isPending}
              onClick={() => runPreview.mutate(adRequest(f, pw))}
              data-testid="ad-preview-run"
            >
              {ti('s3.ad.preview')}
            </Button>
          </>
        );
      case 'preview':
        return (
          <>
            {cancel}
            {back('scope')}
            <Button
              variant="primary"
              disabled={importable === 0}
              onClick={() => setStep('import')}
              data-testid="ad-next"
            >
              {ti('s3.ad.next')}
            </Button>
          </>
        );
      case 'import':
        return (
          <>
            {cancel}
            {back('preview')}
            <Button
              variant="primary"
              disabled={groupId === null || !preview || importable === 0 || passwordMissing}
              busy={runImport.isPending}
              onClick={() =>
                runImport.mutate(adImportBody(f, pw, groupId!, templates, preview!.items, choices))
              }
              data-testid="ad-import-run"
            >
              {ti('s3.ad.import', { count: importable, n: formatNumber(importable, 0) })}
            </Button>
          </>
        );
      default:
        return cancel;
    }
  })();

  return (
    <Modal
      open
      wide
      title={ti('s3.ad.title')}
      onClose={onClose}
      testId="ad-import-dialog"
      footer={footer}
    >
      <div className="grid gap-4" data-step={step}>
        <StepBar step={step} />
        {step === 'source' && (
          <Section title={ti('s3.ad.step.source')}>
            <SourceChoice
              value={f.source}
              onChange={(v) => {
                setPicked(true);
                edit(
                  v === 'ldap_profile' && f.ldapProfileId === null
                    ? { source: v, ldapProfileId: firstProfile }
                    : { source: v },
                );
              }}
              sources={sources.data}
              loading={sources.isLoading}
            />
            {f.source === 'login_settings' && sources.data && (
              <LoginSettingsInfo ls={sources.data.login_settings} />
            )}
            {f.source === 'ldap_profile' && sources.data?.ldap_profiles && (
              <LdapProfilePick
                profiles={sources.data.ldap_profiles}
                value={f.ldapProfileId}
                onChange={(id) => edit({ ldapProfileId: id })}
              />
            )}
            {f.source === 'winrm_credential' && (
              <>
                <p className="m-0 text-xs text-ink-muted">{ti('s3.ad.sourceHint')}</p>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <Field label={ti('s3.ad.dcHost')} hint={ti('s3.ad.dcHostHint')} required>
                    <Input
                      value={f.dcHost}
                      onChange={(e) => edit({ dcHost: e.target.value })}
                      dir="ltr"
                      maxLength={255}
                      placeholder="dc01.example.test"
                      className="font-mono"
                      aria-invalid={f.dcHost !== '' && srcErrs.includes('dcHost')}
                      data-testid="ad-dc-host"
                    />
                  </Field>
                  <Field
                    label={ti('s3.ad.port')}
                    hint={
                      srcErrs.includes('port') ? (
                        <span className="text-status-down">{ti('s3.cred.err.port')}</span>
                      ) : (
                        ti('s3.ad.portHint', { port: AD_PORT[f.tls] })
                      )
                    }
                  >
                    <Input
                      value={f.port}
                      onChange={(e) => edit({ port: e.target.value })}
                      inputMode="numeric"
                      dir="ltr"
                      maxLength={5}
                      className="max-w-[10rem]"
                      aria-invalid={srcErrs.includes('port')}
                      data-testid="ad-port"
                    />
                  </Field>
                  <div className="grid gap-1 sm:col-span-2">
                    <ModeRadios
                      label={ti('s3.ad.tls')}
                      value={f.tls}
                      onChange={(v) => edit({ tls: v as AdTls })}
                      options={[
                        { value: 'ldaps', label: ti('s3.ad.ldaps', { port: AD_PORT.ldaps }) },
                        {
                          value: 'starttls',
                          label: ti('s3.ad.starttls', { port: AD_PORT.starttls }),
                        },
                      ]}
                      testId="ad-tls"
                    />
                    <span className="text-xs text-ink-subtle">{ti('s3.ad.noPlain')}</span>
                  </div>
                  <div className="grid gap-2 sm:col-span-2">
                    <ModeRadios
                      label={ti('s3.ad.credential')}
                      value={f.credKind}
                      onChange={(v) => edit({ credKind: v as AdForm['credKind'] })}
                      options={[
                        { value: 'profile', label: ti('s3.ad.credProfile') },
                        { value: 'device', label: ti('s3.ad.credDevice') },
                      ]}
                      testId="ad-cred-kind"
                    />
                    {f.credKind === 'profile' ? (
                      <Field label={ti('s3.ad.profile')} hint={ti('s3.ad.credHint')}>
                        <Select
                          value={f.profileId ?? ''}
                          onChange={(e) =>
                            edit({ profileId: e.target.value ? Number(e.target.value) : null })
                          }
                          className="sm:max-w-sm"
                          data-testid="ad-profile"
                        >
                          <option value="">{ti('s3.ad.chooseProfile')}</option>
                          {usable.map((p) => (
                            <option key={p.id} value={p.id}>
                              {p.name}
                            </option>
                          ))}
                        </Select>
                      </Field>
                    ) : (
                      <Field label={ti('s3.ad.device')} hint={ti('s3.ad.credDeviceHint')}>
                        <DevicePicker
                          value={f.deviceId}
                          onChange={(d) => edit({ deviceId: d })}
                          label={ti('s3.ad.device')}
                        />
                      </Field>
                    )}
                    {f.credKind === 'profile' && profiles.isSuccess && usable.length === 0 && (
                      <span className="text-xs text-status-warning" data-testid="ad-no-profile">
                        {ti('s3.ad.noProfile')}
                      </span>
                    )}
                  </div>
                  <div className="grid gap-2 sm:col-span-2">
                    <Checkbox
                      label={ti('s3.ad.verifyTls')}
                      checked={f.verifyTls}
                      onChange={(v) => edit({ verifyTls: v })}
                    />
                    {(!f.verifyTls || f.pin) && (
                      <Field
                        label={ti('s3.ad.pin')}
                        hint={
                          srcErrs.includes('pinRequired') ? (
                            <span className="text-status-down">
                              {ti('s3.cred.err.pinRequired')}
                            </span>
                          ) : srcErrs.includes('pinFormat') ? (
                            <span className="text-status-down">{ti('s3.cred.err.pinFormat')}</span>
                          ) : (
                            ti('s3.ad.pinHint')
                          )
                        }
                      >
                        <Input
                          value={f.pin}
                          onChange={(e) => edit({ pin: e.target.value })}
                          dir="ltr"
                          maxLength={100}
                          className="font-mono text-[12px]"
                          data-testid="ad-pin"
                        />
                      </Field>
                    )}
                    <Field
                      label={ti('s3.ad.caPem')}
                      hint={
                        srcErrs.includes('caFormat') ? (
                          <span className="text-status-down">{ti('s3.cred.err.caFormat')}</span>
                        ) : (
                          <>
                            {ti('s3.ad.caHint')}
                            {chosenHasCa && (
                              <span className="block" data-testid="ad-ca-inherited">
                                {ti('s3.ad.caInherited')}
                              </span>
                            )}
                          </>
                        )
                      }
                    >
                      <Textarea
                        rows={3}
                        value={f.caPem}
                        onChange={(e) => edit({ caPem: e.target.value })}
                        dir="ltr"
                        spellCheck={false}
                        maxLength={65536}
                        placeholder="-----BEGIN CERTIFICATE-----"
                        className="font-mono text-[12px]"
                        aria-invalid={srcErrs.includes('caFormat')}
                        data-testid="ad-ca"
                      />
                    </Field>
                  </div>
                </div>
                {passwordBlock}
              </>
            )}
          </Section>
        )}

        {step === 'scope' && (
          <Section title={ti('s3.ad.step.scope')}>
            {passwordBlock}
            <Field
              label={ti('s3.ad.baseDn')}
              hint={
                <>
                  {ti('s3.ad.baseDnHint')}
                  {rootDn && (
                    <span className="block" data-testid="ad-root-dn">
                      {ti('s3.ad.rootDn')} <bdi dir="ltr">{rootDn}</bdi>
                    </span>
                  )}
                </>
              }
            >
              <Input
                value={f.baseDn}
                onChange={(e) => edit({ baseDn: e.target.value })}
                dir="ltr"
                maxLength={1024}
                placeholder={rootDn ?? 'OU=Servers,DC=example,DC=test'}
                className="font-mono text-[12.5px]"
                data-testid="ad-base-dn"
              />
            </Field>
            <div className="grid gap-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[13.5px] text-ink-muted">{ti('s3.ad.ouTree')}</span>
                <Button
                  size="sm"
                  variant="ghost"
                  busy={ouLoading === ''}
                  disabled={passwordMissing}
                  onClick={() => void loadOu()}
                  data-testid="ad-ou-reload"
                >
                  {ti('s3.ad.ouRead')}
                </Button>
              </div>
              <LdapError error={ouError} pinned={pinNow} onPin={pinIt} />
              {tree[''] && (
                <ul
                  className="m-0 max-h-56 list-none overflow-auto rounded-lg border border-line p-1.5 text-[13px]"
                  data-testid="ad-ou-tree"
                >
                  {tree[''].length === 0 && (
                    <li className="text-ink-muted">{ti('s3.ad.ouEmpty')}</li>
                  )}
                  {tree[''].map((ou) => (
                    <OuNode
                      key={ou.dn}
                      ou={ou}
                      tree={tree}
                      open={openOus}
                      loading={ouLoading}
                      selected={f.baseDn.trim()}
                      onToggle={toggleOu}
                      onPick={(dn) => edit({ baseDn: dn })}
                    />
                  ))}
                </ul>
              )}
            </div>
            <div className="grid gap-2" data-testid="ad-filter">
              <span className="text-[13.5px] text-ink-muted">{ti('s3.ad.filter')}</span>
              <Checkbox
                label={ti('s3.ad.serverOsOnly')}
                checked={f.serverOsOnly}
                onChange={(v) => edit({ serverOsOnly: v })}
              />
              <Checkbox
                label={ti('s3.ad.skipDisabled')}
                checked={f.skipDisabled}
                onChange={(v) => edit({ skipDisabled: v })}
              />
              <div className="flex flex-wrap items-center gap-2">
                <Checkbox
                  label={ti('s3.ad.skipStale')}
                  checked={f.staleOn}
                  onChange={(v) => edit({ staleOn: v })}
                />
                {f.staleOn && (
                  <span className="inline-flex items-center gap-1.5">
                    <Input
                      type="number"
                      dir="ltr"
                      inputMode="numeric"
                      min={1}
                      step={1}
                      value={f.staleDays}
                      onChange={(e) => edit({ staleDays: e.target.value })}
                      className="w-24"
                      aria-label={ti('s3.ad.staleDays')}
                      aria-invalid={scopeErrs.includes('staleDays')}
                      data-testid="ad-stale-days"
                    />
                    <span className="text-sm text-ink-muted">{ti('s3.ad.days')}</span>
                  </span>
                )}
              </div>
              {scopeErrs.includes('staleDays') && (
                <span className="text-xs text-status-down">{ti('s3.ad.err.staleDays')}</span>
              )}
              <Field label={ti('s3.ad.nameRegex')} hint={ti('s3.ad.nameRegexHint')}>
                <Input
                  value={f.nameRegex}
                  onChange={(e) => edit({ nameRegex: e.target.value })}
                  dir="ltr"
                  maxLength={256}
                  placeholder="^SRV-"
                  className="font-mono sm:max-w-sm"
                  data-testid="ad-name-regex"
                />
              </Field>
            </div>
            <LdapError error={runPreview.error} pinned={pinNow} onPin={pinIt} />
          </Section>
        )}

        {step === 'preview' && preview && (
          <Section title={ti('s3.ad.step.preview')}>
            <p className="m-0 text-xs text-ink-muted">{ti('s3.ad.previewHint')}</p>
            {preview.root_dn && (
              <p className="m-0 text-[13px]" data-testid="ad-preview-base">
                {ti('s3.ad.searchedUnder')}{' '}
                <bdi dir="ltr" className="font-mono text-[12.5px]">
                  {f.baseDn.trim() || preview.root_dn}
                </bdi>
              </p>
            )}
            <PreviewTable
              p={preview}
              choices={choices}
              setChoice={(g, a) => setChoices((c) => ({ ...c, [g]: a }))}
            />
          </Section>
        )}

        {step === 'import' && (
          <Section title={ti('s3.ad.step.import')}>
            {passwordBlock}
            <label className="block min-w-0 sm:max-w-sm">
              <span className="mb-1.5 block text-[13.5px] text-ink-muted">
                {ti('s3.ad.group')}
                <span className="ms-0.5 text-status-down">*</span>
              </span>
              <span data-testid="ad-group">
                <GroupSelect
                  value={groupId}
                  onChange={setGroupId}
                  allowRoot
                  rootLabel={ti('s1.promoteDlg.chooseGroup')}
                />
              </span>
            </label>
            <div className="grid gap-1.5">
              <span className="text-[13.5px] text-ink-muted">{ti('s3.ad.templates')}</span>
              <div className="flex flex-wrap gap-2" data-testid="ad-templates">
                {(tpl.data?.items ?? []).map((x) => (
                  <ToggleChip
                    key={x.id}
                    label={typeof x.name === 'string' ? x.name : l10n(x.name, i18n.language)}
                    checked={templates.includes(x.id)}
                    disabled={
                      !templates.includes(x.id) && templates.length >= AD_IMPORT_TEMPLATES_MAX
                    }
                    onChange={(on) =>
                      setTemplates((v) => (on ? [...v, x.id] : v.filter((y) => y !== x.id)))
                    }
                  />
                ))}
              </div>
              <span className="text-xs text-ink-subtle">
                {ti('s3.ad.templatesHint', { max: AD_IMPORT_TEMPLATES_MAX })}
              </span>
            </div>
            <p className="m-0 text-[13px]" data-testid="ad-import-summary">
              {ti('s3.ad.importSummary', { n: formatNumber(importable, 0) })}
            </p>
            <LdapError error={runImport.error} pinned={pinNow} onPin={pinIt} />
          </Section>
        )}

        {step === 'done' && result && (
          <Section title={ti('s3.ad.doneTitle')}>
            <ul className="m-0 grid list-none gap-1 p-0 text-[13.5px]" data-testid="ad-result">
              <li data-testid="ad-result-created">
                {ti('s3.ad.result.created', { n: formatNumber(result.created, 0) })}
              </li>
              <li data-testid="ad-result-linked">
                {ti('s3.ad.result.linked', { n: formatNumber(result.linked, 0) })}
              </li>
              <li data-testid="ad-result-skipped">
                {ti('s3.ad.result.skipped', { n: formatNumber(result.skipped, 0) })}
              </li>
              <li
                data-testid="ad-result-bindings"
                className={cx(result.bindings.failed > 0 && 'text-status-warning')}
              >
                {ti('s3.ad.result.bindings', {
                  ok: formatNumber(result.bindings.ok, 0),
                  failed: formatNumber(result.bindings.failed, 0),
                })}
              </li>
            </ul>
          </Section>
        )}
      </div>
    </Modal>
  );
}
