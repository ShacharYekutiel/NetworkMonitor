// [infra-S7] The member-confirm editor shared by the Exchange organisation (S6, extracted from
// ExchangeBindBlock) and the SharePoint farm (S7): one row per server with what happens to it — link
// to the device found, create a device, or skip; an ambiguous match is skipped and lists its
// candidates, one of which can be chosen to link — plus the template's own per-server bind choices,
// and the counts. The caller gives the row details, the bind choices and what an action change
// resets; the generic texts are the S6 ones (`s6.bind.*`). A server that matches no device is
// proposed "skip" (owner decision): such a row says it is not added unless "create" is chosen.
import type { ReactNode } from 'react';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { Select } from '../../ui';

export type MemberAction = 'link' | 'create' | 'skip';
export type MemberRowBase = {
  name: string;
  device_id: number | null;
  action: MemberAction;
  candidates: { device_id: number; name: string }[];
};
export type MemberChoiceBase = { action: MemberAction; device_id: number | null };

/** A link needs a device: an ambiguous row chosen as "link" needs a candidate picked. */
export function membersInvalid<M extends MemberChoiceBase>(
  rows: MemberRowBase[] | null | undefined,
  c: Record<string, M>,
): boolean {
  return !!rows && rows.some((s) => c[s.name]?.action === 'link' && c[s.name]?.device_id == null);
}

export function MembersEditor<R extends MemberRowBase, M extends MemberChoiceBase>({
  rows,
  value,
  initial,
  onChange,
  onAction,
  details,
  binds,
  title,
  hint,
  testPrefix,
  warning,
}: {
  rows: R[];
  value: Record<string, M>;
  /** the proposal's choice per server (used until the user changes a row) */
  initial: Record<string, M>;
  onChange: (c: Record<string, M>) => void;
  /** the row's choice after its action changed (the device and the binds follow the action) */
  onAction: (row: R, m: M, action: MemberAction, deviceId: number | null) => M;
  /** what is shown beside the server's name */
  details: (row: R) => ReactNode;
  /** the per-server bind choices (shown unless skipped) */
  binds: (row: R, m: M, set: (m: M) => void) => ReactNode;
  title: ReactNode;
  hint: ReactNode;
  /** test ids: `<p>-servers`, `<p>-server`, `<p>-action`, `<p>-candidate`, `<p>-ambiguous`,
   * `<p>-skipped`, `<p>-counts` */
  testPrefix: string;
  /** the server's own reason the match was not linked (replaces the generic ambiguous text) */
  warning?: (row: R) => string;
}) {
  const ti = useInfraT();
  const counts = { link: 0, create: 0, skip: 0 };
  for (const s of rows) counts[(value[s.name] ?? initial[s.name]).action]++;
  return (
    <section className="grid gap-2" data-testid={`${testPrefix}-servers`}>
      <h3 className="m-0 text-[15px] font-semibold">{title}</h3>
      <p className="m-0 text-[13px] text-ink-muted">{hint}</p>
      <p className="m-0 text-[13px]" data-testid={`${testPrefix}-counts`}>
        {ti('s6.bind.counts', {
          link: formatNumber(counts.link, 0),
          create: formatNumber(counts.create, 0),
          skip: formatNumber(counts.skip, 0),
        })}
      </p>
      <ul className="m-0 grid list-none gap-2 p-0">
        {rows.map((s) => {
          const m = value[s.name] ?? initial[s.name];
          const set = (x: M) => onChange({ ...initial, ...value, [s.name]: x });
          const ambiguous = s.candidates.length > 0;
          const why = warning?.(s) ?? '';
          const linkable = s.device_id !== null || ambiguous;
          return (
            <li
              key={s.name}
              className="grid min-w-0 gap-1.5 rounded-lg border border-line p-3 text-[13.5px]"
              data-testid={`${testPrefix}-server`}
              data-server={s.name}
              data-action={m.action}
            >
              <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                {details(s)}
              </div>
              {(ambiguous || why) && (
                <p
                  className="m-0 text-xs text-status-warning"
                  data-testid={`${testPrefix}-ambiguous`}
                >
                  {why || ti('s6.bind.ambiguous')}
                </p>
              )}
              {m.action === 'skip' && !linkable && !why && (
                <p className="m-0 text-xs text-ink-muted" data-testid={`${testPrefix}-skipped`}>
                  {ti('s6.bind.skippedUnmatched')}
                </p>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <Select
                  value={m.action}
                  onChange={(e) => {
                    const action = e.target.value as MemberAction;
                    set(
                      onAction(
                        s,
                        m,
                        action,
                        action === 'link' ? (ambiguous ? null : s.device_id) : null,
                      ),
                    );
                  }}
                  aria-label={ti('s6.bind.actionFor', { name: s.name })}
                  className="max-w-[16rem]"
                  data-testid={`${testPrefix}-action`}
                >
                  {linkable && <option value="link">{ti('s6.bind.action.link')}</option>}
                  <option value="create">{ti('s6.bind.action.create')}</option>
                  <option value="skip">{ti('s6.bind.action.skip')}</option>
                </Select>
                {m.action === 'link' && ambiguous && (
                  <Select
                    value={m.device_id ?? ''}
                    onChange={(e) =>
                      set({ ...m, device_id: e.target.value ? Number(e.target.value) : null })
                    }
                    aria-label={ti('s6.bind.candidate')}
                    className="max-w-[16rem]"
                    data-testid={`${testPrefix}-candidate`}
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
                <div className="flex flex-wrap gap-x-4 gap-y-1">{binds(s, m, set)}</div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
