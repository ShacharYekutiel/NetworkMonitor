// [infra-S3] S3-F2: the `winrm` block of the bind dialog for `windows_server` / `windows_app_generic`
// (api.md § [infra-S3] `BindingPreview.winrm` and the apply body `winrm: {accept_risk_digest?}`;
// architecture § IT.8.5, § IT.8.6): what was read (Windows caption, version and product type) with
// the version / support badge — platform-aware: a workstation (ProductType 1) is said to be best
// effort —, or why nothing could be read (the connection test's reasons); the privilege report with
// the explicit "I accept the risk" step for an account that can change the server (without it the
// binding is created blocked); for `windows_app_generic` the services picker over the live list of
// the dry run (filter, multi-select; the picked names become the template's `services` parameter;
// a list cut at the row limit — the S2 `SetCap` of `counts.services` with `limit: query_rows` — says so
// and names the setting); and per set what was found and when
// the set's limit was reached. A 409 privileges_changed on apply reads the preview again (the
// dialog does it; this block says so).
import { useMemo, useState } from 'react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { BindingSupport, VersionStatus } from '../../../api/infra';
import type { L10n } from '../../../api/dashboards';
import type { WinrmBindBody, WinrmPreview, WinrmService } from '../../../api/infraServers';
import type { SetCap } from '../../../api/infraStorage';
import { useAuth } from '../../../hooks/auth';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { Banner } from '../../kit';
import { StatusGlyph } from '../../Status';
import { Checkbox, Input, Notice } from '../../ui';
import { WinrmAboutText, winrmReasonText } from '../credentials/WinrmTestDialog';
import { limitAnchor } from '../settings/InfraLimits';
import { SetCapLine } from '../storage/SetCapLine';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { SupportText } from './SupportText';
import { VersionBadge } from './VersionBadge';

/** The `windows_app_generic` parameter the picker fills (architecture § IT.8.5: names or one RE2). */
export const WINRM_SERVICES_PARAM = 'services';

/** What the user chose in the block (kept by the dialog; reset with every new preview). */
export type WinrmBindChoice = { acceptRisk: boolean };

export function initialWinrmChoice(): WinrmBindChoice {
  return { acceptRisk: false };
}

/** The apply body's `winrm` key: the digest only for an excess account the user accepted. */
export function winrmBindBody(p: WinrmPreview, c: WinrmBindChoice): WinrmBindBody {
  return p.privileges.state === 'excess' && c.acceptRisk && p.privileges.digest
    ? { accept_risk_digest: p.privileges.digest }
    : {};
}

/** The names in the `services` parameter's text (one per line, as ParamsForm keeps a list). */
export function servicesOf(text: string): string[] {
  return text
    .split('\n')
    .map((x) => x.trim())
    .filter(Boolean);
}

/** The services shown for a filter: by name or display name, case-insensitive. */
export function filterServices(list: WinrmService[], q: string): WinrmService[] {
  const s = q.trim().toLowerCase();
  if (!s) return list;
  return list.filter(
    (x) => x.name.toLowerCase().includes(s) || x.display_name.toLowerCase().includes(s),
  );
}

/**
 * The cap of the live services list, when it was cut at the row limit: the per-set `SetCap` of S2
 * (`counts.services.cap` with `limit: "query_rows"`; `setting` names what to raise). Null otherwise.
 */
export function servicesCap(p: WinrmPreview): SetCap | null {
  const cap = p.counts.services?.cap ?? null;
  return cap && cap.limit === 'query_rows' ? cap : null;
}

function ServicesPicker({
  services,
  cap,
  selected,
  onChange,
}: {
  services: WinrmService[];
  cap: SetCap | null;
  selected: string[];
  onChange: (names: string[]) => void;
}) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const [q, setQ] = useState('');
  const shown = useMemo(() => filterServices(services, q), [services, q]);
  const known = new Set(services.map((s) => s.name));
  // names in the parameter that the server does not list (typed, or a pattern): kept, shown apart
  const other = selected.filter((n) => !known.has(n));
  const toggle = (name: string, on: boolean) =>
    onChange(on ? [...selected, name] : selected.filter((n) => n !== name));
  const setting = cap ? ti(`limits.name.${cap.setting}`) : '';
  return (
    <section className="grid gap-2" data-testid="winrm-bind-services">
      <h3 className="m-0 text-[15px] font-semibold">{ti('s3.bind.servicesTitle')}</h3>
      <p className="m-0 text-[13px] text-ink-muted">{ti('s3.bind.servicesHint')}</p>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          type="search"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder={ti('s3.bind.servicesFilter')}
          aria-label={ti('s3.bind.servicesFilter')}
          className="min-w-0 flex-1 sm:max-w-xs"
          data-testid="winrm-bind-services-filter"
        />
        <span className="text-[13px] text-ink-muted" data-testid="winrm-bind-services-count">
          {ti('s3.bind.servicesChosen', {
            n: formatNumber(selected.length, 0),
            total: formatNumber(services.length, 0),
          })}
        </span>
      </div>
      {cap && (
        <div
          className="flex items-start gap-1.5 text-[13px] text-status-warning"
          data-testid="winrm-bind-services-capped"
        >
          <span className="mt-0.5 shrink-0">
            <StatusGlyph status="warning" size={14} />
          </span>
          <span className="min-w-0">
            {ti('s3.bind.servicesCapped', { n: formatNumber(services.length, 0) })}{' '}
            <span className="text-ink-muted">
              {ti('s2.cap.raiseRows')}{' '}
              {isAdmin ? (
                <Link
                  to={`/settings?tab=features#${limitAnchor(cap.setting)}`}
                  className="text-accent-ink underline underline-offset-2"
                  data-testid="winrm-bind-services-setting"
                >
                  {setting}
                </Link>
              ) : (
                <span className="font-medium">{setting}</span>
              )}
            </span>
          </span>
        </div>
      )}
      {other.length > 0 && (
        <p className="m-0 text-[13px]" data-testid="winrm-bind-services-other">
          {ti('s3.bind.servicesOther')}{' '}
          {other.map((n, i) => (
            <span key={n}>
              {i > 0 && ', '}
              <bdi dir="ltr" className="font-mono text-[12.5px]">
                {n}
              </bdi>
            </span>
          ))}
        </p>
      )}
      <ul
        className="m-0 grid max-h-64 list-none gap-0.5 overflow-y-auto rounded-lg border border-line p-1.5 text-[13.5px]"
        data-testid="winrm-bind-services-list"
      >
        {shown.length === 0 && (
          <li className="px-1 text-ink-muted">{ti('s3.bind.servicesNone')}</li>
        )}
        {shown.map((s) => (
          <li
            key={s.name}
            className="flex min-w-0 flex-wrap items-center gap-x-2 px-1"
            data-testid="winrm-bind-service"
            data-name={s.name}
          >
            <Checkbox
              label={<bdi dir="auto">{s.display_name || s.name}</bdi>}
              checked={selected.includes(s.name)}
              onChange={(on) => toggle(s.name, on)}
            />
            <span className="text-xs text-ink-muted">
              <bdi dir="ltr" className="font-mono">
                {s.name}
              </bdi>{' '}
              · {s.start_mode} · {s.state}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function WinrmBindBlock({
  preview: p,
  versionStatus,
  support,
  value,
  onChange,
  privilegesChanged,
  services,
  onServices,
  setNames,
}: {
  preview: WinrmPreview;
  /** the preview's version status and vendor support (BindingPreview top level) */
  versionStatus: VersionStatus | null;
  support: BindingSupport | null | undefined;
  value: WinrmBindChoice;
  onChange: (c: WinrmBindChoice) => void;
  /** the apply answered 409 privileges_changed and the preview was read again */
  privilegesChanged?: boolean;
  /** the `services` parameter's names (the picker is shown when the preview lists services) */
  services?: string[];
  onServices?: (names: string[]) => void;
  /**
   * the template's own en / he set names (`BindingPreview.sets[].name`): a set this build has no
   * `s3.set.<id>` text for is named by them, never by its raw id (owner, Server 2025: `adapters`)
   */
  setNames?: Record<string, L10n | null | undefined>;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const excess = p.privileges.state === 'excess';
  const err = p.about_error;
  const errText = err ? winrmReasonText(ti, i18n.language, err.reason, err.message_l10n) : '';
  const sets = Object.keys(p.counts).sort();
  return (
    <div className="grid gap-5 rounded-xl border border-line p-4" data-testid="winrm-bind">
      <div className="grid gap-1.5">
        <h3 className="m-0 text-[15px] font-semibold">{ti('s3.bind.title')}</h3>
        {p.about ? (
          <>
            <p
              className="m-0 flex flex-wrap items-center gap-2 text-[13.5px]"
              data-testid="winrm-bind-about"
              data-product-type={p.about.product_type}
            >
              <WinrmAboutText about={p.about} />
              <VersionBadge status={versionStatus} phase={support?.phase} />
              <SupportText support={support} />
            </p>
            {p.about.product_type === 1 && (
              <p className="m-0 text-[13px] text-ink-muted" data-testid="winrm-bind-workstation">
                {ti('s3.bind.workstation')}
              </p>
            )}
          </>
        ) : (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="winrm-bind-nologin" className="grid gap-1">
              <span>{ti('s3.bind.noLogin')}</span>
              {err && errText && (
                <span data-testid="winrm-bind-about-error" data-reason={err.reason ?? ''}>
                  {errText}
                </span>
              )}
            </span>
          </Notice>
        )}
      </div>

      {privilegesChanged && (
        <Banner tone="warn" title={ti('s3.bind.accept.changed')}>
          <span data-testid="winrm-bind-priv-changed" />
        </Banner>
      )}
      <PrivilegeReportView report={p.privileges} source="winrm" />
      {excess && (
        <div
          className="grid gap-2 rounded-lg bg-status-down-soft px-4 py-3"
          data-testid="winrm-bind-accept"
        >
          <b className="text-[14px]">{ti('s3.bind.accept.title')}</b>
          <p className="m-0 text-[13px]">{ti('s3.bind.accept.body')}</p>
          <Checkbox
            label={ti('s3.bind.accept.check')}
            checked={value.acceptRisk}
            disabled={!p.privileges.digest}
            onChange={(v) => onChange({ ...value, acceptRisk: v })}
          />
          {!value.acceptRisk && (
            <p
              className="m-0 text-[13px] font-medium"
              data-testid="winrm-bind-blocked-note"
              data-blocking={p.privileges.blocking}
            >
              {p.privileges.blocking
                ? ti('s3.bind.accept.blockedNote')
                : ti('s3.bind.accept.warnNote')}
            </p>
          )}
        </div>
      )}

      {p.services && onServices && (
        <ServicesPicker
          services={p.services}
          cap={servicesCap(p)}
          selected={services ?? []}
          onChange={onServices}
        />
      )}

      {sets.length > 0 && (
        <section className="grid gap-2" data-testid="winrm-bind-sets">
          <h3 className="m-0 text-[15px] font-semibold">{ti('s2.bind.setsTitle')}</h3>
          <ul className="m-0 grid list-none gap-1.5 p-0 text-[14px]">
            {sets.map((s) => {
              const c = p.counts[s];
              const name =
                ti(`s3.set.${s}`, { defaultValue: '' }) ||
                serverText('', setNames?.[s], i18n.language) ||
                s;
              return (
                <li
                  key={s}
                  className="grid gap-0.5"
                  data-testid="winrm-bind-set"
                  data-set={s}
                  data-capped={c.capped}
                  data-status={c.status ?? 'ok'}
                >
                  <span>
                    <b dir="auto">{name}</b>
                    {': '}
                    {c.status && c.status !== 'ok' ? (
                      // owner (Server 2025): a refused read is said, never "nothing found"
                      <span
                        className="inline-flex items-center gap-1 font-medium text-status-warning"
                        data-testid="winrm-bind-set-failed"
                      >
                        <StatusGlyph status="warning" />
                        {ti('s3.bind.setNotRead', { status: ti(`f0.health.${c.status}`) })}
                      </span>
                    ) : c.rows === 0 ? (
                      ti('f0.bind.nothingFound')
                    ) : (
                      ti('s2.bind.found', { count: c.rows, n: formatNumber(c.rows, 0) })
                    )}
                    {!c.status && c.rows > 0 && (
                      <span className="text-ink-muted">
                        {' — '}
                        {c.with_sensor === 0
                          ? ti('s2.bind.noSensor')
                          : c.with_sensor === c.rows
                            ? ti('s2.bind.eachSensor')
                            : ti('s2.bind.someSensor', {
                                count: c.with_sensor,
                                n: formatNumber(c.with_sensor, 0),
                              })}
                      </span>
                    )}
                  </span>
                  {c.capped && c.cap && (
                    <SetCapLine cap={c.cap} admin={isAdmin} testId="winrm-bind-capped" />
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
