// [1.11 stage B] The device's Templates tab (api.md § Templates tab): the kind, the device's template
// links (both schemas) with their sensors and the per-sensor "from template" badge (follows / changed
// and which fields / found by discovery), Unlink with a preview, and (admin) the one "Link a template"
// entry point. A service (schema-2) link also shows its 1.10 binding controls (version, health,
// parameters, pause), read from `GET /api/devices/{id}/bindings`.
// [1.11 stage C] Each link also lists its discovery rules (api.md § [1.11 stage C] Discovery rules),
// read only while the device has links; a link without rules shows nothing new.
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import type { Device } from '../../api/types';
import { linksApi, qkLinks, type LinkSensor, type TemplateLink } from '../../api/links';
import { useAuth } from '../../hooks/auth';
import { BindingControls } from '../infra/bindings/BindingsTab';
import { useBindings } from '../infra/server/ServerStrips';
import { LinkIcon } from '../icons';
import { StatusBadge } from '../Status';
import { ApplyTemplateModal } from '../Templates';
import { Button, Chip, Empty, ErrorBox, Loading, TAG, TAG_TONE, cx } from '../ui';
import { DeviceKindLine } from './DeviceKindLine';
import { linkName, UnlinkDialog } from './UnlinkDialog';
import { HiddenRulesNote, LinkRules, useDeviceRules } from './DiscoveryRules';
import { DiscoverySettings } from './DiscoverySettings';
import { RuleErrorBox } from './DiscoveryParts';
import { isApiError } from '../../api/client';
import type { DeviceRules } from '../../api/discoveryRules';
import { AppLinkSetup } from './AppLinkSetup';

export function useTemplateLinks(deviceId: number, enabled = true) {
  return useQuery({
    queryKey: qkLinks.links(deviceId),
    queryFn: () => linksApi.links(deviceId),
    enabled,
    retry: false,
  });
}

function FromTemplateBadge({ s }: { s: LinkSensor }) {
  const { t } = useTranslation();
  const fields = s.overridden.map((f) => t(`links.tab.field.${f}`, { defaultValue: f })).join(', ');
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <span
        className={cx(
          TAG,
          s.from_template === 'linked'
            ? TAG_TONE.accent
            : s.from_template === 'overridden'
              ? TAG_TONE.warning
              : TAG_TONE.neutral,
        )}
        data-testid="from-template"
        data-state={s.from_template}
      >
        {s.from_template === 'linked' && <LinkIcon size={11} />}
        {t(`links.tab.from.${s.from_template}`)}
      </span>
      {s.overridden.length > 0 && (
        <span className="text-xs text-ink-muted" data-testid="from-template-fields">
          {t('links.tab.changedFields', { fields })}
        </span>
      )}
      {s.thresholds_overridden.length > 0 && (
        <span className="text-xs text-ink-muted" data-testid="from-template-thresholds">
          {t('links.tab.ownThresholds', { channels: s.thresholds_overridden.join(', ') })}
        </span>
      )}
    </span>
  );
}

function LinkCard({
  link,
  deviceId,
  deviceName,
  binding,
  onUnlink,
  rules,
  parent,
  depth = 0,
}: {
  link: TemplateLink;
  deviceId: number;
  deviceName: string;
  binding: Parameters<typeof BindingControls>[0]['x'] | undefined;
  onUnlink?: () => void;
  rules?: DeviceRules;
  /** [1.11 H7] the link of the template that includes this one (a child link) */
  parent?: TemplateLink;
  depth?: number;
}) {
  const { t, i18n } = useTranslation();
  const newer =
    link.latest_version !== null &&
    link.template_version !== null &&
    String(link.latest_version) !== String(link.template_version);
  return (
    <li
      className="grid gap-3 rounded-xl bg-surface p-4 shadow-card"
      data-testid="template-link"
      data-schema={link.schema}
      data-parent-link={parent ? parent.link_id : undefined}
      style={depth ? { marginInlineStart: `${Math.min(depth, 4) * 24}px` } : undefined}
    >
      {parent && (
        <div className="-mb-2 text-xs text-ink-muted" data-testid="template-link-parent">
          {t('links.tab.includedBy', { name: linkName(parent.template_name, i18n.language) })}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <b dir="auto">{linkName(link.template_name, i18n.language)}</b>
        {link.included === false && (
          <span data-testid="template-link-not-included">
            <span className={cx(TAG, TAG_TONE.warning)}>{t('links.tab.notIncluded')}</span>
          </span>
        )}
        <Chip>{t(`links.tpl.schema.${link.schema}`)}</Chip>
        {link.template_version !== null && (
          <span className="text-[13px] text-ink-muted">
            {t('links.tab.version', { version: link.template_version })}
          </span>
        )}
        {newer && (
          <Chip tone="accent">{t('links.tab.newer', { version: link.latest_version })}</Chip>
        )}
        {link.instance_key && (
          <bdi dir="ltr" className="text-[13px] text-ink-muted">
            {link.instance_key}
          </bdi>
        )}
        {(link.state === 'active' || link.state === 'paused') && (
          <Chip>{t(`links.tab.state.${link.state}`)}</Chip>
        )}
        {!link.template_available && (
          <span className="text-[13px] text-status-warning">{t('links.tab.unavailable')}</span>
        )}
        <span className="text-[13px] text-ink-muted" data-testid="template-link-counts">
          {t('links.tab.counts', {
            sensors: link.counts.sensors,
            linked: link.counts.linked,
            overridden: link.counts.overridden,
          })}
        </span>
        {onUnlink && (
          <Button
            size="sm"
            variant="danger"
            className="ms-auto"
            onClick={onUnlink}
            data-testid="unlink-open"
          >
            {t('links.tab.unlink')}
          </Button>
        )}
      </div>
      {binding && (
        <div className="grid gap-2 rounded-lg bg-surface-sunken p-3" data-testid="binding-row">
          <BindingControls x={binding} deviceId={deviceId} />
        </div>
      )}
      {/* [1.11 stage D] H1: the SQL Server / Exchange / SharePoint setup actions of the removed cards */}
      <AppLinkSetup link={link} deviceId={deviceId} deviceName={deviceName} />
      <LinkRules linkId={link.link_id} data={rules} deviceId={deviceId} />
      {link.sensors.length === 0 ? (
        <p className="m-0 text-[13px] text-ink-muted">{t('links.tab.noSensors')}</p>
      ) : (
        <ul
          className="m-0 grid list-none gap-1 p-0 text-[13.5px]"
          aria-label={t('links.tab.colSensor')}
        >
          {link.sensors.map((s) => (
            <li
              key={s.id}
              className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-line pt-1.5 first:border-t-0 first:pt-0"
              data-testid="template-link-sensor"
            >
              <StatusBadge status={s.status} />
              <Link
                to={`/sensors/${s.id}`}
                className="min-w-0 font-medium text-accent-ink hover:underline"
              >
                <bdi dir="auto">{s.name}</bdi>
              </Link>
              <span className="text-ink-muted">
                {t(`sensorType.${s.type}`, { defaultValue: s.type })}
              </span>
              <span className="ms-auto">
                <FromTemplateBadge s={s} />
              </span>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

/** [1.11 H7] Each child link right under the link of the template that includes it (depth-first); a
 * link whose parent is not listed stays at the top level. Without child links: the list as it is. */
export function nestLinks(
  items: TemplateLink[],
): { link: TemplateLink; parent?: TemplateLink; depth: number }[] {
  const byId = new Map(items.map((l) => [l.link_id, l]));
  const kids = new Map<number, TemplateLink[]>();
  for (const l of items) {
    if (l.parent_link_id !== null && byId.has(l.parent_link_id) && l.parent_link_id !== l.link_id)
      kids.set(l.parent_link_id, [...(kids.get(l.parent_link_id) ?? []), l]);
  }
  const out: { link: TemplateLink; parent?: TemplateLink; depth: number }[] = [];
  const seen = new Set<number>();
  const walk = (l: TemplateLink, depth: number, parent?: TemplateLink) => {
    if (seen.has(l.link_id)) return;
    seen.add(l.link_id);
    out.push({ link: l, parent, depth });
    for (const c of kids.get(l.link_id) ?? []) walk(c, depth + 1, l);
  };
  for (const l of items) if (l.parent_link_id === null || !byId.has(l.parent_link_id)) walk(l, 0);
  for (const l of items) walk(l, 0); // a loop of parents (never written): listed anyway
  return out;
}

export function TemplatesTab({ device }: { device: Device }) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const q = useTemplateLinks(device.id);
  const items = Array.isArray(q.data?.items) ? q.data.items : [];
  // the 1.10 binding controls of a service link (binding id = link id); a service link is listed
  // only while its area is ON
  const hasService = items.some((x) => x.schema === 2);
  const bindings = useBindings(device.id, hasService);
  const bindingOf = (l: TemplateLink) =>
    hasService && l.schema === 2 ? bindings.data?.items.find((b) => b.id === l.link_id) : undefined;
  const rulesQ = useDeviceRules(device.id, items.length > 0);
  const rules = rulesQ.data;
  const [linking, setLinking] = useState(false);
  const [unlinking, setUnlinking] = useState<TemplateLink | null>(null);
  return (
    <div className="grid gap-3" data-testid="templates-tab">
      <div className="flex flex-wrap items-start justify-between gap-3 rounded-xl bg-surface p-4 shadow-card">
        <DeviceKindLine deviceId={device.id} />
        {isAdmin && (
          <Button variant="primary" onClick={() => setLinking(true)} data-testid="tpl-link-open">
            {t('links.tab.link')}
          </Button>
        )}
      </div>
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      {q.data && (
        <>
          {q.data.hidden_links > 0 && (
            <p className="m-0 text-[13px] text-ink-muted" data-testid="templates-hidden">
              {t('links.tab.hidden', { count: q.data.hidden_links })}
            </p>
          )}
          {!items.length && <Empty>{t('links.tab.none')}</Empty>}
          <ul className="m-0 grid list-none gap-2 p-0">
            {nestLinks(items).map(({ link: l, parent, depth }) => (
              <LinkCard
                key={l.link_id}
                link={l}
                deviceId={device.id}
                deviceName={device.name}
                binding={bindingOf(l)}
                onUnlink={isAdmin ? () => setUnlinking(l) : undefined}
                rules={rules}
                parent={parent}
                depth={depth}
              />
            ))}
          </ul>
          {q.data.standalone_sensors > 0 && (
            <p className="m-0 text-[13px] text-ink-muted" data-testid="templates-standalone">
              {t('links.tab.standalone', { count: q.data.standalone_sensors })}
            </p>
          )}
          {rules && <HiddenRulesNote count={rules.hidden_rules} />}
          {!(isApiError(rulesQ.error) && rulesQ.error.status === 404) && (
            <RuleErrorBox error={rulesQ.error} />
          )}
          {isAdmin && rules && rules.rules.length > 0 && <DiscoverySettings />}
        </>
      )}
      {isAdmin && (
        <ApplyTemplateModal open={linking} onClose={() => setLinking(false)} device={device} />
      )}
      {unlinking && (
        <UnlinkDialog link={unlinking} deviceId={device.id} onClose={() => setUnlinking(null)} />
      )}
    </div>
  );
}
