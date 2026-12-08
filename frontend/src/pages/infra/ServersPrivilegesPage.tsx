// [infra-S3] S3-F4: Windows servers whose account rights need attention (`/infra/servers`; api.md
// § [infra-S3] `GET /api/infra/servers?state=` and `POST /api/infra/servers/privileges/accept-bulk`;
// architecture § IT.8.6 item 5, owner item 9): the servers that are blocked, have excess rights or
// whose rights could not be read, and for admins the **bulk accept**: choose servers (only excess
// ones with a digest and no current acceptance), then a dialog lists each chosen server with the
// rights and the digest that will be accepted, an explicit "I accept the risk" step, and only then
// the request — exactly those `{device_id, digest}` pairs with `confirm: "accept_risk"`, built by the
// click from what the dialog shows. The answer's refused servers are listed with their reason.
// Nothing beyond the list is accepted (future servers block on their own). Viewers see the list.
// The page is behind `infra_servers` (OFF: the feature-off page, no request).
import { useMemo, useState } from 'react';
import { Link } from 'react-router';
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { qkServers, serversApi, type WinrmHost } from '../../api/infraServers';
import { ServerStackIcon } from '../../components/icons';
import { EmptyState } from '../../components/kit';
import { StatusGlyph } from '../../components/Status';
import { PrivilegeBadge, privilegeText } from '../../components/infra/vsphere/PrivilegeReport';
import {
  Button,
  buttonClass,
  Card,
  Checkbox,
  cx,
  Empty,
  ErrorBox,
  Input,
  Loading,
  Modal,
  Notice,
  PageHeader,
  SEG_TRACK,
  tabClass,
} from '../../components/ui';
import { useAuth } from '../../hooks/auth';
import { useInfraFeature } from '../../hooks/infraFeatures';
import { useInfraT } from '../../i18n/infra';
import { formatNumber } from '../../lib/format';
import { INFRA_FEATURES_ANCHOR } from '../../lib/infraFeatures';

export const SERVER_STATES = ['blocked', 'excess', 'unknown'] as const;
export type ServerState = (typeof SERVER_STATES)[number];
/** api.md: `items` 1–500 per call (a contract bound, not a setting) */
export const BULK_MAX = 500;
const PAGE = 200;

type Refused = { device_id: number; reason: 'privileges_changed' | 'not_excess' | 'not_found' };

/** Whether a server can be chosen for the bulk accept. */
export function acceptable(h: WinrmHost): boolean {
  return (
    h.privileges.state === 'excess' && !!h.privileges.digest && !(h.risk.accepted && h.risk.current)
  );
}

/** The request items: each chosen server with the digest shown for it. */
export function bulkItems(hosts: WinrmHost[]): { device_id: number; digest: string }[] {
  return hosts
    .filter(acceptable)
    .map((h) => ({ device_id: h.device_id, digest: h.privileges.digest! }));
}

export function ServersPrivilegesRoute() {
  const { on, loaded } = useInfraFeature('infra_servers');
  if (!loaded) return <Loading />;
  return on ? <ServersPrivilegesPage /> : <ServersFeatureOff />;
}

function ServersFeatureOff() {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  return (
    <div data-testid="servers-feature-off">
      <EmptyState
        icon={ServerStackIcon}
        title={ti('s3.servers.off')}
        actions={
          isAdmin ? (
            <Link
              to={`/settings?tab=features#${INFRA_FEATURES_ANCHOR}`}
              className={buttonClass('primary')}
            >
              {ti('s1.vms.offAdmin')}
            </Link>
          ) : undefined
        }
      >
        {ti('s3.servers.offBody')}
      </EmptyState>
    </div>
  );
}

function BulkDialog({
  hosts,
  onClose,
  onDone,
}: {
  hosts: WinrmHost[];
  onClose: () => void;
  onDone: () => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const [sure, setSure] = useState(false);
  const [result, setResult] = useState<{ accepted: number[]; refused: Refused[] } | null>(null);
  const names = new Map(hosts.map((h) => [h.device_id, h.device_name]));
  const run = useMutation({
    mutationFn: (items: { device_id: number; digest: string }[]) => serversApi.acceptBulk(items),
    onSuccess: (r) => {
      setResult(r);
      onDone();
    },
  });
  return (
    <Modal
      open
      wide
      title={ti('s3.servers.bulkTitle', { count: hosts.length, n: formatNumber(hosts.length, 0) })}
      onClose={onClose}
      testId="srv-bulk-dialog"
      footer={
        result ? (
          <Button onClick={onClose}>{ti('s3.servers.close')}</Button>
        ) : (
          <>
            <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
            <Button
              variant="danger"
              disabled={!sure || hosts.length === 0}
              busy={run.isPending}
              onClick={() => run.mutate(bulkItems(hosts))}
              data-testid="srv-bulk-do"
            >
              {ti('s3.servers.bulkDo', { count: hosts.length, n: formatNumber(hosts.length, 0) })}
            </Button>
          </>
        )
      }
    >
      {result ? (
        <div className="grid gap-3" data-testid="srv-bulk-result">
          <p className="m-0 text-[14px]" data-testid="srv-bulk-accepted">
            {ti('s3.servers.accepted', { n: formatNumber(result.accepted.length, 0) })}
          </p>
          {result.refused.length > 0 && (
            <section className="grid gap-1">
              <h3 className="m-0 text-[14px] font-semibold text-status-warning">
                {ti('s3.servers.refused', { n: formatNumber(result.refused.length, 0) })}
              </h3>
              <ul className="m-0 grid list-none gap-0.5 p-0 text-[13.5px]">
                {result.refused.map((r) => (
                  <li key={r.device_id} data-testid="srv-bulk-refused" data-reason={r.reason}>
                    <bdi dir="auto">{names.get(r.device_id) ?? `#${r.device_id}`}</bdi>
                    <span className="text-ink-muted">
                      {' '}
                      — {ti(`s3.servers.reason.${r.reason}`, { defaultValue: r.reason })}
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      ) : (
        <div className="grid gap-3">
          <p className="m-0 text-[13.5px]">{ti('s3.servers.bulkBody')}</p>
          <ul
            className="m-0 grid max-h-[45vh] list-none gap-2 overflow-y-auto rounded-lg border border-line p-2 text-[13px]"
            data-testid="srv-bulk-list"
          >
            {hosts.map((h) => (
              <li
                key={h.device_id}
                className="grid gap-0.5"
                data-testid="srv-bulk-item"
                data-device={h.device_id}
              >
                <span className="font-medium">
                  <bdi dir="auto">{h.device_name}</bdi>
                </span>
                <span className="text-ink-muted">
                  {h.privileges.excess.map((x) => privilegeText(x, i18n.language)).join(' · ')}
                </span>
                <code
                  dir="ltr"
                  className="break-all text-[11.5px] text-ink-subtle"
                  data-testid="srv-bulk-digest"
                >
                  {h.privileges.digest}
                </code>
              </li>
            ))}
          </ul>
          <p className="m-0 text-[13px] text-ink-muted">{ti('s3.servers.bulkOnlyThese')}</p>
          <Checkbox label={ti('s3.servers.bulkCheck')} checked={sure} onChange={setSure} />
          <ErrorBox error={run.error} />
        </div>
      )}
    </Modal>
  );
}

export function ServersPrivilegesPage() {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const [state, setState] = useState<ServerState>('blocked');
  const [q, setQ] = useState('');
  const [chosen, setChosen] = useState<Set<number>>(new Set());
  // the chosen servers as shown when the dialog opened (a refresh behind it changes nothing there)
  const [bulk, setBulk] = useState<WinrmHost[] | null>(null);
  const params = { state, q: q.trim() || undefined, limit: PAGE };
  const list = useInfiniteQuery({
    queryKey: qkServers.list(params),
    queryFn: ({ pageParam }) =>
      serversApi.list({ ...params, ...(pageParam ? { cursor: pageParam } : {}) }),
    initialPageParam: '' as string,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const rows = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const pickable = rows.filter(acceptable);
  const picked = rows.filter((h) => chosen.has(h.device_id) && acceptable(h));
  const tooMany = picked.length > BULK_MAX;
  const toggle = (id: number, on: boolean) =>
    setChosen((c) => {
      const n = new Set(c);
      if (on) n.add(id);
      else n.delete(id);
      return n;
    });
  const choose = (s: ServerState) => {
    setState(s);
    setChosen(new Set());
  };
  return (
    <div className="grid gap-4">
      <PageHeader title={ti('s3.servers.title')} subtitle={ti('s3.servers.subtitle')} />
      <Card>
        <div className="grid gap-3" data-testid="srv-page">
          <div className="flex flex-wrap items-center gap-2">
            <div
              role="tablist"
              aria-label={ti('s3.servers.stateLabel')}
              className={SEG_TRACK}
              data-testid="srv-state"
            >
              {SERVER_STATES.map((s) => (
                <button
                  key={s}
                  type="button"
                  role="tab"
                  aria-selected={state === s}
                  className={tabClass(state === s)}
                  onClick={() => choose(s)}
                >
                  {ti(`s3.servers.state.${s}`)}
                </button>
              ))}
            </div>
            <Input
              type="search"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder={ti('s3.servers.search')}
              aria-label={ti('s3.servers.search')}
              className="min-w-0 flex-1 sm:max-w-xs"
              data-testid="srv-search"
            />
          </div>
          {isAdmin && pickable.length > 0 && (
            <div className="flex flex-wrap items-center gap-2" data-testid="srv-bulk-bar">
              <Checkbox
                label={ti('s3.servers.chooseAll', { n: formatNumber(pickable.length, 0) })}
                checked={pickable.every((h) => chosen.has(h.device_id))}
                onChange={(on) =>
                  setChosen(on ? new Set(pickable.map((h) => h.device_id)) : new Set())
                }
              />
              <Button
                variant="danger"
                size="sm"
                disabled={picked.length === 0 || tooMany}
                onClick={() => setBulk(picked)}
                data-testid="srv-bulk-open"
              >
                {ti('s3.servers.bulkOpen', {
                  count: picked.length,
                  n: formatNumber(picked.length, 0),
                })}
              </Button>
              {tooMany && (
                <span className="text-xs text-status-warning" data-testid="srv-bulk-too-many">
                  {ti('s3.servers.tooMany', { max: formatNumber(BULK_MAX, 0) })}
                </span>
              )}
            </div>
          )}
          {list.isLoading && <Loading />}
          <ErrorBox error={list.error} />
          {list.data && rows.length === 0 && <Empty>{ti(`s3.servers.none.${state}`)}</Empty>}
          {rows.length > 0 && (
            <ul className="m-0 grid list-none divide-y divide-line p-0" data-testid="srv-list">
              {rows.map((h) => {
                const can = isAdmin && acceptable(h);
                const blocked = h.collection?.state === 'blocked';
                return (
                  <li
                    key={h.device_id}
                    className="flex min-w-0 flex-wrap items-start gap-x-3 gap-y-1 py-2.5"
                    data-testid="srv-row"
                    data-device={h.device_id}
                  >
                    {isAdmin && (
                      <span className="pt-0.5">
                        <input
                          type="checkbox"
                          className="h-4 w-4"
                          aria-label={ti('s3.servers.choose', { name: h.device_name })}
                          disabled={!can}
                          checked={can && chosen.has(h.device_id)}
                          onChange={(e) => toggle(h.device_id, e.target.checked)}
                          data-testid="srv-choose"
                        />
                      </span>
                    )}
                    <div className="grid min-w-0 flex-1 gap-0.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <Link
                          to={`/devices/${h.device_id}`}
                          className="font-medium text-accent-ink hover:underline"
                        >
                          <bdi dir="auto">{h.device_name}</bdi>
                        </Link>
                        <PrivilegeBadge report={h.privileges} />
                        {blocked && (
                          <span
                            className="inline-flex items-center gap-1 text-xs text-status-down"
                            data-testid="srv-blocked"
                          >
                            <StatusGlyph status="down" />
                            {ti('s3.servers.blocked')}
                          </span>
                        )}
                        {h.risk.accepted && h.risk.current && (
                          <span className="text-xs text-ink-muted" data-testid="srv-accepted">
                            {ti('s3.servers.acceptedMark')}
                          </span>
                        )}
                      </div>
                      {h.os.caption && (
                        <bdi dir="ltr" className="text-xs text-ink-muted">
                          {h.os.caption}
                          {h.os.version ? ` · ${h.os.version}` : ''}
                        </bdi>
                      )}
                      {h.privileges.excess.length > 0 && (
                        <span
                          className={cx('text-[13px]', blocked ? 'text-status-down' : 'text-ink')}
                        >
                          {h.privileges.excess
                            .map((x) => privilegeText(x, i18n.language))
                            .join(' · ')}
                        </span>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
          {list.hasNextPage && (
            <div>
              <Button
                busy={list.isFetchingNextPage}
                onClick={() => void list.fetchNextPage()}
                data-testid="srv-more"
              >
                {ti('s3.servers.more')}
              </Button>
            </div>
          )}
          {state === 'unknown' && rows.length > 0 && (
            <Notice tone="neutral" className="text-[13px]">
              {ti('s3.priv.unknownHint')}
            </Notice>
          )}
        </div>
      </Card>
      {bulk && (
        <BulkDialog
          hosts={bulk}
          onClose={() => {
            setBulk(null);
            setChosen(new Set());
          }}
          onDone={() => void qc.invalidateQueries({ queryKey: qkServers.all })}
        />
      )}
    </div>
  );
}
