// [1.10] The Map tab of /cloud: account / region / VPC filters, the structure graph, a VPC node
// click expands or collapses its ENIs (`expand=`), any node with an inventory row opens the
// resource panel; the stale-regions banner; the empty state before the first inventory.
import { useMemo, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { endpointsAwsInventory, qkAwsInventory } from '../../api/endpointsAwsInventory';
import type { CloudGraphNode } from '../../api/typesAwsInventory';
import { regionOptions, stateStatus, toggleExpand, vpcIdOfNode } from '../../lib/cloudMap';
import { STATUS_DOT, statusClass } from '../../lib/status';
import { Banner, EmptyState } from '../kit';
import { GlobeIcon } from '../icons';
import { Button, buttonClass, Card, cx, ErrorBox, Field, Loading, Ltr, Select } from '../ui';
import { CloudGraphChart } from './CloudGraphChart';

const VPC_LIST_SIZE = 1000;

export function CloudMapView({ onOpen }: { onOpen: (resourceId: number) => void }) {
  const { t } = useTranslation();
  const [accountId, setAccountId] = useState('');
  const [region, setRegion] = useState('');
  const [vpcId, setVpcId] = useState('');
  const [expand, setExpand] = useState<string[]>([]);
  const [picked, setPicked] = useState<CloudGraphNode | null>(null);

  const accounts = useQuery({
    queryKey: qkAwsInventory.accounts,
    queryFn: endpointsAwsInventory.accounts,
  });
  const vpcQuery = {
    type: 'vpc',
    account_id: accountId || undefined,
    region: region || undefined,
    page_size: VPC_LIST_SIZE,
  };
  const vpcs = useQuery({
    queryKey: qkAwsInventory.resources(vpcQuery),
    queryFn: () => endpointsAwsInventory.resources(vpcQuery),
  });
  const graphQuery = {
    account_id: accountId || undefined,
    region: region || undefined,
    vpc_id: vpcId || undefined,
    expand,
  };
  const graph = useQuery({
    queryKey: qkAwsInventory.graph(graphQuery),
    queryFn: () => endpointsAwsInventory.graph(graphQuery),
    placeholderData: keepPreviousData,
  });

  const regions = useMemo(
    () => regionOptions(accounts.data ?? [], accountId),
    [accounts.data, accountId],
  );
  const filtered = !!(accountId || region || vpcId);
  const g = graph.data;
  const empty = !!g && g.nodes.length === 0;
  const noInventory = empty && (g.notes.includes('no_inventory') || !filtered);

  const onNode = (n: CloudGraphNode) => {
    setPicked(n);
    const vpc = vpcIdOfNode(n);
    if (vpc) setExpand((e) => toggleExpand(e, vpc));
    else if (n.resource_id != null) onOpen(n.resource_id);
  };

  return (
    <div className="grid min-w-0 gap-4" data-testid="cloud-map">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <Field label={t('cloud.filter.account')} help="help.cloud.account">
          <Select
            value={accountId}
            data-testid="map-account"
            onChange={(e) => {
              setAccountId(e.target.value);
              setRegion('');
              setVpcId('');
            }}
          >
            <option value="">{t('cloud.filter.allAccounts')}</option>
            {(accounts.data ?? []).map((a) => (
              <option key={a.id} value={a.account_id}>
                {a.name} ({a.account_id})
              </option>
            ))}
          </Select>
        </Field>
        <Field label={t('cloud.filter.region')} help="help.cloud.region">
          <Select
            value={region}
            data-testid="map-region"
            onChange={(e) => {
              setRegion(e.target.value);
              setVpcId('');
            }}
          >
            <option value="">{t('cloud.filter.allRegions')}</option>
            {regions.map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="VPC" help="help.cloud.vpc">
          <Select value={vpcId} data-testid="map-vpc" onChange={(e) => setVpcId(e.target.value)}>
            <option value="">{t('cloud.filter.allVpcs')}</option>
            {(vpcs.data?.items ?? []).map((v) => (
              <option key={v.id} value={v.resource_id}>
                {v.name ? `${v.name} (${v.resource_id})` : v.resource_id}
              </option>
            ))}
          </Select>
        </Field>
      </div>

      {g && g.stale_regions.length > 0 && (
        <Banner tone="warn" title={t('cloud.stale.title')}>
          <span className="grid gap-0.5" data-testid="cloud-stale">
            {g.stale_regions.map((r) => (
              <span key={r}>{t('cloud.stale.line', { region: r })}</span>
            ))}
          </span>
        </Banner>
      )}

      {graph.isLoading ? (
        <Loading />
      ) : graph.error ? (
        <ErrorBox error={graph.error} />
      ) : noInventory ? (
        <Card>
          <div data-testid="cloud-empty">
            <EmptyState
              icon={GlobeIcon}
              title={t('cloud.empty.title')}
              actions={
                <Link to="/settings?tab=cloud" className={buttonClass('primary')}>
                  {t('cloud.empty.action')}
                </Link>
              }
            >
              {t('cloud.empty.text')}
            </EmptyState>
          </div>
        </Card>
      ) : empty ? (
        <Card>
          <p className="m-0 text-ink-muted" data-testid="cloud-no-match">
            {t('cloud.map.noMatch')}
          </p>
        </Card>
      ) : g ? (
        <Card bodyClassName="p-0">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 pt-3 text-[13px] text-ink-muted">
            <span>{t('cloud.map.hint')}</span>
            {expand.length > 0 && (
              <Button size="sm" onClick={() => setExpand([])} data-testid="map-collapse-all">
                {t('cloud.map.collapseAll')}
              </Button>
            )}
          </div>
          <CloudGraphChart graph={g} expanded={expand} onNode={onNode} />
          {picked && (
            <div
              className="flex min-w-0 flex-wrap items-center gap-2 border-t border-line px-4 py-2.5 text-sm"
              data-testid="map-picked"
            >
              <Ltr className="min-w-0 flex-1 truncate font-medium">{picked.label}</Ltr>
              {picked.resource_id != null && (
                <Button size="sm" onClick={() => onOpen(picked.resource_id!)}>
                  {t('cloud.map.details')}
                </Button>
              )}
            </div>
          )}
          <NodeList nodes={g.nodes} expanded={expand} onNode={onNode} />
        </Card>
      ) : null}
    </div>
  );
}

/** The graph's nodes as a list (keyboard and screen readers; handy on a phone). */
function NodeList({
  nodes,
  expanded,
  onNode,
}: {
  nodes: CloudGraphNode[];
  expanded: readonly string[];
  onNode: (n: CloudGraphNode) => void;
}) {
  const { t } = useTranslation();
  return (
    <details className="border-t border-line px-4 py-2.5" data-testid="map-node-list">
      <summary className="cursor-pointer text-sm font-medium">
        {t('cloud.map.list', { count: nodes.length })}
      </summary>
      <ul className="m-0 mt-2 grid list-none gap-0.5 p-0">
        {nodes.map((n) => {
          const vpc = vpcIdOfNode(n);
          const clickable = !!vpc || n.resource_id != null;
          const status = stateStatus(n.state);
          return (
            <li key={n.id} className="min-w-0">
              <button
                type="button"
                disabled={!clickable}
                onClick={() => onNode(n)}
                data-node={n.id}
                aria-expanded={vpc ? expanded.includes(vpc) : undefined}
                className={cx(
                  'flex w-full min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-start text-sm',
                  clickable ? 'hover:bg-surface-hover' : 'cursor-default',
                )}
              >
                <span
                  className={cx(
                    'inline-block h-2 w-2 shrink-0 rounded-full',
                    statusClass(status, STATUS_DOT),
                  )}
                  aria-hidden="true"
                />
                <span className="shrink-0 text-ink-muted">
                  {t(`cloud.nodeType.${n.type}`, { defaultValue: n.type })}
                </span>
                <Ltr className="min-w-0 flex-1 truncate">{n.label}</Ltr>
                {n.count != null && n.count > 0 && (
                  <span className="shrink-0 text-xs text-ink-muted">
                    {t('cloud.map.enis', { count: n.count })}
                  </span>
                )}
                {n.state && <Ltr className="shrink-0 text-xs text-ink-muted">{n.state}</Ltr>}
              </button>
            </li>
          );
        })}
      </ul>
    </details>
  );
}
