import { useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints } from '../../api/endpoints';
import type { Trap } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { useLogsLive } from '../../hooks/prefs';
import { ruleFromTrap, type RuleForm } from '../../lib/eventRules';
import { formatDateTime, formatDuration } from '../../lib/format';
import {
  emptyFilter,
  liveAllowed,
  matchesTrap,
  SEVERITY_HEX,
  rangeOf,
  ticksToSeconds,
  trapQuery,
  withCursor,
  type LogFilter,
} from '../../lib/logs';
import { DetailRows, Drawer } from '../Drawer';
import { RefreshIcon } from '../icons';
import { DroppedSendersNotice } from '../features/IngestStatus';
import { Button, Card, cx, Empty, ErrorBox, Loading } from '../ui';
import { LogRow, LogTable, SourceCell, TopList, topSourceItems, useGroupDevices } from './common';
import { LogFilterBar } from './FilterBar';
import { Histogram } from './Histogram';
import { RuleEditorModal } from './RuleEditor';
import { useRuleName } from './rules';
import { LiveToggle, NewRecordsBar } from './SyslogView';
import { useLogFeed } from './useLogFeed';

const th =
  'sticky top-0 z-10 whitespace-nowrap border-b border-line bg-surface px-2 py-1.5 text-start text-xs font-medium text-ink-muted';
const td = 'border-b border-line px-2 py-1 align-top';

export function TrapDetail({
  trap,
  onClose,
  onCreateRule,
}: {
  trap: Trap | null;
  onClose: () => void;
  onCreateRule?: (t: Trap) => void;
}) {
  const { t } = useTranslation();
  const ruleName = useRuleName();
  const up = trap ? ticksToSeconds(trap.uptime_ticks) : null;
  return (
    <Drawer
      open={!!trap}
      onClose={onClose}
      testId="trap-detail"
      title={trap ? <bdi dir="ltr">{trap.trap_name ?? trap.trap_oid}</bdi> : t('traps.detail')}
      footer={
        trap &&
        onCreateRule && (
          <Button variant="primary" onClick={() => onCreateRule(trap)}>
            {t('traps.createRule')}
          </Button>
        )
      }
    >
      {trap && (
        <div className="space-y-4">
          <p dir="ltr" className="text-left font-mono text-xs">
            {trap.summary}
          </p>
          <DetailRows
            rows={[
              [t('logs.col.time'), formatDateTime(trap.time)],
              [t('logs.col.source'), <SourceCell r={trap} />],
              [t('logs.sourceIp'), <bdi dir="ltr">{trap.source_ip}</bdi>],
              [t('traps.agentAddr'), <bdi dir="ltr">{trap.agent_addr ?? '—'}</bdi>],
              [t('traps.version'), `${trap.version} · ${trap.pdu}`],
              [t('traps.securityName'), <bdi dir="ltr">{trap.security_name ?? '—'}</bdi>],
              [
                t('traps.trapOid'),
                <bdi dir="ltr" className="font-mono text-xs">
                  {trap.trap_oid}
                </bdi>,
              ],
              [t('traps.uptime'), up === null ? '—' : formatDuration(up)],
              [
                t('logs.matchedRules'),
                trap.matched_rule_ids.length ? trap.matched_rule_ids.map(ruleName).join(', ') : '—',
              ],
            ]}
          />
          <div>
            <h4 className="mb-1 text-xs font-semibold text-ink-muted">{t('traps.varbinds')}</h4>
            <div className="overflow-x-auto">
              <table className="w-full text-[13px]" data-testid="varbinds">
                <thead>
                  <tr>
                    <th className={th}>{t('traps.vb.name')}</th>
                    <th className={th}>{t('traps.vb.oid')}</th>
                    <th className={th}>{t('traps.vb.type')}</th>
                    <th className={th}>{t('traps.vb.value')}</th>
                  </tr>
                </thead>
                <tbody>
                  {trap.varbinds.map((v, i) => (
                    <tr key={i}>
                      <td className={td}>
                        <bdi dir="ltr">{v.name ?? '—'}</bdi>
                      </td>
                      <td className={cx(td, 'font-mono')}>
                        <bdi dir="ltr">{v.oid}</bdi>
                      </td>
                      <td className={td}>{v.type}</td>
                      <td className={cx(td, 'break-all font-mono')} title={v.value}>
                        <bdi dir="ltr">{v.display}</bdi>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </Drawer>
  );
}

/** [2b-3] Traps: same pattern as syslog (columns time, device/source, version, trap name, summary). */
export function TrapsView({ deviceId }: { deviceId?: number }) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const [filter, setFilter] = useState<LogFilter>(() =>
    emptyFilter({ deviceId: deviceId ?? null }),
  );
  const [anchor, setAnchor] = useState(() => Date.now());
  const [live, setLive] = useLogsLive();
  const [selected, setSelected] = useState<Trap | null>(null);
  const [ruleDraft, setRuleDraft] = useState<RuleForm | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const update = (p: Partial<LogFilter>) => {
    setFilter((f) => ({ ...f, ...p }));
    setAnchor(Date.now());
  };
  const range = rangeOf(filter, anchor);
  const query = range.ok ? trapQuery(filter, range) : null;
  const groupDevices = useGroupDevices(filter.groupId);
  const canLive = liveAllowed(filter);
  const feed = useLogFeed<Trap>({
    queryKey: ['traps', query],
    fetchPage: (c) => endpoints.traps(withCursor(query!, c)),
    enabled: !!query,
    live: live && canLive,
    topic: 'trap',
    matches: (x) => matchesTrap(x, filter, groupDevices),
  });
  const stats = useQuery({
    queryKey: ['trap-stats', query],
    queryFn: () => endpoints.trapStats(query!),
    enabled: !!query,
    refetchInterval: live && canLive ? 60_000 : false,
  });

  return (
    <div className="space-y-4" data-testid="traps-view">
      <Card bodyClassName="px-5 py-4">
        <LogFilterBar
          kind="trap"
          filter={filter}
          onChange={update}
          fixedDevice={deviceId !== undefined}
          extra={
            <>
              <LiveToggle live={live} allowed={canLive} onChange={setLive} />
              <Button
                size="sm"
                onClick={() => setAnchor(Date.now())}
                aria-label={t('common.refresh')}
              >
                <RefreshIcon size={13} />
              </Button>
            </>
          }
        />
        {!range.ok && (
          <ErrorBox className="mt-2" error={new Error(t(`logs.rangeErr.${range.error}`))} />
        )}
      </Card>
      {stats.data && (
        <Card bodyClassName="px-5 py-4">
          <div className="text-[13px] text-ink-muted">
            {t('logs.total', { n: stats.data.total })}
          </div>
          <Histogram
            times={stats.data.buckets.map((b) => b.t)}
            series={[
              {
                name: t('traps.title'),
                color: SEVERITY_HEX.sky,
                data: stats.data.buckets.map((b) => b.count),
              },
            ]}
            bucketS={stats.data.bucket_s}
            from={stats.data.since}
            to={stats.data.until}
          />
        </Card>
      )}
      <Card bodyClassName="p-0">
        <ErrorBox error={feed.error} className="m-3" />
        {feed.isLoading && <Loading />}
        <div
          ref={scrollRef}
          className="max-h-[65vh] overflow-auto"
          onScroll={(e) => feed.onScroll(e.currentTarget)}
        >
          <NewRecordsBar
            count={feed.pendingCount}
            onShow={() => {
              scrollRef.current?.scrollTo({ top: 0 });
              feed.showPending();
            }}
          />
          {!feed.isLoading && !feed.items.length ? (
            <Empty>
              {t('traps.empty')}
              {/* [1.8.1] nothing here may be because the senders are not devices yet */}
              <DroppedSendersNotice className="mt-2" />
            </Empty>
          ) : (
            <LogTable head={[t('traps.name'), t('logs.col.time')]}>
              {feed.items.map((x) => (
                <LogRow
                  key={x.id}
                  onClick={() => setSelected(x)}
                  title={<span title={x.trap_oid}>{x.trap_name ?? x.trap_oid}</span>}
                  time={x.time}
                  sub={
                    <>
                      {deviceId === undefined && (
                        <>
                          <SourceCell r={x} />
                          {' · '}
                        </>
                      )}
                      <bdi dir="ltr" className="font-mono text-[12.5px]">
                        {x.summary}
                      </bdi>
                      {' · '}
                      {x.version}
                      {x.pdu === 'inform' && ` (${t('traps.inform')})`}
                    </>
                  }
                />
              ))}
            </LogTable>
          )}
          {feed.hasMore && (
            <div className="flex justify-center p-2">
              <Button size="sm" busy={feed.loadingMore} onClick={feed.loadMore}>
                {t('logs.loadMore')}
              </Button>
            </div>
          )}
        </div>
      </Card>
      {/* top sources / programs under the lines (the prototype shows the lines first) */}
      {stats.data && stats.data.total > 0 && (
        <Card bodyClassName="px-[22px] py-5">
          <div className="grid grid-cols-1 gap-x-10 gap-y-6 sm:grid-cols-2">
            {deviceId === undefined && (
              <TopList
                title={t('logs.topSources')}
                items={topSourceItems(stats.data.top_sources).slice(0, 5)}
              />
            )}
            <TopList
              title={t('traps.topTraps')}
              items={stats.data.top_traps.slice(0, 5).map((x) => ({
                key: x.trap_oid,
                label: <bdi dir="ltr">{x.trap_name ?? x.trap_oid}</bdi>,
                count: x.count,
              }))}
            />
          </div>
        </Card>
      )}
      <TrapDetail
        trap={selected}
        onClose={() => setSelected(null)}
        onCreateRule={
          isAdmin
            ? (x) => {
                setSelected(null);
                setRuleDraft(ruleFromTrap(x));
              }
            : undefined
        }
      />
      {isAdmin && (
        <RuleEditorModal
          open={!!ruleDraft}
          initial={ruleDraft}
          onClose={() => setRuleDraft(null)}
        />
      )}
    </div>
  );
}
