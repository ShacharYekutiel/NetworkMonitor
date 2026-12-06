// [infra-S3] [infra-S5] a save of a `winrm` / `db` credential with NTLM answered `422 ntlm_disabled`
// (the protection "Allow NTLM" is off, e.g. turned off after the form read it): said in the viewer's
// language with a link to the setting, instead of the server's plain message.
import { Link } from 'react-router';
import { isApiError } from '../../../api/client';
import { useInfraT } from '../../../i18n/infra';
import { ErrorBox, Notice } from '../../ui';
import { INFRA_PROTECTIONS_ANCHOR } from '../settings/InfraProtections';

export const isNtlmDisabled = (e: unknown) => isApiError(e) && e.code === 'ntlm_disabled';

export function NtlmDisabledNotice({ className }: { className?: string }) {
  const ti = useInfraT();
  return (
    <Notice tone="warning" className={className ?? 'text-[13px]'}>
      <span data-testid="ntlm-disabled">
        {ti('s5.ntlmOff')}{' '}
        <Link
          to={`/settings?tab=features#${INFRA_PROTECTIONS_ANCHOR}`}
          className="text-accent-ink underline underline-offset-2"
        >
          {ti('s3.cred.protectionLink')}
        </Link>
      </span>
    </Notice>
  );
}

/** A save error box that says `ntlm_disabled` with its link; any other error as before. */
export function InfraSaveError({ error }: { error: unknown }) {
  return isNtlmDisabled(error) ? <NtlmDisabledNotice /> : <ErrorBox error={error} />;
}
