import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints4, qk4 } from '../../api/endpoints4';
import type { AwsPolicies } from '../../api/types';
import { noteKey, policyJson } from '../../lib/aws';
import { CopyIcon } from '../icons';
import { cardAnchor } from '../../lib/settingsIndex';
import { useToast } from '../toast';
import { Button, ErrorBox, Spinner } from '../ui';

const PARTS = ['base_trust_policy', 'hop_caller_policy', 'hop_trust_policy'] as const;

/**
 * *Expected IAM policies* (architecture § 15.1.10): the JSON this connection (and one hop)
 * needs, rendered by the server from the stored values (`POST …/policies`), with copy buttons.
 * Collapsible; fetched when opened.
 */
export function AwsPoliciesPanel({
  connectionId,
  roleArn,
  externalId,
  defaultOpen = false,
}: {
  connectionId: number;
  roleArn?: string | null;
  externalId?: string | null;
  defaultOpen?: boolean;
}) {
  const { t } = useTranslation();
  const toast = useToast();
  const [open, setOpen] = useState(defaultOpen);
  const role = roleArn?.trim() || '';
  const ext = externalId?.trim() || '';
  const q = useQuery({
    queryKey: qk4.policies(connectionId, role, ext),
    queryFn: () => endpoints4.policies(connectionId, role, ext),
    enabled: open,
  });
  const copy = (p: Record<string, unknown>) => {
    void navigator.clipboard?.writeText(policyJson(p));
    toast.push('success', t('assistant.copied'));
  };
  return (
    <details
      className="rounded-md border border-line"
      open={open}
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
      data-anchor={cardAnchor('awsPolicies')}
      data-testid="aws-policies"
    >
      <summary className="cursor-pointer select-none px-3 py-2 text-sm font-semibold">
        {t('aws.policies.title')}
      </summary>
      <div className="space-y-3 border-t border-line p-3 text-xs">
        <p className="text-ink-muted">{t('aws.policies.intro')}</p>
        {q.isLoading && <Spinner className="h-4 w-4" />}
        <ErrorBox error={q.error} />
        {q.data && <PolicyParts p={q.data} onCopy={copy} />}
      </div>
    </details>
  );
}

function PolicyParts({
  p,
  onCopy,
}: {
  p: AwsPolicies;
  onCopy: (p: Record<string, unknown>) => void;
}) {
  const { t } = useTranslation();
  return (
    <PolicyList
      parts={PARTS.filter((k) => p[k]).map((k) => ({
        key: k,
        title: t(`aws.policies.${k}`),
        policy: p[k]!,
      }))}
      notes={p.notes}
      onCopy={onCopy}
    />
  );
}

/**
 * The rendered policies with a copy button each, then the server's notes (known notes in the UI
 * language, others as sent). [1.10.0] Shared with the flow-log sources' policies panel.
 */
export function PolicyList({
  parts,
  notes,
  onCopy,
}: {
  parts: { key: string; title: string; policy: Record<string, unknown> }[];
  notes: string[];
  onCopy: (p: Record<string, unknown>) => void;
}) {
  const { t } = useTranslation();
  return (
    <>
      {parts.length === 0 && <p className="text-ink-muted">{t('aws.policies.none')}</p>}
      {parts.map(({ key: k, title, policy }) => (
        <section key={k} className="space-y-1" data-policy={k}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h5 className="font-medium">{title}</h5>
            <Button size="sm" onClick={() => onCopy(policy)} data-testid={`copy-${k}`}>
              <CopyIcon size={12} /> {t('aws.policies.copy')}
            </Button>
          </div>
          <pre
            dir="ltr"
            className="max-h-72 overflow-auto rounded bg-surface-sunken p-2 text-start font-mono text-[11px] leading-snug text-ink ring-1 ring-inset ring-line"
          >
            {policyJson(policy)}
          </pre>
        </section>
      ))}
      {notes.length > 0 && (
        <div className="space-y-0.5" data-testid="policy-notes">
          <p className="font-medium text-ink-muted">{t('aws.policies.notes')}</p>
          <ul className="list-disc ps-4 text-ink-muted">
            {notes.map((n) => {
              const k = noteKey(n);
              return k ? (
                <li key={n} data-note={k}>
                  {t(`aws.policies.note.${k}`)}
                </li>
              ) : (
                <li key={n} dir="ltr" className="text-start">
                  {n}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </>
  );
}
