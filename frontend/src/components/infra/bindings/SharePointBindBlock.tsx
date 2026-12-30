// [infra-S7] S7-F1: the `sharepoint` part of the bind dialog for `sharepoint_farm` (api.md
// § [infra-S7] bind body `sharepoint: {seed_device_id, add_by_name?}`, `BindingPreview.sharepoint`,
// `POST /api/infra/sharepoint/{binding_id}/members`; architecture § IT.12.3, § IT.12.7).
// Before the dry run: the **seed server** (a device with a `sharepoint_server` binding — its stored
// farm identity is used — or a Windows server read once through its own stored WinRM credential;
// NL-1: nothing is typed) and servers to **add by name** (DNS names, ≤ 50). After it: the farm
// identity (or why not: membership by hand), the version with its support, the servers with link /
// create / skip (the shared MembersEditor; per server `windows_server` / `sharepoint_server`), the
// web applications with their requests per pass against `infra_each_member_requests_max`, the SQL
// instances with their content databases, and the sets. The member confirm is sent right after the
// binding is created (new devices go to the farm device's group). Also here: the farm's param extras
// — the `web_apps` editor (paste a URL; the vhost explained and checked as a DNS host name, plan row
// NL-V; "0 = the setting" for the per-URL bounds; no credential field: S7 sends none) and the
// content-database pattern's live count over the picked SQL instances' stored database rows.
import { useState } from 'react';
import { Link } from 'react-router';
import { useQueries, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { endpoints, qk } from '../../../api/endpoints';
import { infraApi } from '../../../api/infra';
import { qkServers, serversApi } from '../../../api/infraServers';
import {
  ADD_BY_NAME_MAX,
  CONTENT_DB_PATTERN_PARAM,
  SHAREPOINT_FEATURE,
  SHAREPOINT_SERVER_TEMPLATE,
  SP_SETTING,
  SP_SETTING_DEFAULT,
  SQL_INSTANCES_PARAM,
  WEB_APPS_PARAM,
  WINDOWS_SERVER_TEMPLATE,
  type SharePointBindBody,
  type SharePointMemberItem,
  type SharePointPreview,
  type SharePointServerRow,
} from '../../../api/infraSharePoint';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { StatusGlyph } from '../../Status';
import { Button, Checkbox, cx, Field, Input, Notice, Select } from '../../ui';
import { bindingIdsOf } from '../params/BindingListField';
import { limitAnchor } from '../settings/InfraLimits';
import { SetCapLine } from '../storage/SetCapLine';
import { MembersEditor, membersInvalid, type MemberAction } from './MembersEditor';
import { editRow, type ObjectRow } from './objectList';
import type { ListExtras } from './ObjectListParam';
import type { ParamExtras, ParamValues } from './ParamsForm';
import {
  effectiveBound,
  followsSetting,
  parseWebAppUrl,
  vhostError,
  webAppRowErrors,
} from './sharepointWebApps';
import { SupportText } from './SupportText';
import { VersionBadge } from './VersionBadge';

// ---------------------------------------------------------------------------------------------
// Choices and bodies (pure)
// ---------------------------------------------------------------------------------------------

/** Before the dry run: the seed and the servers to add by name. */
export type SharePointSeedChoice = {
  seedDeviceId: number | null;
  addByName: string[];
  /** the dry run also sends one request to each web application (no credential) */
  probe?: boolean;
};
export function initialSharePointSeed(seed: number | null = null): SharePointSeedChoice {
  return { seedDeviceId: seed, addByName: [], probe: false };
}
export function sharePointBindBody(c: SharePointSeedChoice): SharePointBindBody {
  return {
    seed_device_id: c.seedDeviceId!,
    ...(c.addByName.length ? { add_by_name: c.addByName } : {}),
    ...(c.probe ? { probe: true } : {}),
  };
}

/** The member requests of one pass (what the setting limits); the total for an older answer. */
export function memberRequestsOf(p: SharePointPreview): number {
  return p.web_apps.reduce(
    (a, w) => a + (typeof w.member_checks === 'number' ? w.member_checks : w.checks),
    0,
  );
}

/** A 422 at `["body","sharepoint","seed_device_id"]` (no seed, the farm device itself, …): its text. */
export function seedFieldError(e: unknown): string | null {
  if (!isApiError(e) || !e.details) return null;
  const d = (e.details as { loc?: unknown[]; msg?: string }[]).find(
    (x) =>
      Array.isArray(x.loc) &&
      x.loc[0] === 'body' &&
      x.loc[1] === 'sharepoint' &&
      x.loc[2] === 'seed_device_id',
  );
  return d ? (d.msg ?? e.message) : null;
}

export type SpMember = {
  action: MemberAction;
  device_id: number | null;
  bindWindows: boolean;
  bindSharePoint: boolean;
};
/** The servers' choices, by server name (reset with every preview). */
export type SharePointMembersChoice = Record<string, SpMember>;

export function initialSharePointMembers(
  rows: SharePointServerRow[] | null | undefined,
): SharePointMembersChoice {
  return Object.fromEntries(
    (rows ?? []).map((s) => [
      s.name,
      {
        action: s.action,
        device_id: s.device_id,
        bindWindows: s.action !== 'skip',
        bindSharePoint: s.action !== 'skip',
      },
    ]),
  );
}

/** The member-confirm items: every server, skipped ones included (the server counts them). */
export function sharePointMembersBody(
  rows: SharePointServerRow[],
  c: SharePointMembersChoice,
  groupId: number | null,
): SharePointMemberItem[] {
  const init = initialSharePointMembers(rows);
  return rows.map((s) => {
    const m = c[s.name] ?? init[s.name];
    const bind: SharePointMemberItem['bind'] = [];
    if (m.action !== 'skip' && m.bindWindows) bind.push(WINDOWS_SERVER_TEMPLATE);
    if (m.action !== 'skip' && m.bindSharePoint) bind.push(SHAREPOINT_SERVER_TEMPLATE);
    return {
      server: s.name,
      action: m.action,
      ...(m.action === 'link' && m.device_id !== null ? { device_id: m.device_id } : {}),
      ...(m.action === 'create' && groupId !== null ? { group_id: groupId } : {}),
      bind,
    };
  });
}

export function sharePointMembersInvalid(
  p: SharePointPreview | null | undefined,
  c: SharePointMembersChoice,
): boolean {
  return membersInvalid(p?.servers, c);
}

/** `422 seed_not_sharepoint_server`. */
export function isSeedNotSharePoint(e: unknown): boolean {
  return isApiError(e) && e.code === 'seed_not_sharepoint_server';
}
/** `409 sharepoint_farm_bound`: the device that already monitors this farm. */
export function farmBoundDevice(e: unknown): number | null {
  if (!isApiError(e) || e.code !== 'sharepoint_farm_bound') return null;
  const d = (e.details?.[0] ?? {}) as { device_id?: number };
  return typeof d.device_id === 'number' ? d.device_id : null;
}
/** Errors the block says itself (the dialog shows no generic box for them). */
export function sharePointOwnError(e: unknown): boolean {
  return (
    isSeedNotSharePoint(e) ||
    seedFieldError(e) !== null ||
    farmBoundDevice(e) !== null ||
    (isApiError(e) && e.code === 'secret_required')
  );
}

/** Names to add: unique DNS host names, at most ADD_BY_NAME_MAX. */
export function addNames(current: string[], typed: string): { names: string[]; bad: string[] } {
  const bad: string[] = [];
  const names = [...current];
  for (const raw of typed.split(/[\s,;]+/)) {
    const n = raw.trim().toLowerCase();
    if (!n) continue;
    if (vhostError(n)) bad.push(raw.trim());
    else if (!names.includes(n) && names.length < ADD_BY_NAME_MAX) names.push(n);
  }
  return { names, bad };
}

// ---------------------------------------------------------------------------------------------
// Settings shown beside the limits
// ---------------------------------------------------------------------------------------------

/** The S7 settings' current values (admins read the settings; otherwise the defaults). */
export function useSharePointSettings(enabled = true): Record<string, number> {
  const { isAdmin } = useAuth();
  const on = useInfraFeature(SHAREPOINT_FEATURE).on;
  const q = useQuery({
    queryKey: qk.settings,
    queryFn: endpoints.settings,
    enabled: enabled && on && isAdmin,
    staleTime: 30_000,
  });
  const s = (q.data ?? {}) as Record<string, unknown>;
  return Object.fromEntries(
    Object.entries(SP_SETTING_DEFAULT).map(([k, d]) => [
      k,
      typeof s[k] === 'number' ? (s[k] as number) : d,
    ]),
  );
}

export function SettingName({ setting, testId }: { setting: string; testId?: string }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const name = ti(`limits.name.${setting}`, { defaultValue: setting });
  return isAdmin ? (
    <Link
      to={`/settings?tab=features#${limitAnchor(setting)}`}
      className="text-accent-ink underline underline-offset-2"
      data-testid={testId}
      data-setting={setting}
    >
      {name}
    </Link>
  ) : (
    <span className="font-medium" data-testid={testId} data-setting={setting}>
      {name}
    </span>
  );
}

/**
 * Servers to add by name (the bind dialog's seed step and the farm card's member confirm): DNS host
 * names only, unique, at most ADD_BY_NAME_MAX (the API's limit, said); the rest are listed as refused.
 */
export function AddByNameField({
  names,
  onChange,
}: {
  names: string[];
  onChange: (names: string[]) => void;
}) {
  const ti = useInfraT();
  const [typed, setTyped] = useState('');
  const [bad, setBad] = useState<string[]>([]);
  const add = () => {
    const r = addNames(names, typed);
    setBad(r.bad);
    if (r.names.length !== names.length) onChange(r.names);
    setTyped(r.bad.join(' '));
  };
  return (
    <div className="grid gap-1.5" data-testid="sp-add-by-name">
      <span className="text-[13.5px] text-ink-muted">{ti('s7.byName.label')}</span>
      {names.length > 0 && (
        <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0">
          {names.map((n) => (
            <li
              key={n}
              className="inline-flex items-center gap-1 rounded-full bg-chip py-0.5 pe-1 ps-2.5 text-[13px]"
              data-testid="sp-name"
            >
              <bdi dir="ltr">{n}</bdi>
              <button
                type="button"
                aria-label={ti('f0.bind.tagRemove', { value: n })}
                onClick={() => onChange(names.filter((x) => x !== n))}
                className="inline-flex h-6 w-6 items-center justify-center rounded-full text-ink-muted hover:bg-surface hover:text-ink"
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      )}
      <span className="flex flex-wrap items-center gap-2">
        <Input
          dir="ltr"
          aria-label={ti('s7.byName.label')}
          value={typed}
          placeholder="sp-app2.example.test"
          disabled={names.length >= ADD_BY_NAME_MAX}
          onChange={(e) => setTyped(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              add();
            }
          }}
          className="min-w-0 max-w-xs flex-1"
          data-testid="sp-name-input"
        />
        <Button
          size="sm"
          onClick={add}
          disabled={!typed.trim() || names.length >= ADD_BY_NAME_MAX}
          data-testid="sp-name-add"
        >
          {ti('s7.byName.add')}
        </Button>
      </span>
      <span className="text-xs text-ink-subtle" data-testid="sp-name-limit">
        {ti('s7.byName.hint', {
          n: formatNumber(names.length, 0),
          max: formatNumber(ADD_BY_NAME_MAX, 0),
        })}
      </span>
      {bad.length > 0 && (
        <span role="alert" className="text-xs text-status-down" data-testid="sp-name-bad">
          {ti('s7.byName.bad')}{' '}
          {bad.map((b, i) => (
            <span key={b}>
              {i > 0 && ', '}
              <bdi dir="ltr">{b}</bdi>
            </span>
          ))}
        </span>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------
// Seed picker (before the dry run)
// ---------------------------------------------------------------------------------------------

export function SharePointSeedPicker({
  value,
  onChange,
  error,
}: {
  value: SharePointSeedChoice;
  onChange: (c: SharePointSeedChoice) => void;
  /** the dry run's error (seed_not_sharepoint_server / secret_required are said here) */
  error?: unknown;
}) {
  const ti = useInfraT();
  const on = useInfraFeature(SHAREPOINT_FEATURE).on;
  const serversOn = useInfraFeature('infra_servers').on;
  // devices whose `sharepoint_server` binding already stores the farm identity
  const spBindings = useQuery({
    queryKey: ['infra', 'bindingList', { template: SHAREPOINT_SERVER_TEMPLATE, limit: 100 }],
    queryFn: () => infraApi.bindingList({ template: SHAREPOINT_SERVER_TEMPLATE, limit: 100 }),
    enabled: on,
    staleTime: 30_000,
    retry: false,
  });
  // other Windows servers: read once through their own stored WinRM credential (NL-1)
  const winrm = useQuery({
    queryKey: qkServers.list({ limit: 200 }),
    queryFn: () => serversApi.list({ limit: 200 }),
    enabled: on && serversOn,
    staleTime: 30_000,
  });
  const sp = new Map<number, string>();
  for (const b of spBindings.data?.items ?? [])
    if (!sp.has(b.device.id)) sp.set(b.device.id, b.device.name);
  const others = (winrm.data?.items ?? []).filter((h) => !sp.has(h.device_id));
  const loaded = spBindings.isSuccess && (!serversOn || winrm.isSuccess);
  if (!on) return null;
  return (
    <section className="grid gap-3 rounded-xl border border-line p-4" data-testid="sp-seed">
      <h3 className="m-0 text-[15px] font-semibold">{ti('s7.seed.title')}</h3>
      <Field label={ti('s7.seed.label')} hint={ti('s7.seed.hint')} required>
        <Select
          value={value.seedDeviceId ?? ''}
          onChange={(e) =>
            onChange({ ...value, seedDeviceId: e.target.value ? Number(e.target.value) : null })
          }
          className="sm:max-w-sm"
          data-testid="sp-seed-select"
        >
          <option value="">{ti('s7.seed.choose')}</option>
          {sp.size > 0 && (
            <optgroup label={ti('s7.seed.groupBound')}>
              {[...sp].map(([id, name]) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </optgroup>
          )}
          {others.length > 0 && (
            <optgroup label={ti('s7.seed.groupOther')}>
              {others.map((h) => (
                <option key={h.device_id} value={h.device_id}>
                  {h.device_name}
                </option>
              ))}
            </optgroup>
          )}
        </Select>
      </Field>
      {loaded && sp.size === 0 && others.length === 0 && (
        <span className="text-xs text-status-warning" data-testid="sp-seed-none">
          {ti('s7.seed.none')}
        </span>
      )}
      <p className="m-0 text-xs text-ink-subtle" data-testid="sp-seed-nocred">
        {ti('s7.seed.noCredential')}
      </p>
      {isSeedNotSharePoint(error) && (
        <Notice tone="warning" className="text-[13px]">
          <span data-testid="sp-seed-error">{ti('s7.seed.notSharePoint')}</span>
        </Notice>
      )}
      {!isSeedNotSharePoint(error) && seedFieldError(error) && (
        <p role="alert" className="m-0 text-xs text-status-down" data-testid="sp-seed-field-error">
          <bdi dir="auto">{seedFieldError(error)}</bdi>
        </p>
      )}
      <Checkbox
        label={ti('s7.seed.probe')}
        checked={!!value.probe}
        onChange={(v) => onChange({ ...value, probe: v })}
      />
      <p className="m-0 -mt-2 ms-7 text-xs text-ink-subtle" data-testid="sp-probe-hint">
        {ti('s7.seed.probeHint')}
      </p>
      {isApiError(error) && error.code === 'secret_required' && (
        <Notice tone="warning" className="text-[13px]">
          <span data-testid="sp-seed-secret">{ti('s7.seed.secretRequired')}</span>
        </Notice>
      )}

      <AddByNameField
        names={value.addByName}
        onChange={(addByName) => onChange({ ...value, addByName })}
      />
    </section>
  );
}

// ---------------------------------------------------------------------------------------------
// The block (after the dry run)
// ---------------------------------------------------------------------------------------------

export function FarmBoundNotice({ deviceId }: { deviceId: number }) {
  const ti = useInfraT();
  return (
    <Notice tone="warning" className="text-[13px]">
      <span data-testid="sp-farm-bound">
        {ti('s7.bind.farmBound')}{' '}
        <Link to={`/devices/${deviceId}`} className="text-accent-ink underline underline-offset-2">
          {ti('s6.bind.orgBoundLink')}
        </Link>
      </span>
    </Notice>
  );
}

/** The products' names (architecture § IT.12.5). */
export function productName(ti: (k: string) => string, p: SharePointPreview['version']['product']) {
  return p ? ti(`s7.product.${p}`) : ti('s7.product.unknown');
}

export function SharePointMembersEditor({
  servers,
  value,
  onChange,
}: {
  servers: SharePointServerRow[];
  value: SharePointMembersChoice;
  onChange: (c: SharePointMembersChoice) => void;
}) {
  const ti = useInfraT();
  return (
    <MembersEditor<SharePointServerRow, SpMember>
      rows={servers}
      value={value}
      initial={initialSharePointMembers(servers)}
      onChange={onChange}
      testPrefix="sp"
      title={ti('s7.bind.serversTitle')}
      hint={ti('s7.bind.serversHint')}
      onAction={(_s, m, action, device_id) => ({
        ...m,
        action,
        device_id,
        bindWindows: action !== 'skip',
        bindSharePoint: action !== 'skip',
      })}
      details={(s) => (
        <>
          <bdi dir="ltr" className="font-medium">
            {s.name}
          </bdi>
          {s.version && (
            <bdi dir="ltr" className="text-ink-muted">
              {s.version}
            </bdi>
          )}
          {s.server_role && (
            <span className="text-ink-muted">
              · <bdi dir="ltr">{s.server_role}</bdi>
            </span>
          )}
          <span className="text-xs text-ink-muted" data-testid="sp-source" data-source={s.source}>
            · {ti(`s7.bind.source.${s.source}`)}
          </span>
        </>
      )}
      binds={(_s, m, set) => (
        <>
          <Checkbox
            label={ti('s7.bind.bindWindows')}
            checked={m.bindWindows}
            onChange={(v) => set({ ...m, bindWindows: v })}
          />
          <Checkbox
            label={ti('s7.bind.bindSharePoint')}
            checked={m.bindSharePoint}
            onChange={(v) => set({ ...m, bindSharePoint: v })}
          />
        </>
      )}
    />
  );
}

export function SharePointBindBlock({
  preview: p,
  value,
  onChange,
}: {
  preview: SharePointPreview;
  value: SharePointMembersChoice;
  onChange: (c: SharePointMembersChoice) => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const settings = useSharePointSettings();
  const cap = settings[SP_SETTING.memberRequestsMax];
  const err = p.seed_error;
  const errText = err ? serverText(err.reason, err.message_l10n, i18n.language) : '';
  const checks = p.web_apps.reduce((a, w) => a + w.checks, 0);
  // the setting limits the member part only (api.md decision 1, bfdf4d4)
  const member = memberRequestsOf(p);
  const over = member > cap;
  const sets = Object.keys(p.counts).sort();
  return (
    <div className="grid gap-5 rounded-xl border border-line p-4" data-testid="sp-bind">
      <div className="grid gap-1.5">
        <h3 className="m-0 text-[15px] font-semibold">{ti('s7.bind.title')}</h3>
        {p.seed && (
          <p className="m-0 text-[13.5px]" data-testid="sp-bind-seed">
            {ti('s7.bind.readVia')}{' '}
            <bdi dir="ltr" className="font-medium">
              {p.seed.name}
            </bdi>
          </p>
        )}
        {p.farm_id ? (
          <p className="m-0 text-[13.5px]" data-testid="sp-bind-farm-id">
            {ti('s7.bind.farmId')}{' '}
            <bdi dir="ltr" className="break-all font-mono text-[12.5px]">
              {p.farm_id}
            </bdi>
          </p>
        ) : (
          <Notice tone="warning" className="text-[13px]">
            <span
              data-testid="sp-bind-nofarm"
              data-note={p.farm_id_note ?? ''}
              className="grid gap-1"
            >
              <span>{ti(`s7.bind.farmIdNote.${p.farm_id_note ?? 'unreadable'}`)}</span>
              {err && (
                <span
                  data-testid="sp-bind-seed-error"
                  data-step={err.step}
                  data-reason={err.reason ?? ''}
                >
                  {ti(`s7.bind.step.${err.step}`)}
                  {errText && (
                    <>
                      {': '}
                      <bdi dir="auto">{errText}</bdi>
                    </>
                  )}
                </span>
              )}
            </span>
          </Notice>
        )}
        <p
          className="m-0 flex flex-wrap items-center gap-2 text-[13.5px]"
          data-testid="sp-bind-version"
        >
          <span>{productName(ti, p.version.product)}</span>
          {p.version.build && (
            <bdi dir="ltr" className="text-ink-muted">
              {p.version.build}
            </bdi>
          )}
          <VersionBadge status={p.version.version_status} phase={p.version.support?.phase} />
          <SupportText support={p.version.support} />
        </p>
      </div>

      {p.servers.length > 0 ? (
        <SharePointMembersEditor servers={p.servers} value={value} onChange={onChange} />
      ) : (
        <p className="m-0 text-[13px] text-ink-muted" data-testid="sp-bind-noservers">
          {ti('s7.bind.noServers')}
        </p>
      )}

      <section className="grid gap-2" data-testid="sp-bind-webapps">
        <h3 className="m-0 text-[15px] font-semibold">{ti('s7.bind.webAppsTitle')}</h3>
        {p.web_apps.length === 0 ? (
          <p className="m-0 text-[13px] text-ink-muted">{ti('s7.bind.webAppsNone')}</p>
        ) : (
          <ul className="m-0 grid list-none gap-1 p-0 text-[13.5px]">
            {p.web_apps.map((w) => (
              <li
                key={w.id}
                className="flex min-w-0 flex-wrap items-center gap-x-2"
                data-testid="sp-bind-webapp"
              >
                <bdi dir="ltr" className="min-w-0 break-all font-medium">
                  {w.host}
                </bdi>
                <span className="text-ink-muted">
                  {ti('s7.bind.checks', { count: w.checks, n: formatNumber(w.checks, 0) })}
                  {typeof w.member_checks === 'number' && (
                    <> · {ti('s7.bind.memberChecks', { n: formatNumber(w.member_checks, 0) })}</>
                  )}
                </span>
              </li>
            ))}
          </ul>
        )}
        <p
          className={cx(
            'm-0 flex items-start gap-1.5 text-[13px]',
            over ? 'text-status-warning' : 'text-ink-muted',
          )}
          data-testid="sp-bind-member-cap"
          data-over={over}
          data-member={member}
        >
          {over && (
            <span className="mt-0.5 shrink-0">
              <StatusGlyph status="warning" size={14} />
            </span>
          )}
          <span>
            {ti(over ? 's7.bind.memberCapOver' : 's7.bind.memberCap', {
              n: formatNumber(checks, 0),
              m: formatNumber(member, 0),
              cap: formatNumber(cap, 0),
            })}{' '}
            <SettingName
              setting={SP_SETTING.memberRequestsMax}
              testId="sp-bind-member-cap-setting"
            />
          </span>
        </p>
      </section>

      <section className="grid gap-2" data-testid="sp-bind-sql">
        <h3 className="m-0 text-[15px] font-semibold">{ti('s7.bind.sqlTitle')}</h3>
        <p className="m-0 text-[13px] text-ink-muted">{ti('s7.bind.sqlHint')}</p>
        {p.sql_instances.length === 0 ? (
          <p className="m-0 text-[13px] text-ink-muted" data-testid="sp-bind-sql-none">
            {ti('s7.bind.sqlNone')}
          </p>
        ) : (
          <ul className="m-0 grid list-none gap-1 p-0 text-[13.5px]">
            {p.sql_instances.map((s) => (
              <li
                key={s.binding_id}
                className="flex min-w-0 flex-wrap gap-x-2"
                data-testid="sp-bind-sql-row"
              >
                <bdi dir="auto" className="min-w-0 break-words font-medium">
                  {s.label}
                </bdi>
                <span className="text-ink-muted">
                  {ti('s7.bind.contentDbs', {
                    count: s.content_dbs,
                    n: formatNumber(s.content_dbs, 0),
                  })}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {sets.length > 0 && (
        <section className="grid gap-2" data-testid="sp-bind-sets">
          <h3 className="m-0 text-[15px] font-semibold">{ti('s2.bind.setsTitle')}</h3>
          <ul className="m-0 grid list-none gap-1.5 p-0 text-[14px]">
            {sets.map((k) => {
              const c = p.counts[k];
              return (
                <li key={k} className="grid gap-0.5" data-testid="sp-bind-set" data-set={k}>
                  <span>
                    <b dir="auto">{ti(`s7.set.${k}`, { defaultValue: k })}</b>
                    {': '}
                    {c.rows === 0
                      ? ti('f0.bind.nothingFound')
                      : ti('s2.bind.found', { count: c.rows, n: formatNumber(c.rows, 0) })}
                  </span>
                  {c.capped && c.cap && (
                    <SetCapLine cap={c.cap} admin={isAdmin} testId="sp-bind-capped" />
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------
// The farm's param extras: the `web_apps` editor and the content-database pattern's live count
// ---------------------------------------------------------------------------------------------

function WebAppsHeader() {
  const ti = useInfraT();
  return (
    <Notice tone="info" className="text-[13px]">
      <span className="grid gap-1" data-testid="sp-web-header">
        <span data-testid="sp-web-nocred">{ti('s7.web.noCredential')}</span>
        <span data-testid="sp-web-vhost">{ti('s7.web.vhostHint')}</span>
      </span>
    </Notice>
  );
}

type UrlError = 'userinfo' | 'scheme' | 'ip' | 'invalid';

function WebAppPaste({
  rows,
  index,
  onRows,
}: {
  rows: ObjectRow[];
  index: number;
  onRows: (r: ObjectRow[]) => void;
}) {
  const ti = useInfraT();
  const [text, setText] = useState('');
  const [error, setError] = useState<UrlError | null>(null);
  const fill = (t: string) => {
    const u = parseWebAppUrl(t);
    if (!u.ok) {
      setError(u.error);
      return;
    }
    setError(null);
    // the host through the list's own edit, so the item id follows it while untouched
    const withHost = editRow(
      {
        key: WEB_APPS_PARAM,
        type: 'object_list',
        label: '',
        item_key: 'id',
        fields: [
          { key: 'id', type: 'string', label: '' },
          { key: 'host', type: 'string', label: '' },
        ],
      },
      rows,
      index,
      'host',
      u.host,
    );
    onRows(
      withHost.map((r, i) =>
        i === index ? { ...r, scheme: u.scheme, port: u.port, path: u.path } : r,
      ),
    );
    setText('');
  };
  return (
    <div className="grid gap-1" data-testid="sp-web-paste">
      <span className="flex flex-wrap items-center gap-2">
        <Input
          dir="ltr"
          type="url"
          inputMode="url"
          aria-label={ti('s7.web.paste')}
          placeholder="https://intranet.example.test/sites/hr"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setError(null);
          }}
          onPaste={(e) => {
            const t = e.clipboardData.getData('text');
            if (t) {
              e.preventDefault();
              setText(t);
              fill(t);
            }
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              fill(text);
            }
          }}
          className="min-w-0 flex-1 sm:max-w-md"
          data-testid="sp-web-paste-input"
        />
        <Button
          size="sm"
          disabled={!text.trim()}
          onClick={() => fill(text)}
          data-testid="sp-web-paste-fill"
        >
          {ti('s7.web.pasteFill')}
        </Button>
      </span>
      {error && (
        <span
          role="alert"
          className="text-xs text-status-down"
          data-testid="sp-web-paste-error"
          data-error={error}
        >
          {ti(`s7.web.pasteErr.${error}`)}
        </span>
      )}
    </div>
  );
}

function boundHint(field: string): { setting: string; key: string } | null {
  if (field === 'warning_ms')
    return { setting: SP_SETTING.webAppWarningMs, key: 's7.web.boundWarning' };
  if (field === 'down_ms') return { setting: SP_SETTING.webAppDownMs, key: 's7.web.boundDown' };
  return null;
}

function WebAppFieldHint({ field, row }: { field: string; row: ObjectRow }) {
  const ti = useInfraT();
  const settings = useSharePointSettings();
  if (field === 'host')
    return (
      <span className="text-xs text-ink-subtle" data-testid="sp-web-host-hint">
        {ti('s7.web.vhostHint')}
      </span>
    );
  if (field === 'cert' && row.scheme === 'http')
    return (
      <span className="text-xs text-ink-subtle" data-testid="sp-web-cert-http">
        {ti('s7.web.certHttp')}
      </span>
    );
  if (field === 'via_members')
    return <span className="text-xs text-ink-subtle">{ti('s7.web.viaMembersHint')}</span>;
  if (field === 'via_farm')
    return <span className="text-xs text-ink-subtle">{ti('s7.web.viaFarmHint')}</span>;
  const b = boundHint(field);
  if (!b) return null;
  const v = settings[b.setting];
  const follows = followsSetting(row[field]);
  return (
    <span
      className="text-xs text-ink-subtle"
      data-testid="sp-web-bound"
      data-field={field}
      data-follows={follows}
    >
      {ti('s7.web.zeroIsSetting')} <SettingName setting={b.setting} testId="sp-web-bound-setting" />{' '}
      {ti(b.key, { ms: formatNumber(v, 0) })}
      {' · '}
      {follows
        ? ti('s7.web.inEffectSetting', { ms: formatNumber(effectiveBound(row[field], v), 0) })
        : ti('s7.web.inEffectOwn', { ms: formatNumber(effectiveBound(row[field], v), 0) })}
    </span>
  );
}

/** A JS RegExp for the RE2 pattern, as far as the browser can follow it (`(?i)` → flag i). */
export function patternRegExp(pattern: string): RegExp | null {
  let p = pattern;
  let flags = '';
  const m = /^\(\?([imsU]+)\)/.exec(p);
  if (m) {
    if (m[1].includes('U')) return null;
    flags = [...new Set(m[1].split(''))].join('');
    p = p.slice(m[0].length);
  }
  try {
    return new RegExp(p, flags);
  } catch {
    return null;
  }
}

const DB_PAGE = 100;

/** The live count: the picked SQL instances' stored `databases` rows matched by the pattern. */
function ContentDbCount({ values }: { values: ParamValues }) {
  const ti = useInfraT();
  const on = useInfraFeature(SHAREPOINT_FEATURE).on;
  const ids = bindingIdsOf(values[SQL_INSTANCES_PARAM]);
  const pattern = values[CONTENT_DB_PATTERN_PARAM] ?? '';
  const pages = useQueries({
    queries: ids.map((id) => ({
      queryKey: ['infra', 'view', id, 'databases', { limit: DB_PAGE }],
      queryFn: () => infraApi.view(id, 'databases', { limit: DB_PAGE }),
      enabled: on,
      staleTime: 30_000,
      retry: false,
    })),
  });
  if (!on) return null;
  if (!ids.length)
    return (
      <p
        className="m-0 mt-1 text-xs text-ink-muted"
        data-testid="sp-cdb-live"
        data-state="noinstances"
      >
        {ti('s7.cdb.pickInstances')}
      </p>
    );
  const re = patternRegExp(pattern.trim());
  const loading = pages.some((q) => q.isLoading);
  const failed = pages.filter((q) => q.isError).length;
  const rows = pages.flatMap((q) => q.data?.rows ?? []);
  const partial = pages.some((q) => !!q.data?.next_cursor);
  const matching = re ? rows.filter((r) => re.test(String(r.cells.label ?? ''))).length : 0;
  return (
    <p
      className="m-0 mt-1 text-xs text-ink-muted"
      data-testid="sp-cdb-live"
      data-state={loading ? 'loading' : re ? 'ok' : 'nopattern'}
      data-count={matching}
      aria-live="polite"
    >
      {loading
        ? ti('s7.cdb.loading')
        : !re
          ? ti('s7.cdb.cannotCheck')
          : ti(partial ? 's7.cdb.countPartial' : 's7.cdb.count', {
              n: formatNumber(matching, 0),
              of: formatNumber(rows.length, 0),
              page: formatNumber(DB_PAGE, 0),
            })}
      {failed > 0 && <> {ti('s7.cdb.failed', { n: formatNumber(failed, 0) })}</>}
      {!loading && <> {ti('s7.cdb.serverCounts')}</>}
    </p>
  );
}

/** The farm's param extras for ParamsForm (the bind dialog and the params change dialog). */
export function useSharePointParamExtras(enabled: boolean): ParamExtras | undefined {
  const settings = useSharePointSettings(enabled);
  if (!enabled) return undefined;
  const list: ListExtras = {
    Header: WebAppsHeader,
    RowTop: WebAppPaste,
    FieldHint: WebAppFieldHint,
    rowErrors: (r) =>
      webAppRowErrors(r, {
        warning: settings[SP_SETTING.webAppWarningMs],
        down: settings[SP_SETTING.webAppDownMs],
      }),
  };
  return { [WEB_APPS_PARAM]: { list }, [CONTENT_DB_PATTERN_PARAM]: { After: ContentDbCount } };
}
