// [infra-S1] S1-F2: the `vsphere` block of the bind dialog for `vmware_vcenter` / standalone
// `vmware_esxi_host` (api.md § [infra-S1] `BindingPreview.vsphere` and the apply body): version and
// inventory read, the privilege report with the explicit "I accept the risk" step for an account with
// more than read rights (owner decision 4: without it the binding is created blocked), the host
// preview with group, auto-add and a per-host link / create / skip choice (owner decision 2: nothing
// is created before this confirmation), and the inventory conditions with "would flag now" counts.
import { useTranslation } from 'react-i18next';
import type {
  HostChoice,
  HostPreview,
  HostPreviewItem,
  VsphereBindBody,
  VsphereCondition,
  VspherePreview,
} from '../../../api/infraVsphere';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { GroupSelect } from '../../EntityForms';
import { Banner } from '../../kit';
import { Checkbox, cx, Notice, Select, Switch } from '../../ui';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';

/** What the user chose in the block (kept by the dialog; reset with every new preview). */
export type VsphereBindChoice = {
  acceptRisk: boolean;
  hostsNow: boolean;
  groupId: number | null;
  autoAdd: boolean;
  /** per host ref: a choice that differs from the proposal */
  overrides: Record<string, HostChoice>;
  conditions: Partial<Record<VsphereCondition, boolean>>;
};

export function initialVsphereChoice(p: VspherePreview | null | undefined): VsphereBindChoice {
  return {
    acceptRisk: false,
    hostsNow: !!p?.hosts && p.hosts.items.some((h) => h.proposed !== 'existing'),
    groupId: null,
    autoAdd: true,
    overrides: {},
    conditions: {},
  };
}

/** The choices a host offers: link only to a unique match; an existing host device has none. */
export function hostChoices(h: HostPreviewItem): HostChoice[] {
  if (h.proposed === 'existing' || h.device_id !== null) return [];
  return h.match && !h.ambiguous ? ['link', 'create', 'skip'] : ['create', 'skip'];
}

export function hostChoice(
  h: HostPreviewItem,
  c: Pick<HostsValue, 'overrides'>,
): HostChoice | 'existing' {
  return c.overrides[h.ref] ?? h.proposed;
}

/** What blocks applying: hosts to add without a group. */
export function vsphereBindInvalid(p: VspherePreview | null | undefined, c: VsphereBindChoice) {
  return !!p?.hosts && c.hostsNow && c.groupId === null;
}

/** The apply body's `vsphere` key. */
export function vsphereBindBody(p: VspherePreview, c: VsphereBindChoice): VsphereBindBody {
  const out: VsphereBindBody = {};
  const conditions: Partial<Record<VsphereCondition, boolean>> = {};
  for (const x of p.conditions)
    if (c.conditions[x.condition] !== undefined && c.conditions[x.condition] !== x.enabled)
      conditions[x.condition] = c.conditions[x.condition];
  if (Object.keys(conditions).length) out.conditions = conditions;
  if (p.hosts) {
    if (c.hostsNow && c.groupId !== null) {
      const overrides: Record<string, HostChoice> = {};
      for (const h of p.hosts.items) {
        const v = c.overrides[h.ref];
        if (v && v !== h.proposed && hostChoices(h).includes(v)) overrides[h.ref] = v;
      }
      out.hosts = {
        group_id: c.groupId,
        auto_add: c.autoAdd,
        ...(Object.keys(overrides).length ? { overrides } : {}),
      };
    } else out.hosts = null;
  }
  if (p.privileges.state === 'excess' && c.acceptRisk && p.privileges.digest)
    out.accept_risk_digest = p.privileges.digest;
  return out;
}

/** Counts after the user's choices (the preview's counts are for the proposal). */
function hostCounts(items: HostPreviewItem[], c: Pick<HostsValue, 'overrides'>) {
  let create = 0;
  let link = 0;
  for (const h of items) {
    if (h.over_cap) continue;
    const v = hostChoice(h, c);
    if (v === 'create') create++;
    if (v === 'link') link++;
  }
  return { create, link };
}

/** The host choices kept by the bind block and the vCenter card's "confirm hosts" dialog. */
export type HostsValue = Pick<VsphereBindChoice, 'hostsNow' | 'groupId' | 'autoAdd' | 'overrides'>;

/**
 * Host preview with group, auto-add and per-host choices. `withNow`: the "add now / not now" switch
 * (the bind dialog); without it the hosts are always confirmed (the vCenter card).
 */
export function HostsChooser<V extends HostsValue>({
  hosts,
  value,
  onChange,
  withNow = true,
}: {
  hosts: HostPreview;
  value: V;
  onChange: (c: V) => void;
  withNow?: boolean;
}) {
  const ti = useInfraT();
  const counts = hostCounts(hosts.items, value);
  const label = (h: HostPreviewItem, v: HostChoice) =>
    v === 'link'
      ? ti('s1.bind.hosts.choice.link', { name: h.match?.device_name ?? '' })
      : ti(`s1.bind.hosts.choice.${v}`);
  return (
    <section className="grid gap-3" data-testid="vs-bind-hosts">
      <h3 className="m-0 text-[15px] font-semibold">{ti('s1.bind.hosts.title')}</h3>
      <p className="m-0 text-[13px] text-ink-muted">{ti('s1.bind.hosts.intro')}</p>
      {withNow && (
        <Checkbox
          label={ti('s1.bind.hosts.now')}
          checked={value.hostsNow}
          onChange={(v) => onChange({ ...value, hostsNow: v })}
        />
      )}
      {withNow && !value.hostsNow ? (
        <p className="m-0 text-[13px] text-ink-muted" data-testid="vs-bind-hosts-later">
          {ti('s1.bind.hosts.later')}
        </p>
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block min-w-0">
              <span className="mb-1.5 block text-[13.5px] text-ink-muted">
                {ti('s1.bind.hosts.group')}
                <span className="ms-0.5 text-status-down">*</span>
              </span>
              <span data-testid="vs-bind-group">
                <GroupSelect
                  value={value.groupId}
                  onChange={(g) => onChange({ ...value, groupId: g })}
                  allowRoot
                  rootLabel={ti('s1.bind.hosts.chooseGroup')}
                />
              </span>
              {value.groupId === null && (
                <span className="mt-1 block text-xs text-status-down">
                  {ti('s1.bind.hosts.groupRequired')}
                </span>
              )}
            </label>
            <div className="self-end pb-2">
              <Checkbox
                label={ti('s1.bind.hosts.autoAdd')}
                checked={value.autoAdd}
                onChange={(v) => onChange({ ...value, autoAdd: v })}
              />
            </div>
          </div>
          <ul className="m-0 grid list-none gap-2 p-0" data-testid="vs-bind-host-list">
            {hosts.items.map((h) => {
              const choices = hostChoices(h);
              const cur = hostChoice(h, value);
              return (
                <li
                  key={h.ref}
                  data-testid="vs-bind-host"
                  data-ref={h.ref}
                  data-choice={cur}
                  className={cx(
                    'grid min-w-0 gap-2 rounded-lg border border-line px-3 py-2.5 sm:grid-cols-[1fr_auto] sm:items-center',
                    h.over_cap && 'opacity-70',
                  )}
                >
                  <div className="min-w-0 text-[13.5px]">
                    <bdi dir="auto" className="font-medium">
                      {h.name}
                    </bdi>
                    <div className="flex flex-wrap gap-x-3 text-xs text-ink-muted">
                      {h.cluster && (
                        <span>
                          {ti('s1.bind.hosts.cluster')}: <bdi dir="auto">{h.cluster}</bdi>
                        </span>
                      )}
                      {h.mgmt_ip && (
                        <span>
                          {ti('s1.bind.hosts.address')}: <bdi dir="ltr">{h.mgmt_ip}</bdi>
                        </span>
                      )}
                      {h.version && (
                        <span>
                          {ti('s1.bind.hosts.version')}: <bdi dir="ltr">{h.version}</bdi>
                        </span>
                      )}
                      {h.match && !h.ambiguous && (
                        <span>
                          <bdi dir="auto">{h.match.device_name}</bdi> ·{' '}
                          {ti(`s1.bind.hosts.matchBy.${h.match.by}`)}
                        </span>
                      )}
                      {h.ambiguous && (
                        <span className="text-status-warning" data-testid="vs-bind-ambiguous">
                          {ti('s1.bind.hosts.ambiguous')}
                        </span>
                      )}
                      {h.over_cap && (
                        <span className="font-semibold" data-testid="vs-bind-overcap">
                          {ti('s1.bind.hosts.overCap')}
                        </span>
                      )}
                    </div>
                  </div>
                  {choices.length === 0 ? (
                    <span className="text-[13px] text-ink-muted">
                      {ti('s1.bind.hosts.existing')}
                    </span>
                  ) : (
                    <Select
                      aria-label={`${ti('s1.bind.hosts.action')}: ${h.name}`}
                      data-testid="vs-bind-host-choice"
                      value={cur}
                      disabled={h.over_cap}
                      onChange={(e) =>
                        onChange({
                          ...value,
                          overrides: { ...value.overrides, [h.ref]: e.target.value as HostChoice },
                        })
                      }
                      className="sm:w-56"
                    >
                      {choices.map((v) => (
                        <option key={v} value={v}>
                          {label(h, v)}
                        </option>
                      ))}
                    </Select>
                  )}
                </li>
              );
            })}
          </ul>
          <p className="m-0 text-[13px] text-ink-muted" data-testid="vs-bind-host-summary">
            {ti('s1.bind.hosts.summary', {
              create: formatNumber(counts.create, 0),
              link: formatNumber(counts.link, 0),
              total: formatNumber(hosts.total, 0),
            })}
          </p>
          {hosts.over_cap > 0 && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="vs-bind-cap">
                {ti('s1.bind.hosts.capLine', {
                  over: formatNumber(hosts.over_cap, 0),
                  cap: formatNumber(hosts.cap, 0),
                })}
              </span>
            </Notice>
          )}
        </>
      )}
    </section>
  );
}

export function VsphereBindBlock({
  preview: p,
  value,
  onChange,
  privilegesChanged,
}: {
  preview: VspherePreview;
  value: VsphereBindChoice;
  onChange: (c: VsphereBindChoice) => void;
  /** the apply answered 409 privileges_changed and the preview was read again */
  privilegesChanged?: boolean;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const excess = p.privileges.state === 'excess';
  return (
    <div className="grid gap-5 rounded-xl border border-line p-4" data-testid="vs-bind">
      <div className="grid gap-1">
        <h3 className="m-0 text-[15px] font-semibold">{ti('s1.bind.title')}</h3>
        {p.about && (
          <p className="m-0 text-[13.5px]" data-testid="vs-bind-about">
            <bdi dir="ltr">
              {ti('s1.bind.about', {
                product: p.about.product,
                version: p.about.version,
                build: p.about.build,
              })}
            </bdi>
          </p>
        )}
        <p className="m-0 text-[13px] text-ink-muted" data-testid="vs-bind-inventory">
          {ti('s1.bind.inventory', {
            vm: formatNumber(p.inventory.vm, 0),
            template: formatNumber(p.inventory.template ?? 0, 0),
            host: formatNumber(p.inventory.host, 0),
            cluster: formatNumber(p.inventory.cluster, 0),
            datastore: formatNumber(p.inventory.datastore, 0),
          })}
        </p>
        {!p.tags_available && (
          <p className="m-0 text-[13px] text-ink-muted" data-testid="vs-bind-notags">
            {ti('s1.bind.noTags')}
          </p>
        )}
      </div>

      {privilegesChanged && (
        <Banner tone="warn" title={ti('s1.bind.accept.changed')}>
          <span data-testid="vs-bind-priv-changed" />
        </Banner>
      )}
      <PrivilegeReportView report={p.privileges} />
      {excess && (
        <div
          className="grid gap-2 rounded-lg bg-status-down-soft px-4 py-3"
          data-testid="vs-bind-accept"
        >
          <b className="text-[14px]">{ti('s1.bind.accept.title')}</b>
          <p className="m-0 text-[13px]">{ti('s1.bind.accept.body')}</p>
          <Checkbox
            label={ti('s1.bind.accept.check')}
            checked={value.acceptRisk}
            onChange={(v) => onChange({ ...value, acceptRisk: v })}
          />
          {!value.acceptRisk && (
            <p className="m-0 text-[13px] font-medium" data-testid="vs-bind-blocked-note">
              {ti('s1.bind.accept.blockedNote')}
            </p>
          )}
        </div>
      )}

      {p.hosts && <HostsChooser hosts={p.hosts} value={value} onChange={onChange} />}

      {p.conditions.length > 0 && (
        <section className="grid gap-2" data-testid="vs-bind-conditions">
          <h3 className="m-0 text-[15px] font-semibold">{ti('s1.bind.cond.title')}</h3>
          <p className="m-0 text-[13px] text-ink-muted">{ti('s1.bind.cond.intro')}</p>
          <ul className="m-0 grid list-none gap-1.5 p-0">
            {p.conditions.map((x) => {
              const on = value.conditions[x.condition] ?? x.enabled;
              const n = x.objects.down + x.objects.warning;
              return (
                <li
                  key={x.condition}
                  data-testid="vs-bind-condition"
                  data-condition={x.condition}
                  className="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded-lg px-1 py-1"
                >
                  <span className="min-w-0">
                    <span className="block text-[14px] font-medium">
                      {serverText(x.condition, x.name, i18n.language)}
                    </span>
                    <span className="block text-xs text-ink-muted" data-testid="vs-bind-flag">
                      {n === 0
                        ? ti('s1.bind.cond.flagNone')
                        : ti('s1.bind.cond.flagNow', {
                            down: formatNumber(x.objects.down, 0),
                            warning: formatNumber(x.objects.warning, 0),
                          })}
                    </span>
                  </span>
                  <Switch
                    checked={on}
                    label={serverText(x.condition, x.name, i18n.language)}
                    onChange={(v) =>
                      onChange({ ...value, conditions: { ...value.conditions, [x.condition]: v } })
                    }
                  />
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </div>
  );
}
