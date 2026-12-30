import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../i18n';
import { Wrap } from '../../test/v13';
import { tlsFailedTest } from '../../test/flowLogs';
import { FlowLogTestView, HealthChip } from './FlowLogParts';

// [1.10.0] § 15.2.11: a source whose objects are not read says why (health reason failed_objects:<code>)
describe('HealthChip reasons', () => {
  it('names why objects were not read: an AWS error code or a register reason', async () => {
    await i18n.changeLanguage('en');
    render(
      <HealthChip
        health="warning"
        reasons={[
          'failed_objects:aws_kms_denied',
          'failed_objects:gzip_error',
          'limit:cloud_traffic_max_object_mb',
        ]}
      />,
    );
    const r = screen.getByTestId('health-reasons');
    expect(r.textContent).toBe(
      "objects not read: The bucket's KMS key refused the read (kms:Decrypt). · " +
        'objects not read: the object is not valid gzip · limit reached: cloud_traffic_max_object_mb',
    );
  });

  it('Hebrew; an unknown code is shown as is', async () => {
    await i18n.changeLanguage('he');
    render(
      <HealthChip
        health="warning"
        reasons={['failed_objects:aws_kms_denied', 'failed_objects:SomeNewCode']}
      />,
    );
    const r = screen.getByTestId('health-reasons');
    expect(r.textContent).toContain(
      'אובייקטים שלא נקראו: מפתח ה-KMS של הדלי דחה את הקריאה (kms:Decrypt).',
    );
    expect(r.textContent).toContain('אובייקטים שלא נקראו: SomeNewCode');
    await i18n.changeLanguage('en');
  });
});

// [1.10.0] owner's first real-AWS run behind a TLS-inspecting proxy: the list step names the
// cause (not "was refused"), the hints say what to check, and no warning shows as a raw code
describe('FlowLogTestView: network failure', () => {
  const S3_HOST = 'example-flow-logs.s3.il-central-1.amazonaws.com';
  const RAW_CODES = ['describe_error', 'format_vpc_id', 'sts_unreachable', 'tls_corporate_ca'];

  function view() {
    render(
      <Wrap>
        <FlowLogTestView r={tlsFailedTest} />
      </Wrap>,
    );
    const r = screen.getByTestId('flowlog-test-result');
    const list = r.querySelector('[data-step="list"]') as HTMLElement;
    return { r, list };
  }

  it('en: the cause, the hints with the host, translated warnings', async () => {
    await i18n.changeLanguage('en');
    const { r, list } = view();
    expect(list.textContent).toContain('Cannot reach AWS.');
    expect(list.textContent).toContain('CERTIFICATE_VERIFY_FAILED');
    expect(list.textContent).not.toContain('was refused');
    const hints = [...list.querySelectorAll('[data-hint]')].map((h) => h.getAttribute('data-hint'));
    expect(hints).toEqual(['tls_corporate_ca', 'vpc_endpoint_or_proxy']);
    const ca = list.querySelector('[data-hint="tls_corporate_ca"]')!;
    expect(ca.textContent).toContain('deploy/certs');
    expect(ca.textContent).toContain('NETMON_EXTRA_CA_FILE');
    expect(ca.querySelector('[data-value="host"]')?.textContent).toBe(S3_HOST);
    expect(list.querySelector('[data-hint="vpc_endpoint_or_proxy"]')?.textContent).toContain(
      'through the proxy',
    );
    const describeStep = r.querySelector('[data-step="describe_flow_logs"]')!;
    expect(describeStep.querySelector('[data-hint="tls_corporate_ca"]')).toBeTruthy();
    expect(r.querySelector('[data-warning="describe_error"]')?.textContent).toContain(
      'DescribeFlowLogs (optional) did not answer',
    );
    expect(r.querySelector('[data-warning="format_vpc_id"]')?.textContent).toContain('vpc-id');
    const text = r.textContent ?? '';
    for (const c of RAW_CODES) expect(text, c).not.toContain(c);
  });

  it('he: Hebrew hints and warnings, the AWS cause kept as is', async () => {
    await i18n.changeLanguage('he');
    const { r, list } = view();
    expect(list.textContent).toContain('לא ניתן להגיע ל-AWS.');
    expect(list.textContent).toContain('CERTIFICATE_VERIFY_FAILED');
    const ca = list.querySelector('[data-hint="tls_corporate_ca"]')!;
    expect(ca.textContent).toContain('אינו מהימן');
    expect(ca.textContent).toContain('deploy/certs');
    expect(r.querySelector('[data-warning="describe_error"]')?.textContent).toContain(
      'DescribeFlowLogs',
    );
    expect(r.querySelector('[data-warning="describe_error"]')?.textContent).toMatch(/[֐-׿]/);
    expect(r.querySelector('[data-warning="format_vpc_id"]')?.textContent).toMatch(/[֐-׿]/);
    const text = r.textContent ?? '';
    for (const c of RAW_CODES) expect(text, c).not.toContain(c);
    await i18n.changeLanguage('en');
  });
});
