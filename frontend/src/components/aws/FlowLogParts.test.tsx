import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../i18n';
import { HealthChip } from './FlowLogParts';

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
          'limit:aws_flowlogs_max_object_mb',
        ]}
      />,
    );
    const r = screen.getByTestId('health-reasons');
    expect(r.textContent).toBe(
      "objects not read: The bucket's KMS key refused the read (kms:Decrypt). · " +
        'objects not read: the object is not valid gzip · limit reached: aws_flowlogs_max_object_mb',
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
