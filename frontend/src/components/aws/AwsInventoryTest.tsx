// [1.10] The AWS inventory account Test (POST /api/cloud/test) and the expected IAM policy
// (GET /api/cloud/policy): shown like the VPC Flow Logs source Test — the shared step list with its
// hints, warnings (a `missing:<action>` is a warning, not a failure), the rate-limit message.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import { endpointsAwsInventory, qkAwsInventory } from '../../api/endpointsAwsInventory';
import type { CloudAccount, CloudLastTest, CloudTestResult } from '../../api/typesAwsInventory';
import { policyJson } from '../../lib/aws';
import { formatDateTime } from '../../lib/format';
import { useToast } from '../toast';
import { Button, ErrorBox, Modal, Spinner } from '../ui';
import { PolicyList } from './AwsPoliciesPanel';
import { AwsTestSteps, TestWarnings } from './AwsTestSteps';

/** error codes of the inventory Test with their own explanation (others: the generic one) */
export const INVENTORY_TEST_ERRORS = [
  'account_mismatch',
  'regions_not_enabled',
  'aws_ec2_access_denied',
  'aws_network',
  'aws_connection_unconfigured',
  'validation_error',
  'aws_ec2_throttle',
  'aws_invalid_response',
] as const;

/** hint codes added by the inventory Test (awsInventory.hint.<code>) */
export const INVENTORY_HINT_CODES = [
  'account_mismatch',
  'regions_not_enabled',
  'missing_action',
  'ec2_refused',
] as const;

/** the inventory Test's own steps (awsInventory.test.step.<step>; `ec2:<region>` → `ec2`) */
export const INVENTORY_TEST_STEPS = ['account', 'regions', 'ec2', 'permissions'] as const;

function testErrorKey(code: string): string {
  return (INVENTORY_TEST_ERRORS as readonly string[]).includes(code) ? code : 'other';
}

/** The result of an account Test: steps with hints, warnings, the error explained, success. */
export function AwsInventoryTestView({ r }: { r: CloudTestResult }) {
  const { t } = useTranslation();
  const warned = r.warnings.length > 0;
  return (
    <div className="space-y-2 text-xs" data-testid="inv-test-result" data-ok={r.ok}>
      <AwsTestSteps
        steps={r.steps}
        errorText={(code) =>
          (INVENTORY_TEST_ERRORS as readonly string[]).includes(code)
            ? t(`awsInventory.testError.${code}`)
            : null
        }
      />
      <TestWarnings warnings={r.warnings} />
      {r.error && (
        <div className="text-status-down" data-test-error={r.error.code}>
          <p className="font-medium">{t(`awsInventory.testError.${testErrorKey(r.error.code)}`)}</p>
          {r.error.message && (
            <bdi dir="ltr" className="block font-mono text-[11px] text-ink-muted">
              {r.error.message}
            </bdi>
          )}
        </div>
      )}
      {r.ok && (
        <p className="font-medium text-status-up" data-testid="inv-test-ok">
          {t(warned ? 'awsInventory.test.okWarnings' : 'awsInventory.test.ok')}
        </p>
      )}
      {(r.identity?.account || r.regions.length > 0) && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
          {r.identity?.account && (
            <>
              <dt className="text-ink-muted">{t('awsInventory.test.identity')}</dt>
              <dd className="min-w-0">
                <bdi dir="ltr" className="break-all font-mono">
                  {r.identity.arn ?? r.identity.account}
                </bdi>
              </dd>
            </>
          )}
          {r.regions.length > 0 && (
            <>
              <dt className="text-ink-muted">{t('awsInventory.test.regions')}</dt>
              <dd className="min-w-0">
                <bdi dir="ltr" className="break-words font-mono" data-testid="inv-test-regions">
                  {r.regions.join(', ')}
                </bdi>
              </dd>
            </>
          )}
        </dl>
      )}
    </div>
  );
}

/** A Test request's error: 429 → the shared AWS rate-limit message; others as usual. */
export function TestError({ error }: { error: unknown }) {
  const { t } = useTranslation();
  return isApiError(error) && error.code === 'rate_limited' ? (
    <p role="alert" className="text-sm text-status-down" data-testid="test-rate-limited">
      {t('aws.form.rateLimited')}
    </p>
  ) : (
    <ErrorBox error={error} />
  );
}

/** "Last test: OK / failed (code) · time · by", then the missing actions. */
export function LastTestSummary({ lt }: { lt: CloudLastTest }) {
  const { t } = useTranslation();
  const missing = lt.missing ?? [];
  return (
    <div className="space-y-0.5 text-xs" data-testid="inv-last-test" data-ok={lt.ok}>
      <p className={lt.ok ? 'text-ink-muted' : 'text-status-down'}>
        {t('awsInventory.lastTest.summary', {
          result: lt.ok
            ? t('awsInventory.lastTest.ok')
            : t('awsInventory.lastTest.failed', { code: lt.error_code ?? '?' }),
          time: formatDateTime(lt.at),
          by: lt.by,
        })}
      </p>
      {missing.length > 0 && (
        <p className="text-status-warning" data-testid="inv-last-test-missing">
          {t('awsInventory.lastTest.missing')}{' '}
          <bdi dir="ltr" className="font-mono">
            {missing.join(', ')}
          </bdi>
        </p>
      )}
    </div>
  );
}

/** The per-row Test of a saved account (the flow-log sources' RunDialog style). */
export function AwsInventoryTestDialog({
  account: a,
  onClose,
}: {
  account: CloudAccount;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [result, setResult] = useState<CloudTestResult | null>(null);
  const run = useMutation({
    mutationFn: () => endpointsAwsInventory.test({ account_id: a.id }),
    onMutate: () => setResult(null),
    onSuccess: (r) => {
      setResult(r);
      void qc.invalidateQueries({ queryKey: qkAwsInventory.accounts });
    },
  });
  return (
    <Modal
      open
      wide
      title={t('awsInventory.test.title', { name: a.name })}
      onClose={onClose}
      testId="inv-test-dialog"
      footer={
        <>
          <Button onClick={onClose}>{t('common.close')}</Button>
          <Button
            variant="primary"
            busy={run.isPending}
            onClick={() => run.mutate()}
            data-testid="inv-test-run"
          >
            {t('awsInventory.test.button')}
          </Button>
        </>
      }
    >
      <div className="space-y-3 text-sm">
        <p className="text-xs text-ink-muted">{t('awsInventory.test.intro')}</p>
        <TestError error={run.error} />
        {result && <AwsInventoryTestView r={result} />}
      </div>
    </Modal>
  );
}

/**
 * *Expected IAM policy* of the inventory (GET /api/cloud/policy), the AwsPoliciesPanel style:
 * collapsible, fetched when opened, with a copy button.
 */
export function AwsInventoryPolicyPanel() {
  const { t } = useTranslation();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const q = useQuery({
    queryKey: qkAwsInventory.policy,
    queryFn: endpointsAwsInventory.policy,
    enabled: open,
  });
  const copy = (p: Record<string, unknown>) => {
    void navigator.clipboard?.writeText(policyJson(p));
    toast.push('success', t('assistant.copied'));
  };
  return (
    <details
      className="border-t border-line"
      open={open}
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
      data-anchor="inv-policy"
      data-testid="inv-policy"
    >
      <summary className="cursor-pointer select-none px-[22px] py-3 text-sm font-semibold">
        {t('awsInventory.policy.title')}
      </summary>
      <div className="space-y-3 px-[22px] pb-5 text-xs">
        <p className="text-ink-muted">{t('awsInventory.policy.intro')}</p>
        {q.isLoading && <Spinner className="h-4 w-4" />}
        <ErrorBox error={q.error} />
        {q.data && (
          <PolicyList
            parts={[
              {
                key: 'inventory_policy',
                title: t('awsInventory.policy.identityPolicy'),
                policy: q.data.policy,
              },
            ]}
            notes={[]}
            onCopy={copy}
          />
        )}
      </div>
    </details>
  );
}
