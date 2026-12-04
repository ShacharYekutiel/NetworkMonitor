// [infra-S6] S6-F2: the `exchange` block of the bind dialog for `exchange_org` (api.md § [infra-S6]
// `BindingPreview.exchange`, `POST /api/infra/exchange/{binding_id}/members`; architecture § IT.11):
// the organisation read from the directory (or why not: the ldap test's reasons), each Exchange
// version with its support, the DAGs, the number of databases, and the servers with what happens to
// each — link to the device found, create a device, or skip; an ambiguous match is skipped and lists
// its candidates, one of which can be chosen to link —, and per server whether to bind
// `exchange_server` and its `exchange_endpoints` companion. The member confirm is sent right after the
// binding is created (the organisation's own device group for new devices); nothing is stored by the
// preview. A second binding of the same organisation (`409 exchange_org_bound`) names the device that
// has it. No LDAP filter or command text is ever shown.
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import type {
  ExchangeMemberItem,
  ExchangePreview,
  ExchangeServerRow,
} from '../../../api/infraExchange';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { Checkbox, Notice, Select } from '../../ui';
import { exReasonText } from '../credentials/ExchangeTestDialog';
import { SetCapLine } from '../storage/SetCapLine';
import { SupportText } from './SupportText';
import { VersionBadge } from './VersionBadge';

export type ExMember = {
  action: 'link' | 'create' | 'skip';
  device_id: number | null;
  bindServer: boolean;
  bindEndpoints: boolean;
};
/** The servers' choices, by server name (reset with every preview). */
export type ExchangeBindChoice = Record<string, ExMember>;

/** Server rows: a bind preview's, or [infra-S6] F3 the organisation's members preview. */
type Rows = { servers: ExchangeServerRow[] };

export function initialExchangeChoice(p: Rows | null | undefined): ExchangeBindChoice {
  return Object.fromEntries(
    (p?.servers ?? []).map((s) => [
      s.name,
      {
        action: s.action,
        device_id: s.device_id,
        bindServer: s.action !== 'skip',
        bindEndpoints: s.action !== 'skip',
      },
    ]),
  );
}

/** The member-confirm items: every server, skipped ones included (the server counts them). */
export function exchangeMembersBody(
  p: Rows,
  c: ExchangeBindChoice,
  groupId: number | null,
): ExchangeMemberItem[] {
  return p.servers.map((s) => {
    const m = c[s.name] ?? initialExchangeChoice(p)[s.name];
    const bind: ExchangeMemberItem['bind'] = [];
    if (m.action !== 'skip' && m.bindServer) bind.push('exchange_server');
    if (m.action !== 'skip' && m.bindServer && m.bindEndpoints) bind.push('exchange_endpoints');
    return {
      server: s.name,
      action: m.action,
      ...(m.action === 'link' && m.device_id !== null ? { device_id: m.device_id } : {}),
      ...(m.action === 'create' && groupId !== null ? { group_id: groupId } : {}),
      bind,
    };
  });
}

/** A link needs a device: an ambiguous row chosen as "link" needs a candidate picked. */
export function exchangeBindInvalid(p: Rows | null | undefined, c: ExchangeBindChoice) {
  return !!p && p.servers.some((s) => c[s.name]?.action === 'link' && c[s.name]?.device_id == null);
}

/** `409 exchange_org_bound`: the device that already monitors this organisation. */
export function orgBoundDevice(e: unknown): number | null {
  if (!isApiError(e) || e.code !== 'exchange_org_bound') return null;
  const d = (e.details?.[0] ?? {}) as { device_id?: number };
  return typeof d.device_id === 'number' ? d.device_id : null;
}

export function OrgBoundNotice({ deviceId }: { deviceId: number }) {
  const ti = useInfraT();
  return (
    <Notice tone="warning" className="text-[13px]">
      <span data-testid="exchange-org-bound">
        {ti('s6.bind.orgBound')}{' '}
        <Link to={`/devices/${deviceId}`} className="text-accent-ink underline underline-offset-2">
          {ti('s6.bind.orgBoundLink')}
        </Link>
      </span>
    </Notice>
  );
}

function ServerRow({
  s,
  m,
  onChange,
}: {
  s: ExchangeServerRow;
  m: ExMember;
  onChange: (m: ExMember) => void;
}) {
  const ti = useInfraT();
  const ambiguous = s.candidates.length > 0;
  const linkable = s.device_id !== null || ambiguous;
  return (
    <li
      className="grid gap-1.5 rounded-lg border border-line p-3 text-[13.5px]"
      data-testid="exchange-server"
      data-server={s.name}
      data-action={m.action}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <bdi dir="ltr" className="font-medium">
          {s.dns_name ?? s.name}
        </bdi>
        {s.version && (
          <bdi dir="ltr" className="text-ink-muted">
            {s.version}
          </bdi>
        )}
        {s.dag && (
          <span className="text-ink-muted">
            · {ti('s6.bind.inDag')} <bdi dir="ltr">{s.dag}</bdi>
          </span>
        )}
        {s.roles.length > 0 && <span className="text-ink-muted">· {s.roles.join(', ')}</span>}
      </div>
      {ambiguous && (
        <p className="m-0 text-xs text-status-warning" data-testid="exchange-ambiguous">
          {ti('s6.bind.ambiguous')}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Select
          value={m.action}
          onChange={(e) => {
            const action = e.target.value as ExMember['action'];
            onChange({
              ...m,
              action,
              device_id: action === 'link' ? (ambiguous ? null : s.device_id) : null,
              bindServer: action !== 'skip',
              bindEndpoints: action !== 'skip',
            });
          }}
          aria-label={ti('s6.bind.actionFor', { name: s.name })}
          className="max-w-[16rem]"
          data-testid="exchange-action"
        >
          {linkable && <option value="link">{ti('s6.bind.action.link')}</option>}
          <option value="create">{ti('s6.bind.action.create')}</option>
          <option value="skip">{ti('s6.bind.action.skip')}</option>
        </Select>
        {m.action === 'link' && ambiguous && (
          <Select
            value={m.device_id ?? ''}
            onChange={(e) =>
              onChange({ ...m, device_id: e.target.value ? Number(e.target.value) : null })
            }
            aria-label={ti('s6.bind.candidate')}
            className="max-w-[16rem]"
            data-testid="exchange-candidate"
          >
            <option value="">{ti('s6.bind.candidatePick')}</option>
            {s.candidates.map((c) => (
              <option key={c.device_id} value={c.device_id}>
                {c.name}
              </option>
            ))}
          </Select>
        )}
      </div>
      {m.action !== 'skip' && (
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          <Checkbox
            label={ti('s6.bind.bindServer')}
            checked={m.bindServer}
            onChange={(v) => onChange({ ...m, bindServer: v, bindEndpoints: v && m.bindEndpoints })}
          />
          <Checkbox
            label={ti('s6.bind.bindEndpoints')}
            checked={m.bindServer && m.bindEndpoints}
            disabled={!m.bindServer}
            onChange={(v) => onChange({ ...m, bindEndpoints: v })}
          />
        </div>
      )}
    </li>
  );
}

/** The servers with link / create / skip and their binds (the bind dialog and the organisation card). */
export function ExchangeMembersEditor({
  servers,
  value,
  onChange,
}: {
  servers: ExchangeServerRow[];
  value: ExchangeBindChoice;
  onChange: (c: ExchangeBindChoice) => void;
}) {
  const ti = useInfraT();
  const init = initialExchangeChoice({ servers });
  const counts = { link: 0, create: 0, skip: 0 };
  for (const s of servers) counts[(value[s.name] ?? init[s.name]).action]++;
  return (
    <section className="grid gap-2" data-testid="exchange-servers">
      <h3 className="m-0 text-[15px] font-semibold">{ti('s6.bind.serversTitle')}</h3>
      <p className="m-0 text-[13px] text-ink-muted">{ti('s6.bind.serversHint')}</p>
      <p className="m-0 text-[13px]" data-testid="exchange-counts">
        {ti('s6.bind.counts', {
          link: formatNumber(counts.link, 0),
          create: formatNumber(counts.create, 0),
          skip: formatNumber(counts.skip, 0),
        })}
      </p>
      <ul className="m-0 grid list-none gap-2 p-0">
        {servers.map((s) => (
          <ServerRow
            key={s.name}
            s={s}
            m={value[s.name] ?? init[s.name]}
            onChange={(m) => onChange({ ...init, ...value, [s.name]: m })}
          />
        ))}
      </ul>
    </section>
  );
}

export function ExchangeBindBlock({
  preview: p,
  value,
  onChange,
}: {
  preview: ExchangePreview;
  value: ExchangeBindChoice;
  onChange: (c: ExchangeBindChoice) => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const err = p.org_error;
  const errText = err ? exReasonText(ti, i18n.language, 'ldap', err.reason, err.message_l10n) : '';
  const sets = Object.keys(p.counts).sort();
  return (
    <div className="grid gap-5 rounded-xl border border-line p-4" data-testid="exchange-bind">
      <div className="grid gap-1.5">
        <h3 className="m-0 text-[15px] font-semibold">{ti('s6.bind.title')}</h3>
        {p.org ? (
          <p className="m-0 text-[13.5px]" data-testid="exchange-bind-org">
            {ti('s6.ldap.org')}{' '}
            <bdi dir="auto" className="font-medium">
              {p.org.name}
            </bdi>
          </p>
        ) : (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="exchange-bind-noorg" className="grid gap-1">
              <span>{ti('s6.bind.noOrg')}</span>
              {err && errText && (
                <span data-testid="exchange-bind-org-error" data-reason={err.reason ?? ''}>
                  {errText}
                </span>
              )}
            </span>
          </Notice>
        )}
        {p.versions.length > 0 && (
          <ul
            className="m-0 grid list-none gap-1 p-0 text-[13.5px]"
            data-testid="exchange-versions"
          >
            {p.versions.map((v) => (
              <li
                key={v.version}
                className="flex flex-wrap items-center gap-2"
                data-testid="exchange-version"
              >
                <bdi dir="ltr">{v.version}</bdi>
                <span className="text-ink-muted">
                  {ti('s6.bind.servers', { count: v.servers, n: formatNumber(v.servers, 0) })}
                </span>
                <VersionBadge status={v.version_status} />
                <SupportText support={v.support} />
              </li>
            ))}
          </ul>
        )}
        <p className="m-0 text-[13.5px] text-ink-muted" data-testid="exchange-summary">
          {ti('s6.bind.dags', { count: p.dags.length, n: formatNumber(p.dags.length, 0) })}
          {p.dags.length > 0 && (
            <>
              {' ('}
              {p.dags.map((d, i) => (
                <span key={d.name}>
                  {i > 0 && ', '}
                  <bdi dir="ltr">{d.name}</bdi>
                </span>
              ))}
              {')'}
            </>
          )}
          {' · '}
          {ti('s6.bind.databases', { count: p.databases, n: formatNumber(p.databases, 0) })}
        </p>
      </div>

      {p.servers.length > 0 && (
        <ExchangeMembersEditor servers={p.servers} value={value} onChange={onChange} />
      )}

      {sets.length > 0 && (
        <section className="grid gap-2" data-testid="exchange-bind-sets">
          <h3 className="m-0 text-[15px] font-semibold">{ti('s2.bind.setsTitle')}</h3>
          <ul className="m-0 grid list-none gap-1.5 p-0 text-[14px]">
            {sets.map((k) => {
              const c = p.counts[k];
              return (
                <li key={k} className="grid gap-0.5" data-testid="exchange-bind-set" data-set={k}>
                  <span>
                    <b dir="auto">{ti(`s6.set.${k}`, { defaultValue: k })}</b>
                    {': '}
                    {c.rows === 0
                      ? ti('f0.bind.nothingFound')
                      : ti('s2.bind.found', { count: c.rows, n: formatNumber(c.rows, 0) })}
                  </span>
                  {c.capped && c.cap && (
                    <SetCapLine cap={c.cap} admin={isAdmin} testId="exchange-bind-capped" />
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
