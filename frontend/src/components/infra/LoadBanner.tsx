// [infra-F0] F0-F3: the monitoring-load banner for admins (data-model § [infra-F0] Lag measurement,
// visible degradation): shown while the load is `degraded` / `overloaded` or results failed to be
// written, naming the slowest sensors with their delay and the stretched intervals. Read from
// `GET /api/infra/load` (every 60 s, and at once on an `infra.load` frame). Nothing is shown to
// viewers, while every infra area is OFF, or when the server has no such endpoint.
import { useState } from 'react';
import { Link } from 'react-router';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { f0Api, qkF0, type InfraLoad } from '../../api/infra';
import type { WsMessage } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { useInfraAreasOn } from '../../hooks/infraFeatures';
import { useLiveMessages } from '../../hooks/live';
import { useInfraT } from '../../i18n/infra';
import { formatNumber } from '../../lib/format';
import { StatusGlyph } from '../Status';
import { cx } from '../ui';

// a WebSocket type, not a string key (template literal: the i18n key scan skips it)
const INFRA_LOAD = `infra.load` as WsMessage['type'];

/** [1.10.0] ש7: network checks that do not finish, and check results not saved recently. */
function pollTrouble(l: InfraLoad): { stuck: number; notSaved: number } {
  return {
    stuck: l.stuck_runs?.length ?? 0,
    notSaved: l.poll_write_timeouts?.recent ?? 0,
  };
}

/** Whether the banner shows: degraded / overloaded, or write failures (never silently ignored). */
export function loadBannerShown(l: InfraLoad | undefined): boolean {
  if (!l) return false;
  const p = pollTrouble(l);
  return l.state !== 'ok' || l.write_failures > 0 || p.stuck > 0 || p.notSaved > 0;
}

export function LoadBanner() {
  const { isAdmin } = useAuth();
  const on = useInfraAreasOn();
  const enabled = isAdmin && on;
  const ti = useInfraT();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const q = useQuery({
    queryKey: qkF0.load,
    queryFn: f0Api.load,
    enabled,
    refetchInterval: 60_000,
    retry: false,
  });
  useLiveMessages([INFRA_LOAD], () => {
    if (enabled) void qc.invalidateQueries({ queryKey: qkF0.load });
  });
  const l = q.data;
  if (!enabled || !loadBannerShown(l) || !l) return null;
  const hot = l.state === 'overloaded';
  const top = l.slowest.slice(0, 10);
  const poll = pollTrouble(l);
  const stuckRuns = l.stuck_runs ?? [];
  const listed = top.length + stuckRuns.length;
  const s = (n: number) => formatNumber(n, n < 10 ? 1 : 0);
  return (
    <div
      role="status"
      data-testid="load-banner"
      data-state={l.state}
      className={cx(
        'mx-auto mt-2 max-w-page rounded-lg px-4 py-3 text-[14px] text-ink',
        hot ? 'bg-status-down-soft' : 'bg-status-warning-soft',
      )}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className={cx('inline-flex', hot ? 'text-status-down' : 'text-status-warning')}>
          <StatusGlyph status={hot ? 'down' : 'warning'} size={14} />
        </span>
        <span className="font-semibold">
          {l.state !== 'ok'
            ? ti(`f0.load.${l.state}`)
            : l.write_failures > 0 || poll.notSaved > 0
              ? ti('f0.load.writeOnly')
              : ti('f0.load.stuckOnly')}
        </span>
        <span>{ti('f0.load.p95', { s: s(l.lag_p95_s) })}</span>
        {l.stretched_sensors > 0 && (
          <span>· {ti('f0.load.stretched', { count: l.stretched_sensors })}</span>
        )}
        {l.write_failures > 0 && (
          <span className="text-status-down">
            · {ti('f0.load.writeFailures', { count: l.write_failures })}
          </span>
        )}
        {poll.stuck > 0 && (
          <span className="text-status-warning" data-testid="load-banner-stuck">
            · {ti('f0.load.stuckRuns', { count: poll.stuck })}
          </span>
        )}
        {poll.notSaved > 0 && (
          <span className="text-status-down" data-testid="load-banner-not-saved">
            · {ti('f0.load.notSaved', { count: poll.notSaved })}
          </span>
        )}
        {listed > 0 && (
          <button
            type="button"
            className="ms-auto text-[13px] font-medium text-accent-ink hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus"
            aria-expanded={open}
            aria-controls={[
              stuckRuns.length > 0 ? 'load-banner-stuck' : '',
              top.length > 0 ? 'load-banner-slowest' : '',
            ]
              .filter(Boolean)
              .join(' ')}
            onClick={() => setOpen((v) => !v)}
          >
            {open
              ? ti('f0.load.hide')
              : top.length > 0
                ? ti('f0.load.show', { count: top.length })
                : ti('f0.load.showStuck', { count: stuckRuns.length })}
          </button>
        )}
      </div>
      {open && stuckRuns.length > 0 && (
        <ol
          id="load-banner-stuck"
          className="m-0 mt-2 grid list-none gap-1 p-0 text-[13px]"
          data-testid="load-banner-stuck-list"
        >
          {stuckRuns.map((x) => (
            <li key={x.sensor_id} className="flex min-w-0 items-baseline gap-2">
              <Link
                to={`/sensors/${x.sensor_id}`}
                className="min-w-0 truncate text-ink hover:underline"
              >
                <bdi>{x.name}</bdi> · <bdi className="text-ink-muted">{x.device_name}</bdi>
              </Link>
              <span className="num ms-auto shrink-0">
                {ti('f0.load.running', { s: s(x.running_s), limit: s(x.limit_s) })}
              </span>
            </li>
          ))}
        </ol>
      )}
      {open && top.length > 0 && (
        <ol id="load-banner-slowest" className="m-0 mt-2 grid list-none gap-1 p-0 text-[13px]">
          {top.map((x) => (
            <li key={x.sensor_id} className="flex min-w-0 items-baseline gap-2">
              <Link
                to={`/sensors/${x.sensor_id}`}
                className="min-w-0 truncate text-ink hover:underline"
              >
                <bdi>{x.name}</bdi> · <bdi className="text-ink-muted">{x.device_name}</bdi>
              </Link>
              <span className="num ms-auto shrink-0">{ti('f0.load.lag', { s: s(x.lag_s) })}</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
