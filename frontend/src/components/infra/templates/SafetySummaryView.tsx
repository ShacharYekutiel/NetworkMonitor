// [infra-F0] F0-F2: the safety summary of a schema-2 template (api.md § [infra-F0] SafetySummary),
// shown on the template card and in the import dialog before anything is saved: the query kinds with
// their safety class (R1 / R2 / X), the hosts it contacts (only the bound device), what it reads,
// shipped commands used by reference, user SQL, the features it needs and the warnings.
import { isRetiredInfraFeature, type SafetyClass, type SafetySummary } from '../../../api/infra';
import { useInfraT } from '../../../i18n/infra';
import { cx, TAG, TAG_TONE } from '../../ui';

const CLASS_TONE: Record<SafetyClass, string> = {
  R1: TAG_TONE.neutral,
  R2: TAG_TONE.warning,
  X: TAG_TONE.down,
};

export function SafetyClassBadge({ cls }: { cls: SafetyClass }) {
  const ti = useInfraT();
  return (
    <span
      data-testid="safety-class"
      data-class={cls}
      className={cx(TAG, CLASS_TONE[cls] ?? TAG_TONE.neutral)}
    >
      {ti(`f0.tpl.safety.class.${cls}`)}
    </span>
  );
}

export function SafetySummaryView({ s }: { s: SafetySummary }) {
  const ti = useInfraT();
  const feature = (f: string) => ti(`features.name.${f}`);
  return (
    <div className="grid gap-3 text-[13.5px]" data-testid="safety-summary">
      {s.overrides_builtin && (
        <p className="m-0 font-medium text-status-warning" data-testid="safety-overrides">
          {ti('f0.tpl.safety.overrides')}
        </p>
      )}
      <section>
        <h4 className="m-0 mb-1 text-[12.5px] font-semibold text-ink-muted">
          {ti('f0.tpl.safety.kinds')}
        </h4>
        <ul className="m-0 grid list-none gap-1 p-0">
          {s.kinds.map((k) => (
            <li
              key={k.kind}
              className="flex flex-wrap items-center gap-2"
              data-testid="safety-kind"
            >
              <code dir="ltr">{k.kind}</code>
              <SafetyClassBadge cls={k.safety_class} />
              <span className="text-ink-muted">
                {ti('f0.tpl.safety.queries', { count: k.queries })}
              </span>
            </li>
          ))}
        </ul>
      </section>
      <p className="m-0" data-testid="safety-hosts">
        {ti('f0.tpl.safety.hosts')}
      </p>
      {s.reads.length > 0 && (
        <section>
          <h4 className="m-0 mb-1 text-[12.5px] font-semibold text-ink-muted">
            {ti('f0.tpl.safety.reads')}
          </h4>
          <ul className="m-0 grid list-none gap-1 p-0">
            {s.reads.map((r, i) => (
              <li key={i} className="min-w-0 break-words" data-testid="safety-read">
                <bdi dir="ltr" className="font-medium">
                  {r.query_id}
                </bdi>
                {': '}
                <bdi dir="ltr" className="text-ink-muted">
                  {r.what}
                </bdi>
              </li>
            ))}
          </ul>
        </section>
      )}
      {s.by_reference.length > 0 && (
        <p className="m-0" data-testid="safety-byref">
          {ti('f0.tpl.safety.byRef')}: <bdi dir="ltr">{s.by_reference.join(', ')}</bdi>
        </p>
      )}
      {s.user_sql > 0 && (
        <p className="m-0 text-status-warning" data-testid="safety-usersql">
          {ti('f0.tpl.safety.userSql', { count: s.user_sql })}
        </p>
      )}
      {/* [1.11 stage D] the removed area switches are not "needed" any more */}
      {s.features_required.some((f) => !!f && !isRetiredInfraFeature(f)) && (
        <p className="m-0">
          {ti('f0.tpl.safety.features')}:{' '}
          {s.features_required
            .filter((f) => !!f && !isRetiredInfraFeature(f))
            .map(feature)
            .join(', ')}
        </p>
      )}
      {s.warnings.length > 0 && (
        <section data-testid="safety-warnings">
          <h4 className="m-0 mb-1 text-[12.5px] font-semibold text-ink-muted">
            {ti('f0.tpl.safety.warnings')}
          </h4>
          <ul className="m-0 ps-5">
            {s.warnings.map((w, i) => (
              <li key={i}>
                <bdi dir="auto">{w}</bdi>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
