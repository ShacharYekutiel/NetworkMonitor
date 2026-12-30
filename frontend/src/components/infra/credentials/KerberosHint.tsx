// [infra-S3] [infra-S5] [infra-S6] The network lead's Kerberos decision: a Kerberos sign-in names
// the target by its DNS name, so a device registered by a short name may fail. Shown where Kerberos
// is chosen (the WinRM, db and psrp credential forms), and the bind dialog's warning when the
// backend reports `kerberos_short_hostname` for the binding (KerberosShortHostNotice).
import { useInfraT } from '../../../i18n/infra';
import { StatusGlyph } from '../../Status';
import { Notice } from '../../ui';

export function KerberosFqdnHint({ testId }: { testId: string }) {
  const ti = useInfraT();
  return (
    <p
      className="m-0 flex items-start gap-1.5 text-xs text-ink-muted sm:col-span-2"
      data-testid={testId}
    >
      <span className="mt-0.5 shrink-0">
        <StatusGlyph status="unknown" size={13} />
      </span>
      {ti('krb.fqdnHint')}
    </p>
  );
}

/** The backend's warning code (B14; the exact code and shape are to be confirmed by the lead). */
export const KERBEROS_SHORT_HOST = 'kerberos_short_hostname';

/**
 * Whether a preview / binding carries the warning: a `warnings` entry that is the code itself or an
 * object `{code}` with it (both accepted until the shape is confirmed).
 */
export function hasKerberosShortHost(x: unknown): boolean {
  const w = (x as { warnings?: unknown } | null | undefined)?.warnings;
  return (
    Array.isArray(w) &&
    w.some(
      (e) =>
        e === KERBEROS_SHORT_HOST ||
        (!!e && typeof e === 'object' && (e as { code?: unknown }).code === KERBEROS_SHORT_HOST),
    )
  );
}

/** A preview's other warnings (the English lines), without this one. */
export function otherWarnings(ws: unknown[]): string[] {
  return ws.filter((e): e is string => typeof e === 'string' && e !== KERBEROS_SHORT_HOST);
}

/** [win-preview] The same lines, each with its `warnings_l10n` item (aligned by index with the
 * full `warnings` list, so it is paired before the code is dropped). */
export function otherWarningsL10n(
  ws: unknown[],
  l10n: ({ en: string; he: string } | null)[] | null | undefined,
): { text: string; l10n: { en: string; he: string } | null }[] {
  return ws.flatMap((e, i) =>
    typeof e === 'string' && e !== KERBEROS_SHORT_HOST
      ? [{ text: e, l10n: l10n?.[i] ?? null }]
      : [],
  );
}

export function KerberosShortHostNotice({ host }: { host: string | null }) {
  const ti = useInfraT();
  return (
    <Notice tone="warning" className="text-[13px]">
      <span data-testid="krb-short-host">
        {host ? (
          <>
            {ti('krb.shortHostBefore')} <bdi dir="ltr">{host}</bdi>
            {ti('krb.shortHostAfter')}
          </>
        ) : (
          ti('krb.shortHostNoName')
        )}
      </span>
    </Notice>
  );
}
