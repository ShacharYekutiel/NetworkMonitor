// [infra-F0] F0-F1: the dry-run preview in plain words: what was checked on the device (each check by
// a readable name, the query id as secondary text, its result and — when refused — the right to grant),
// what will be monitored (per item set: how many were found, how many get a sensor, and why the others
// do not), the sensors it creates and the tables it adds to the device page.
import { useTranslation } from 'react-i18next';
import type {
  BindingPreview,
  PreviewSet,
  QueryStatus,
  ServiceTemplateDetail,
} from '../../../api/infra';
import { serverText, useInfraT } from '../../../i18n/infra';
import { otherWarningsL10n } from '../credentials/KerberosHint';
import { l10n } from '../../dash/widgetUtil';
import { cx, Notice } from '../../ui';
import { VersionBadge } from './VersionBadge';
import { SupportText } from './SupportText';
import { Link } from 'react-router';
import { useAuth } from '../../../hooks/auth';
import { limitAnchor } from '../settings/InfraLimits';

/** Names for what the preview lists: query `name` (optional; the id otherwise), set `name` (in the
 * preview itself), view `title` (data-model § "Human-facing texts", 9d279d5). */
export function templateNames(t: ServiceTemplateDetail | undefined, lang: string) {
  const queryName = (id: string): string | null => {
    const q = t?.queries?.find((x) => x.id === id);
    return q?.name ? l10n(q.name, lang) || null : null;
  };
  const viewName = (id: string): string => {
    const v = t?.views?.find((x) => x.id === id);
    return v ? l10n(v.title, lang) || id : id;
  };
  const setName = (s: PreviewSet): string =>
    l10n(s.name, lang) || l10n(t?.instance_sets?.find((x) => x.id === s.set)?.name, lang) || s.set;
  return { queryName, viewName, setName };
}

const STATUS_TONE: Record<QueryStatus, string> = {
  ok: 'text-status-up',
  denied: 'text-status-down',
  not_present: 'text-status-warning',
  unsupported_version: 'text-status-warning',
  timeout: 'text-status-down',
  error: 'text-status-down',
};

export function BindPreview({
  p,
  tpl,
}: {
  p: BindingPreview;
  tpl: ServiceTemplateDetail | undefined;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const lang = i18n.language;
  const names = templateNames(tpl, lang);
  const working = p.queries.filter((q) => q.status === 'ok').length;
  const list = (xs: string[]) => xs.join(', ');
  // [win-preview] each note in the reader's language (warnings_l10n), else the English line
  const notes = otherWarningsL10n(p.warnings, p.warnings_l10n);
  return (
    <div className="grid gap-4 text-[14px]" data-testid="bind-preview">
      <p className="m-0 flex flex-wrap items-center gap-2">
        {p.detected_version ? (
          <>
            {ti('f0.bind.detected')}{' '}
            <bdi dir="ltr" className="font-medium">
              {p.detected_version}
            </bdi>
          </>
        ) : (
          ti('f0.bind.noVersion')
        )}
        <VersionBadge status={p.version_status} phase={p.support?.phase} />
        <SupportText support={p.support} />
      </p>

      <section>
        <h3 className="m-0 mb-1 text-[13px] font-semibold text-ink-muted">
          {ti('f0.bind.checks', { count: p.queries.length, ok: working })}
        </h3>
        <ul className="m-0 grid list-none gap-1.5 p-0">
          {p.queries.map((q) => {
            const name = names.queryName(q.id);
            return (
              <li
                key={q.id}
                className="grid gap-0.5"
                data-testid="preview-query"
                data-status={q.status}
              >
                <span className="flex flex-wrap items-baseline gap-x-2">
                  <span className="font-medium">
                    {name ? <bdi dir="auto">{name}</bdi> : <bdi dir="ltr">{q.id}</bdi>}
                  </span>
                  {name && (
                    <code dir="ltr" className="text-[12px] text-ink-subtle">
                      {q.id}
                    </code>
                  )}
                  <span className={cx('font-medium', STATUS_TONE[q.status])}>
                    {ti(`f0.health.${q.status}`)}
                  </span>
                  {q.status === 'ok' && (
                    <span className="text-ink-muted">{ti('f0.bind.rows', { count: q.rows })}</span>
                  )}
                </span>
                {q.status !== 'ok' && (
                  <span className="text-[13px] text-ink-muted" data-testid="preview-query-why">
                    {ti(`f0.bind.why.${q.status}`)}
                    {q.message && (
                      <>
                        {' '}
                        (<bdi dir="auto">{serverText(q.message, q.message_l10n, lang)}</bdi>)
                      </>
                    )}
                  </span>
                )}
                {q.right_to_grant && (
                  <span className="text-[13px]" data-testid="preview-grant">
                    {ti('f0.bind.grant', { right: '' })}
                    {/* IT-X8: an l10n text (a plain string before it lands) */}
                    <bdi dir="auto" className="font-medium">
                      {l10n(q.right_to_grant, lang)}
                    </bdi>
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      </section>

      {(p.sensors.length > 0 || p.sets.length > 0) && (
        <section>
          <h3 className="m-0 mb-1 text-[13px] font-semibold text-ink-muted">
            {ti('f0.bind.monitors')}
          </h3>
          <ul className="m-0 grid list-none gap-2 p-0">
            {p.sensors.length > 0 && (
              <li data-testid="preview-sensors">
                {ti('f0.bind.deviceSensors', { count: p.sensors.length })}:{' '}
                <bdi dir="auto">{list(p.sensors.map((x) => x.name))}</bdi>
              </li>
            )}
            {p.sets.map((s) => {
              const yes = s.sample.filter((x) => x.will_monitor).map((x) => x.label);
              const no = s.sample.filter((x) => !x.will_monitor).map((x) => x.label);
              // the sample holds ≤ 20 instances (api.md `PreviewSet.sample`): say how many more
              // (owner's 9.12.1P5 round, finding 6: 17 of 22 volumes were named, nothing more said);
              // the unmonitored names may include capped ones: never more than the line's count
              const moreYes = Math.max(0, s.with_sensor - yes.length);
              const moreNo = Math.max(0, s.rows_only - no.length);
              const drops = [
                s.dropped.excluded > 0 && ti('f0.bind.dropExcluded', { count: s.dropped.excluded }),
                s.dropped.missing_key > 0 &&
                  ti('f0.bind.dropMissing', { count: s.dropped.missing_key }),
                s.dropped.duplicate_key > 0 &&
                  ti('f0.bind.dropDuplicate', { count: s.dropped.duplicate_key }),
              ].filter(Boolean);
              const monitored =
                s.instances === 0
                  ? null
                  : s.with_sensor === s.instances
                    ? ti('f0.bind.eachSensor')
                    : s.with_sensor === 0
                      ? ti('f0.bind.noSensor')
                      : ti('f0.bind.someSensor', { count: s.with_sensor });
              return (
                <li key={s.set} className="grid gap-0.5" data-testid="preview-set" data-set={s.set}>
                  <span data-testid="preview-set-head">
                    <b dir="auto">{names.setName(s)}</b>
                    {': '}
                    {s.rows === 0 ? (
                      ti('f0.bind.nothingFound')
                    ) : s.rows === s.instances ? (
                      ti('f0.bind.items', { count: s.instances })
                    ) : (
                      <>
                        {ti('f0.bind.rows', { count: s.rows })} →{' '}
                        {ti('f0.bind.items', { count: s.instances })}
                        {': '}
                        {drops.join('; ')}
                      </>
                    )}
                    {monitored && <> — {monitored}</>}
                    {yes.length > 0 && s.with_sensor > 0 && (
                      <span className="text-ink-muted">
                        {' '}
                        (<bdi dir="auto">{list(yes)}</bdi>
                        <More n={moreYes} testId="preview-more-sensor" />)
                      </span>
                    )}
                  </span>
                  {s.rows_only > 0 && (
                    <span className="text-[13px] text-ink-muted" data-testid="preview-rows-only">
                      {ti('f0.bind.rowsOnly', { count: s.rows_only })}
                      {no.length > 0 && (
                        <>
                          {' '}
                          (<bdi dir="auto">{list(no)}</bdi>
                          <More n={moreNo} testId="preview-more-rows" />)
                        </>
                      )}
                    </span>
                  )}
                  {s.capped > 0 && (
                    <span className="text-[13px] text-status-warning" data-testid="preview-capped">
                      {ti('f0.bind.capped', { count: s.capped, max: s.max })}
                      {s.max_clamped_from !== null && (
                        <> {ti('f0.bind.clamped', { from: s.max_clamped_from, max: s.max })}</>
                      )}
                      {/* [infra-S5] the setting the max follows (item 20), linked */}
                      {s.max_setting && (
                        <>
                          {' '}
                          <MaxSettingLink setting={s.max_setting} />
                        </>
                      )}
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {p.views.length > 0 && (
        <p className="m-0">
          {ti('f0.bind.tables')}: <bdi dir="auto">{list(p.views.map(names.viewName))}</bdi>
        </p>
      )}
      {/* [infra-S3] the Kerberos short-name code is said by the bind dialog in the reader's language */}
      {notes.length > 0 && (
        <Notice tone="warning">
          <b>{ti('f0.bind.warnings')}</b>
          <ul className="m-0 ps-5">
            {notes.map((w, i) => (
              <li key={i} data-testid="preview-warning">
                <bdi dir="auto">{serverText(w.text, w.l10n, lang)}</bdi>
              </li>
            ))}
          </ul>
        </Notice>
      )}
    </div>
  );
}

/** ", and N more" after a sampled name list (nothing when the list is complete). */
function More({ n, testId }: { n: number; testId: string }) {
  const ti = useInfraT();
  if (n <= 0) return null;
  return (
    <span data-testid={testId} data-count={n}>
      , {ti('f0.bind.andMore', { count: n })}
    </span>
  );
}

/** [infra-S5] "Raise: <setting>" — the setting a preview set's max follows (`max_setting`). */
function MaxSettingLink({ setting }: { setting: string }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const name = ti(`limits.name.${setting}`, { defaultValue: setting });
  return (
    <span className="text-ink-muted" data-testid="preview-max-setting">
      {ti('s5.cap.raise')}{' '}
      {isAdmin ? (
        <Link
          to={`/settings?tab=features#${limitAnchor(setting)}`}
          className="text-accent-ink underline underline-offset-2"
        >
          {name}
        </Link>
      ) : (
        <span className="font-medium">{name}</span>
      )}
    </span>
  );
}
