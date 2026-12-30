// [1.10.0] VPC Flow Logs: every health reason a source can carry reads in words — on Settings › AWS
// (HealthChip) and in the Flows degradation banner (count null) — in en and he, never a raw code
// (the banner once showed "limit:cloud_traffic_max_object_mb"). The plain reasons are read from the
// backend's own code, so a new one without text fails here.
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { renderHook } from '@testing-library/react';
import i18n from './index';
import en from './locales/en.json';
import he from './locales/he.json';
import { useReasonText } from '../components/aws/FlowLogParts';
import { allFlowLogLimits, SOURCE_LIMIT_KEYS } from '../lib/flowLogs';

const SERVICE = join(
  __dirname,
  '..',
  '..',
  '..',
  'backend',
  'netmon',
  'aws',
  'flowlogs',
  'service.py',
);
const OBJECT_ERRORS = [
  'gzip_error',
  'read_error',
  'format_unusable',
  'aws_kms_denied',
  'aws_network',
];

function plainReasons(): string[] {
  const src = readFileSync(SERVICE, 'utf8');
  return [...src.matchAll(/reasons\.append\("([a-z_]+)"\)/g)].map((m) => m[1]);
}

describe.skipIf(!existsSync(SERVICE))(
  '[1.10.0] flow-log health reasons have words (en / he)',
  () => {
    it('the backend reasons are found', () => {
      expect(plainReasons()).toEqual(
        expect.arrayContaining(['falling_behind', 'late_risk', 'stale']),
      );
    });

    it.each(['en', 'he'] as const)(
      '%s: plain, limit:<setting> and failed_objects:<code> reasons',
      async (lang) => {
        await i18n.changeLanguage(lang);
        const cat = (lang === 'en' ? en : he) as { awsFlow: { reason: Record<string, unknown> } };
        const { result } = renderHook(() => useReasonText());
        const text = result.current;
        for (const r of plainReasons()) {
          expect(cat.awsFlow.reason[r], `${lang}: awsFlow.reason.${r}`).toBeTypeOf('string');
          expect(text(r)).not.toBe(r);
        }
        const settings = [
          ...new Set([...SOURCE_LIMIT_KEYS, ...allFlowLogLimits().map((l) => l.key)]),
        ];
        expect(settings.length).toBeGreaterThan(0);
        for (const k of settings) {
          const t = text(`limit:${k}`);
          expect(t, `limit:${k}`).not.toContain('limit:');
          expect(t).toContain(String(k));
        }
        for (const c of OBJECT_ERRORS)
          expect(text(`failed_objects:${c}`)).not.toContain('failed_objects:');
      },
    );
  },
);
