// [1.10.0] VPC Flow Logs: every enum-driven key exists in he and en, and the labels the design
// names (architecture § 15.2.15) are exact.
import { describe, expect, it } from 'vitest';
import en from './locales/en.json';
import he from './locales/he.json';
import {
  CLOUD_ACTIONS,
  CLOUD_BREAKDOWNS,
  CLOUD_GROUPS,
  FILTER_ERROR_CODES,
  FILTER_FIELDS,
  FLOWLOG_COUNTERS,
} from '../api/types';
import { allFlowLogLimits, SOURCE_LIMIT_KEYS } from '../lib/flowLogs';

type Tree = { [k: string]: string | Tree };
function lookup(obj: Tree, key: string): string | undefined {
  let cur: string | Tree | undefined = obj;
  for (const part of key.split('.')) {
    if (!cur || typeof cur === 'string') return undefined;
    cur = cur[part];
  }
  return typeof cur === 'string' ? cur : undefined;
}

const HINTS = [
  'describe_flow_logs_optional',
  's3_list_permission',
  's3_bucket_policy',
  's3_expected_owner',
  's3_bucket_region',
  's3_bucket_name',
  's3_no_objects',
  's3_prefix_has_awslogs',
  's3_get_permission',
  's3_kms_decrypt',
  's3_not_gzip',
  'logs_permission',
  'logs_group_name',
  'logs_cross_account',
  'logs_empty_window',
  'format_mismatch',
  'format_unusable',
  'format_fields',
  'format_vpc_id',
  'parquet_unsupported',
  'data_old',
  'clock_skew',
];
// every warning the source Test adds (testsrc.WARNINGS); a missing one showed as its raw code
const WARNINGS = [
  'describe_denied',
  'describe_error',
  'format_mismatch',
  'format_vpc_id',
  'data_old',
];
const ERRORS = [
  'aws_write_refused',
  'aws_s3_access_denied',
  'aws_s3_owner_mismatch',
  'aws_s3_no_such_bucket',
  'aws_s3_wrong_region',
  'aws_kms_denied',
  'aws_logs_access_denied',
  'aws_logs_not_found',
  'aws_ec2_access_denied',
  'aws_response_too_large',
  'flowlog_format_unusable',
  'flowlog_no_data',
  'cwl_slice_too_large',
  'aws_throttled',
  'aws_network',
  'aws_clock_skew',
];

describe('[1.10.0] awsFlow i18n', () => {
  it('covers health, counters, hints, steps, errors, limits and options in he and en', () => {
    const keys = [
      ...['ok', 'warning', 'error', 'disabled'].map((h) => `awsFlow.health.${h}`),
      ...FLOWLOG_COUNTERS.map((c) => `awsFlow.counter.${c}`),
      ...HINTS.map((h) => `awsFlow.hint.${h}`),
      ...WARNINGS.map((w) => `awsFlow.warning.${w}`),
      ...['describe_flow_logs', 'list', 'filter', 'read', 'parse'].map(
        (s) => `awsFlow.test.step.${s}`,
      ),
      ...ERRORS.map((e) => `errors.${e}`),
      ...allFlowLogLimits().flatMap((l) => [
        `awsFlow.limit.${l.key}.label`,
        `awsFlow.limit.${l.key}.reason`,
      ]),
      ...SOURCE_LIMIT_KEYS.flatMap((k) => [
        `awsFlow.form.limit.${k}.label`,
        `awsFlow.form.limit.${k}.reason`,
      ]),
      ...CLOUD_ACTIONS.map((a) => `awsFlow.action.${a}`),
      ...CLOUD_GROUPS.map((g) => `awsFlow.group.${g}`),
      ...CLOUD_BREAKDOWNS.map((b) => `awsFlow.breakdown.byOpt.${b}`),
      'features.name.aws_flow_logs',
      'features.desc.aws_flow_logs',
      'aws.connections.consumer.flowlog_source',
    ];
    for (const k of keys) {
      expect(lookup(en as Tree, k), `en: ${k}`).toBeTypeOf('string');
      expect(lookup(he as Tree, k), `he: ${k}`).toBeTypeOf('string');
    }
  });

  it('the labels the design names', () => {
    const both = (k: string) => [lookup(en as Tree, k), lookup(he as Tree, k)];
    expect(both('awsFlow.title')).toEqual(['VPC Flow Logs', 'יומני זרימה של VPC (VPC Flow Logs)']);
    expect(both('awsFlow.sources.add')).toEqual(['Add source', 'הוספת מקור']);
    expect(both('awsFlow.sources.discover')).toEqual(['Discover flow logs', 'איתור יומני זרימה']);
    expect(both('features.name.aws_flow_logs')).toEqual([
      'AWS VPC Flow Logs',
      'יומני זרימה של AWS VPC',
    ]);
    expect(both('awsFlow.page.scopeDevice')).toEqual([
      'Devices (NetFlow / IPFIX / sFlow)',
      'התקנים (NetFlow / IPFIX / sFlow)',
    ]);
    expect(both('awsFlow.page.scopeCloud')).toEqual(['AWS (VPC Flow Logs)', 'AWS (VPC Flow Logs)']);
    expect(both('awsFlow.action.reject')).toEqual(['Rejected', 'נדחה (REJECT)']);
    expect(both('awsFlow.eniDir.in')).toEqual(['sent by the ENI', 'נשלח מה-ENI']);
    expect(both('awsFlow.health.disabled')).toEqual(['Disabled', 'מושבת']);
  });
});

/** [1.10.0 search] The labels of architecture § 15.2.29's table, exact in en and he. */
const DESIGN_LABELS_A: [string, string, string][] = [
  ['awsFlow.raw.toggle', 'Store records for search', 'שמירת רשומות לחיפוש'],
  ['awsFlow.raw.storedToday', 'Stored today: {{n}} records', 'נשמרו היום: {{n}} רשומות'],
  ['awsFlow.raw.size', 'Space: about {{size}}', 'נפח: כ-{{size}}'],
  [
    'awsFlow.raw.overBudget',
    'Daily budget reached: {{n}} records were not stored for search today (the summaries are complete).',
    'התקציב היומי נוצל: {{n}} רשומות לא נשמרו היום לחיפוש (הסיכומים מלאים).',
  ],
  [
    'awsFlow.raw.estimate',
    'Estimated volume: about {{n}} records a day → about {{size}} at {{h}} h retention',
    'נפח משוער: כ-{{n}} רשומות ביום ← כ-{{size}} בשמירה של {{h}} שעות',
  ],
];

describe('[1.10.0 search] A: record store labels', () => {
  it.each(DESIGN_LABELS_A)('%s', (k, e, h) => {
    expect(lookup(en as Tree, k)).toBe(e);
    expect(lookup(he as Tree, k)).toBe(h);
  });
});

/** [1.10.0 search] B: the search labels of architecture § 15.2.29's table, exact in en and he. */
const DESIGN_LABELS_B: [string, string, string][] = [
  [
    'awsFlow.search.placeholder',
    'Filter, e.g. instance = web-1 AND port = 443',
    'סינון, למשל instance = web-1 AND port = 443',
  ],
  ['awsFlow.search.add', 'Add filter', 'הוספת סינון'],
  ['awsFlow.search.save', 'Save filter', 'שמירת סינון'],
  ['awsFlow.search.saved', 'Saved filters', 'סינונים שמורים'],
  ['awsFlow.search.copyLink', 'Copy link', 'העתקת קישור'],
  ['awsFlow.search.exportCsv', 'Export CSV', 'ייצוא ל-CSV'],
  ['awsFlow.search.addToFilter', 'Add to filter', 'הוספה לסינון'],
  ['awsFlow.search.exclude', 'Exclude', 'החרגה'],
  ['awsFlow.records.title', 'Records', 'רשומות'],
  [
    'awsFlow.records.cols',
    'Time, Source, Destination, Ports, Protocol, Action, Packets, Bytes',
    'זמן, מקור, יעד, פורטים, פרוטוקול, פעולה, מנות, בתים',
  ],
  // the design's `limits.*` keys live under `limitsPanel.*` (`limits.*` is Settings' Limits section)
  [
    'awsFlow.limitsPanel.title',
    'What flow logs can and cannot tell',
    'מה יומני הזרימה יכולים לספר ומה לא',
  ],
  [
    'awsFlow.limitsPanel.content',
    'No content: addresses, ports and counts only.',
    'אין תוכן: כתובות, פורטים וספירות בלבד.',
  ],
  [
    'awsFlow.limitsPanel.names',
    'Instance names need the AWS inventory; without it, search by IP and ids.',
    'שמות מכונות דורשים את מלאי AWS; בלעדיו מחפשים לפי IP ומזהים.',
  ],
  [
    'awsFlow.limitsPanel.notSearched',
    'Not searched (records not stored): {{names}}.',
    'לא נכללים בחיפוש (רשומות לא נשמרות): {{names}}.',
  ],
];

describe('[1.10.0 search] B: search labels, fields and error codes', () => {
  it.each(DESIGN_LABELS_B)('%s', (k, e, h) => {
    expect(lookup(en as Tree, k)).toBe(e);
    expect(lookup(he as Tree, k)).toBe(h);
  });

  it('every field has a name and a description; every error code a text (he + en)', () => {
    const keys = [
      ...FILTER_FIELDS.flatMap((f) => [
        `awsFlow.search.fields.${f}.name`,
        `awsFlow.search.fields.${f}.desc`,
      ]),
      ...FILTER_ERROR_CODES.map((c) => `awsFlow.filter.err.${c}`),
      'awsFlow.filter.warn.no_data',
      'awsFlow.filter.warn.field_absent',
      ...['windows', 'content', 'cloud', 'lag', 'missing', 'boundary', 'names'].map(
        (k) => `awsFlow.limitsPanel.${k}`,
      ),
      ...['name', 'duplicate', 'expr', 'count', 'size'].map((k) => `awsFlow.saved.err.${k}`),
    ];
    for (const k of keys) {
      expect(lookup(en as Tree, k), `en: ${k}`).toBeTypeOf('string');
      expect(lookup(he as Tree, k), `he: ${k}`).toBeTypeOf('string');
    }
  });
});

describe('[1.10.0 search] C: requests-vs-replies labels of the design table', () => {
  it.each([
    ['awsFlow.rr.title', 'Requests vs replies', 'בקשות מול תשובות'],
    [
      'awsFlow.rr.red',
      'Received {{req}} packets, sent {{rep}} replies ({{pct}}%)',
      'התקבלו {{req}} מנות, נשלחו {{rep}} תשובות ({{pct}}%)',
    ],
    [
      'awsFlow.rr.syn',
      '{{n}} connection attempts (SYN) without SYN-ACK',
      '{{n}} ניסיונות התחברות (SYN) ללא SYN-ACK',
    ],
    ['awsFlow.rr.missing', 'Missing data (AWS: {{status}})', 'חסרים נתונים (AWS: {{status}})'],
    ['awsFlow.rr.pending', 'Not delivered by AWS yet', 'עדיין לא נמסר מ-AWS'],
  ])('%s', (k, e, h) => {
    expect(lookup(en as Tree, k)).toBe(e);
    expect(lookup(he as Tree, k)).toBe(h);
  });
});
