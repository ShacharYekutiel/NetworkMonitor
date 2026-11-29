import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import type { AwsHint } from '../../api/types';
import { isolateValues } from '../../lib/aws';
import { CheckIcon, XIcon } from '../icons';
import { cx, TAG, TAG_TONE } from '../ui';
import { useAssistantErrorText } from '../assistant/common';

/** One step of an AWS chain Test (`TestStep`; the assistant's steps share the shape). */
export type ChainStep = {
  step: string;
  hop?: 0 | 1 | null;
  ok: boolean;
  detail: string;
  ms: number;
  error_code: string | null;
  hints?: AwsHint[];
};

const HINT_PLACEHOLDERS = Object.fromEntries(
  [
    'trust_anchor_arn',
    'profile_arn',
    'role_arn',
    'cert_cn',
    'issuer_cn',
    'from_arn',
    'base_role_arn',
    'source_identity',
    'region',
    'account',
    'host',
    'service',
  ].map((k) => [k, '?']),
);

/** A hint of the backend hint table (§ 15.1.7) in plain words, with the values to compare. */
export function HintItem({ h }: { h: AwsHint }) {
  const { t } = useTranslation();
  // a value the backend did not know stays a readable "?" instead of "{{x}}"
  const text = t(`aws.hint.${h.code}`, {
    ...HINT_PLACEHOLDERS,
    ...isolateValues(h.values),
    defaultValue: h.text,
  });
  const values = Object.entries(h.values);
  return (
    <li className="space-y-1" data-hint={h.code}>
      <p dir="auto" className="m-0">
        {text}
      </p>
      {values.length > 0 && (
        <dl className="space-y-0.5 text-[11px]" aria-label={t('aws.test.values')}>
          {values.map(([k, v]) => (
            <div key={k} className="flex flex-wrap items-baseline gap-x-2">
              <dt className="font-mono text-ink-muted" dir="ltr">
                {k}
              </dt>
              <dd dir="ltr" className="min-w-0 break-all font-mono" data-value={k}>
                {v}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </li>
  );
}

function stepLabel(t: TFunction, s: ChainStep): string {
  const aws = t(`aws.test.step.${s.step}`, { defaultValue: '' });
  return aws || t(`assistant.test.step.${s.step}`, { defaultValue: s.step });
}

/**
 * The step list of a chain Test: each step with its hop (base / hop), the failing step
 * highlighted with its hints (the exact values to compare) — architecture § 15.1.7.
 */
export function AwsTestSteps({ steps }: { steps: ChainStep[] }) {
  const { t } = useTranslation();
  const errText = useAssistantErrorText();
  return (
    <ol className="m-0 list-none space-y-1.5 p-0" data-testid="test-steps">
      {steps.map((s, i) => (
        <li
          key={`${s.step}-${i}`}
          className={cx(
            'rounded-lg px-3 py-2',
            !s.ok && 'bg-status-down-soft shadow-[inset_0_0_0_1px_var(--status-down)]',
            s.ok && (s.hints?.length ?? 0) > 0 && 'bg-status-warning-soft',
          )}
          data-step={s.step}
          data-ok={s.ok}
          data-hop={s.hop ?? ''}
        >
          <div className="flex flex-wrap items-center gap-1.5">
            {s.ok ? (
              <CheckIcon size={14} className="shrink-0 text-status-up" />
            ) : (
              <XIcon size={14} className="shrink-0 text-status-down" />
            )}
            <span className="text-[13.5px] font-semibold">{stepLabel(t, s)}</span>
            {s.hop !== undefined && s.hop !== null && (
              <span className={cx(TAG, s.hop === 0 ? TAG_TONE.neutral : TAG_TONE.accent)}>
                {t(s.hop === 0 ? 'aws.test.hop0' : 'aws.test.hop1')}
              </span>
            )}
            <span className="num text-ink-subtle">{s.ms} ms</span>
          </div>
          {/* server text is often English: isolated, but aligned to the page's start edge */}
          <p className="m-0 mt-0.5 break-words ps-5 text-ink-muted">
            <bdi dir="auto">
              {s.error_code ? errText({ code: s.error_code, message: s.detail }) : s.detail}
            </bdi>
          </p>
          {s.error_code && s.detail && (
            <p className="m-0 mt-0.5 ps-5">
              <bdi
                dir="ltr"
                className="break-all font-mono text-[11px] text-ink-muted"
                data-testid="test-step-raw"
              >
                {s.detail}
              </bdi>
            </p>
          )}
          {(s.hints?.length ?? 0) > 0 && (
            <div className="mt-2 ps-5" data-testid="test-hints">
              <p className="m-0 font-semibold text-ink">{t('aws.test.hints')}</p>
              <ul className="m-0 mt-1 list-disc space-y-2 ps-4 text-ink">
                {s.hints!.map((h, j) => (
                  <HintItem key={`${h.code}-${j}`} h={h} />
                ))}
              </ul>
            </div>
          )}
        </li>
      ))}
    </ol>
  );
}

/** Test warnings (`TestResult.warnings`), AWS ones first, then the assistant's. */
export function TestWarnings({ warnings }: { warnings: string[] }) {
  const { t } = useTranslation();
  return (
    <>
      {warnings.map((w) => (
        <p key={w} className="m-0 text-status-warning" data-warning={w}>
          {t(`aws.warning.${w}`, {
            defaultValue: t(`assistant.warning.${w}`, { defaultValue: w }),
          })}
        </p>
      ))}
    </>
  );
}
