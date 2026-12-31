// [dash-D1] `status_list` widget: rows of sensors / devices / groups, problems first (the server's
// order), with the message and the time in state (api.md § Batch data `status_list`).
import type { DashWidget, StatusListPayload, WidgetResult } from '../../../api/dashboards';
import { useInfraT } from '../../../i18n/infra';
import { useLocalizeMessage } from '../../../hooks/localize';
import { useNow } from '../../home/blocks/shared';
import { ItemLink, SelectorNote, Since, StatusDot, itemHref } from './common';

export function StatusListWidget({
  widget,
  data,
  result,
  kiosk,
}: {
  widget: DashWidget;
  data: StatusListPayload;
  result: WidgetResult;
  kiosk?: boolean;
}) {
  const ti = useInfraT();
  const now = useNow(1000);
  const localize = useLocalizeMessage();
  // [dash-D1] 2026-12-03: a problems-only list with nothing wrong says so clearly
  if (!data.rows.length && widget.options.show === 'problems')
    return (
      <div
        data-testid="status-list-no-problems"
        role="status"
        className="flex h-full min-h-[48px] items-center gap-3 rounded-lg bg-status-up-soft px-3 py-2.5"
      >
        <span
          aria-hidden="true"
          className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-status-up text-[15px] font-bold text-surface"
        >
          ✓
        </span>
        <span className="grid min-w-0">
          <span className="text-[14.5px] font-semibold text-ink">{ti('dash.w.noProblems')}</span>
          <span className="text-[13px] text-ink-muted">{ti('dash.w.noProblemsHint')}</span>
        </span>
      </div>
    );
  if (!data.rows.length)
    return <p className="m-0 text-sm text-ink-muted">{ti('dash.w.allGood')}</p>;
  return (
    <div data-testid="status-list">
      <ul className="m-0 list-none p-0 [&>li+li]:border-t [&>li+li]:border-line">
        {data.rows.map((r) => (
          <li key={r.id} data-testid="list-row" className="flex items-center gap-3 py-2">
            <StatusDot status={r.status} />
            <span className="grid min-w-0 flex-1">
              <span className="flex min-w-0 items-baseline gap-1.5 text-[14.5px]">
                {r.device_name && data.of === 'sensors' && (
                  <>
                    <ItemLink
                      to={`/devices/${r.device_id}`}
                      kiosk={kiosk}
                      className="truncate font-medium"
                    >
                      <bdi>{r.device_name}</bdi>
                    </ItemLink>
                    <span className="text-ink-subtle">·</span>
                  </>
                )}
                <ItemLink to={itemHref(data.of, r.id)} kiosk={kiosk} className="truncate">
                  <bdi>{r.name}</bdi>
                </ItemLink>
                {/* the acknowledged mark (kept current by `sensor.ack`, IT-X5) */}
                {r.acknowledged && (
                  <span data-testid="list-ack" className="shrink-0 text-[12px] text-ink-muted">
                    · {ti('dash.w.acknowledged')}
                  </span>
                )}
              </span>
              {r.message && (
                <span dir="auto" className="truncate text-[13px] text-ink-muted">
                  {localize(r.message, null, r.message_code)}
                </span>
              )}
            </span>
            <Since iso={r.since} now={now} />
          </li>
        ))}
      </ul>
      <SelectorNote result={result} shown={data.rows.length} total={data.total} />
    </div>
  );
}
