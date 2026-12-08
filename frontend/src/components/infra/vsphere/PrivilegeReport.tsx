// [infra-S1] The privilege report of a vSphere account (api.md `PrivilegeReport`): its state as a
// badge (colour + glyph + word), the server's text, the privileges beyond read with up to five
// entities each, and whether collection is blocked. Used by the connection test (S1-F5), the bind
// dialog (S1-F2) and the vCenter card (S1-F3). [infra-S2] the same view for an ONTAP account
// (`source="storage"`: the vendor-specific hints in ONTAP words, and the `notes` information line).
import { useTranslation } from 'react-i18next';
import {
  PRIVILEGE_NOTE_NAMES_MAX,
  PRIVILEGE_NOTE_TONE,
  privilegeNoteItemsOf,
} from '../../../api/infraStorage';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatDateTime } from '../../../lib/format';
import { STATUS_SOFT, statusClass } from '../../../lib/status';
import { StatusGlyph } from '../../Status';
import { cx } from '../../ui';

/** An excess entry in the viewer's language (the server's `privilege_l10n`, else the entry as sent). */
export function privilegeText(x: PrivilegeReport['excess'][number], lang: string): string {
  return serverText(x.privilege, x.privilege_l10n, lang);
}

/** The status a privilege state is shown with: read-only is fine, excess a problem, unknown a warning. */
export function privilegeStatus(p: PrivilegeReport): 'up' | 'warning' | 'down' | 'unknown' {
  switch (p.state) {
    case 'read_only':
      return 'up';
    case 'excess':
      return p.blocking ? 'down' : 'warning';
    case 'unknown':
      return 'warning';
    default:
      return 'unknown';
  }
}

export function PrivilegeBadge({ report }: { report: PrivilegeReport }) {
  const ti = useInfraT();
  const st = privilegeStatus(report);
  return (
    <span
      data-testid="vs-priv-state"
      data-state={report.state}
      className={cx(
        'inline-flex h-[22px] items-center gap-1 whitespace-nowrap rounded-full pe-2 ps-1.5 text-xs font-semibold',
        statusClass(st, STATUS_SOFT),
      )}
    >
      <StatusGlyph status={st} />
      {ti(`s1.priv.state.${report.state}`)}
    </span>
  );
}

export function PrivilegeReportView({
  report,
  title = true,
  source = 'vsphere',
  omitNotes = [],
}: {
  report: PrivilegeReport;
  /** show the "Account privileges" heading */
  title?: boolean;
  /** [infra-S2] [infra-S3] [infra-S5] whose account: the vendor-specific hints follow it */
  source?: 'vsphere' | 'storage' | 'winrm' | 'db' | 'exchange';
  /** notes the caller shows itself (the SQL instance card's own skip-rule line) */
  omitNotes?: string[];
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const msg = serverText('', report.message_l10n, i18n.language);
  const hint = (k: 'warnOnly' | 'unknownHint') =>
    ti(
      source === 'storage'
        ? `s2.priv.${k}`
        : source === 'winrm'
          ? `s3.priv.${k}`
          : source === 'db'
            ? `s5.priv.${k}`
            : source === 'exchange'
              ? `s6.priv.${k}`
              : `s1.priv.${k}`,
    );
  const notes = privilegeNoteItemsOf(report).filter((x) => !omitNotes.includes(x.note));
  const missing = (((report as { notes?: unknown }).notes as unknown[] | undefined) ?? [])
    .filter((x): x is string => typeof x === 'string' && x.startsWith('missing: '))
    .map((x) => x.slice('missing: '.length));
  return (
    <section className="grid gap-2" data-testid="vs-priv">
      <div className="flex flex-wrap items-center gap-2">
        {title && <h3 className="m-0 text-sm font-semibold">{ti('s1.priv.title')}</h3>}
        <PrivilegeBadge report={report} />
        {report.checked_at && (
          <span className="text-xs text-ink-subtle">
            {ti('s1.priv.checked', { time: formatDateTime(report.checked_at) })}
          </span>
        )}
      </div>
      {msg && <p className="m-0 text-[13.5px] text-ink">{msg}</p>}
      {report.state === 'excess' && (
        <p
          className={cx('m-0 text-[13px]', report.blocking ? 'text-status-down' : 'text-ink-muted')}
          data-testid="vs-priv-blocking"
          data-blocking={report.blocking}
        >
          {report.blocking ? ti('s1.priv.blocking') : hint('warnOnly')}
        </p>
      )}
      {report.state === 'unknown' && (
        <p className="m-0 text-[13px] text-ink-muted">{hint('unknownHint')}</p>
      )}
      {report.excess.length > 0 && (
        <div className="grid gap-1">
          <span className="text-xs font-medium text-ink-muted">{ti('s1.priv.excessList')}</span>
          <ul
            className="m-0 grid max-h-64 list-none gap-1 overflow-y-auto rounded-lg bg-chip p-2 text-[13px]"
            data-testid="vs-priv-excess"
          >
            {report.excess.map((x) => (
              <li key={x.privilege} data-testid="vs-priv-item" className="min-w-0">
                {x.privilege_l10n ? (
                  <bdi dir="auto" className="break-words">
                    {privilegeText(x, i18n.language)}
                  </bdi>
                ) : (
                  <code dir="ltr" className="break-all font-mono text-[12.5px]">
                    {x.privilege}
                  </code>
                )}
                {x.entities.length > 0 && (
                  <span className="text-ink-muted">
                    {' '}
                    {ti('s1.priv.entities', { list: x.entities.join(', ') })}
                    {x.more > 0 && <> {ti('s1.priv.more', { count: x.more })}</>}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      {/* a note never blocks: information (its title says so), or a warning when the check could
          not see part of the rights (PRIVILEGE_NOTE_TONE); a note's data (database names) shown as
          the excess entities are: the first five, then a count */}
      {notes.map(({ note: n, values }) => {
        const tone = PRIVILEGE_NOTE_TONE[n];
        const count = n === 'databases_skipped' ? (values[0] ?? '') : null;
        const names = count === null ? values : [];
        const more = names.length - PRIVILEGE_NOTE_NAMES_MAX;
        return (
          <div
            key={n}
            role="note"
            className={cx(
              'grid gap-1 rounded-lg border px-3 py-2 text-[13px]',
              tone === 'warning' ? 'border-status-warning bg-status-warning-soft' : 'border-line',
            )}
            data-testid="priv-note"
            data-note={n}
            data-tone={tone}
          >
            <span
              className={cx(
                'inline-flex items-center gap-1 font-medium',
                tone === 'warning' && 'text-status-warning',
              )}
            >
              {tone === 'warning' && <StatusGlyph status="warning" />}
              {ti(`s2.priv.note.${n}.title`)}
            </span>
            <span className="text-ink-muted">
              {ti(`s2.priv.note.${n}.body`, { n: count ?? '' })}
            </span>
            {names.length > 0 && (
              <span className="text-ink-muted" data-testid="priv-note-data">
                {ti('s2.priv.noteData', {
                  list: names.slice(0, PRIVILEGE_NOTE_NAMES_MAX).join(', '),
                })}
                {more > 0 && <> {ti('s1.priv.more', { count: more })}</>}
              </span>
            )}
          </div>
        );
      })}
      {/* [infra-S6] approved commands the account cannot run (`missing: <cmdlet>`): never blocking */}
      {missing.length > 0 && (
        <div
          className="grid gap-1 rounded-lg border border-line px-3 py-2 text-[13px]"
          data-testid="priv-missing"
        >
          <span className="font-medium">{ti('s6.priv.missing')}</span>
          <span className="text-ink-muted">
            {missing.map((m, i) => (
              <span key={m}>
                {i > 0 && ', '}
                <code dir="ltr" className="font-mono text-[12.5px]">
                  {m}
                </code>
              </span>
            ))}
          </span>
        </div>
      )}
    </section>
  );
}
