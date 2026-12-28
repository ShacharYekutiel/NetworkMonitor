// A hint of a backend hint table in plain words, with the values to compare: the AWS hints
// (§ 15.1.7, aws.hint / awsFlow.hint / awsInventory.hint) and [1.10.0] the vendor-neutral
// connection-failure hints (netcause.hint). Moved out of aws/AwsTestSteps.tsx so that the shared
// `NetCause` (used by `ErrorBox`) imports no component module back (no import cycle with ui).
import { useTranslation } from 'react-i18next';
import type { AwsHint } from '../api/types';
import { isolateValues } from '../lib/aws';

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
    // [1.10.0] flow-log hints (awsFlow.hint.*)
    'bucket',
    'prefix',
    'bucket_owner',
    'bucket_region',
    'key_arn',
    'log_group',
    'stream_prefix',
    'lookback_h',
    'fields',
    // [1.10] inventory hints (awsInventory.hint.*)
    'got',
    'regions',
    'action',
    'aws_code',
    // [1.10.0] the other flow-log Test hint values (aws/flowlogs/testsrc.py HINTS)
    'key',
    'log_group_arn',
    'missing',
    'want',
    'skew_s',
    'limit_s',
    'newest',
  ].map((k) => [k, '?']),
);

/** [1.10.0] Every value key a backend hint may carry (`values`); each has a label in
 * `aws.test.valueLabel.<key>` (en + he). Checked against the backend tables by
 * backend/tests/test_hint_value_labels.py. */
export const HINT_VALUE_KEYS = [...Object.keys(HINT_PLACEHOLDERS), 'port'] as const;

/** A hint of the backend hint table (§ 15.1.7) in plain words, with the values to compare. */
export function HintItem({ h }: { h: AwsHint }) {
  const { t } = useTranslation();
  // a value the backend did not know stays a readable "?" instead of "{{x}}"
  // [1.10.0] the flow-log hints have their own namespace (awsFlow.hint.<code>), [1.10] the
  // inventory's too (awsInventory.hint.<code>)
  // [1.10.0] owner item 3: the vendor-neutral connection hints too (netcause.hint.<code>)
  const keys = [
    `aws.hint.${h.code}`,
    `awsFlow.hint.${h.code}`,
    `awsInventory.hint.${h.code}`,
    `netcause.hint.${h.code}`,
  ];
  const text = t(keys, {
    ...HINT_PLACEHOLDERS,
    ...isolateValues(h.values),
    defaultValue: h.text,
  });
  const values = Object.entries(h.values);
  return (
    <li className="space-y-1" data-hint={h.code}>
      <p dir="auto">{text}</p>
      {values.length > 0 && (
        <dl className="space-y-0.5 text-[11px]" aria-label={t('aws.test.values')}>
          {values.map(([k, v]) => (
            <div key={k} className="flex flex-wrap items-baseline gap-x-2">
              {/* [1.10.0] the value's name in the reader's language (aws.test.valueLabel.<key>);
                  a key without a label shows its value alone, never the raw key */}
              <dt className="text-ink-muted" dir="auto" data-label={k}>
                {t(`aws.test.valueLabel.${k}`, { defaultValue: '' })}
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
