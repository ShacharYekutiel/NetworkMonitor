// [infra-S3] S3-F5: the Discovery page's entry to the AD computer import (one line in
// DiscoveryPage). Shown only to admins while `infra_servers` is ON; OFF renders nothing and asks
// nothing (the feature flag comes from the public settings the shell already reads).
import { useState } from 'react';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { Button, Card } from '../../ui';
import { AdImportDialog } from './AdImportDialog';

export function AdImportEntry() {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const on = useInfraFeature('infra_servers').on;
  const [open, setOpen] = useState(false);
  if (!on || !isAdmin) return null;
  return (
    <Card title={ti('s3.ad.entryTitle')}>
      <div className="grid gap-3" data-testid="ad-import-entry">
        <p className="m-0 text-sm text-ink-muted">{ti('s3.ad.entryHint')}</p>
        <div>
          <Button onClick={() => setOpen(true)} data-testid="ad-import-open">
            {ti('s3.ad.open')}
          </Button>
        </div>
      </div>
      {open && <AdImportDialog onClose={() => setOpen(false)} />}
    </Card>
  );
}
