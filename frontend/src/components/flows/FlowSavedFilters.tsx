// [1.10.0 search] Saved named filters (account preference `flows_saved_filters`, ≤ 25) and Copy
// link (architecture § 15.2.27). Each saved filter is checked when the list opens; an invalid one is
// listed with its error and can still be edited, renamed or deleted. A filter that does not fit the
// preferences' 32 KiB is refused with the limit named — nothing is dropped or cut silently.
import { useState } from 'react';
import { useQueries } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { flowSearchApi, qkFlowSearch } from '../../api/endpointsFlowSearch';
import type { FlowSearchScope, SavedFlowFilter } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { useAccountPref } from '../../hooks/prefs';
import {
  normalizeSavedFilters,
  savedScope,
  SAVED_EXPR_MAX,
  SAVED_FILTERS_MAX,
  SAVED_NAME_MAX,
  saveFilter,
  type SaveFilterError,
} from '../../lib/flowFilter';
import { LinkIcon } from '../icons';
import { useToast } from '../toast';
import { Button, cx, Field, Input, Modal } from '../ui';
import { filterErrors, useFilterErrorText } from './FlowSearchBar';

export function useSavedFilters() {
  return useAccountPref<SavedFlowFilter[]>('flows_saved_filters', [], {
    normalize: normalizeSavedFilters,
    toStored: (v) => (v.length ? v : null),
  });
}

/** The text of a refused save (the limits named). */
export function useSaveErrorText() {
  const { t } = useTranslation();
  return (e: SaveFilterError): string => {
    switch (e.code) {
      case 'name':
        return t('awsFlow.saved.err.name', { max: SAVED_NAME_MAX });
      case 'duplicate':
        return t('awsFlow.saved.err.duplicate');
      case 'expr':
        return t('awsFlow.saved.err.expr', { max: SAVED_EXPR_MAX });
      case 'count':
        return t('awsFlow.saved.err.count', { max: e.max });
      case 'size':
        return t('awsFlow.saved.err.size', {
          max: Math.round(e.max / 1024),
          size: (e.size / 1024).toFixed(1),
        });
    }
  };
}

export function SavedFiltersButton({
  q,
  onApply,
  scope = 'cloud',
  label,
  testId = 'saved-open',
  disabled,
}: {
  q: string;
  onApply: (expr: string) => void;
  /** [1.10.0 search, on-prem] the scope whose saved filters are listed and saved */
  scope?: FlowSearchScope;
  /** [exposure] the button's text (default "Saved filters") and test id */
  label?: string;
  testId?: string;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button
        size="sm"
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
        data-testid={testId}
        disabled={disabled}
      >
        {label ?? t('awsFlow.search.saved')}
      </Button>
      {open && (
        <SavedFiltersDialog
          scope={scope}
          q={q}
          onApply={(e) => {
            setOpen(false);
            onApply(e);
          }}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

function SavedFiltersDialog({
  scope,
  q,
  onApply,
  onClose,
}: {
  scope: FlowSearchScope;
  q: string;
  onApply: (expr: string) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const toast = useToast();
  const { user } = useAuth();
  const [all, setList] = useSavedFilters();
  // one shared list: this scope's entries only (the other scope's are kept untouched)
  const list = all.filter((x) => savedScope(x) === scope);
  const errText = useFilterErrorText(scope);
  const saveErr = useSaveErrorText();
  const [name, setName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<{ from: string; to: string } | null>(null);
  const prefs = user?.preferences as Record<string, unknown> | undefined;
  const checks = useQueries({
    queries: list.map((x) => ({
      queryKey: qkFlowSearch.filterCheck(scope, x.expr),
      queryFn: () => flowSearchApi(scope).filterCheck(x.expr),
      staleTime: 30_000,
    })),
  });
  const save = (entry: SavedFlowFilter, replacing: string | null) => {
    const r = saveFilter(all, entry, prefs, replacing, scope);
    if ('error' in r) {
      setError(saveErr(r.error));
      return false;
    }
    setError(null);
    setList(r.list);
    toast.push('success', t('awsFlow.saved.savedOk', { name: entry.name.trim() }));
    return true;
  };
  return (
    <Modal open title={t('awsFlow.search.saved')} onClose={onClose} testId="saved-filters">
      <div className="space-y-4 text-sm">
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (save({ name, expr: q }, null)) setName('');
          }}
        >
          <Field label={t('awsFlow.saved.name')} className="min-w-[12rem] flex-1">
            <Input
              value={name}
              maxLength={SAVED_NAME_MAX}
              onChange={(e) => {
                setName(e.target.value);
                setError(null);
              }}
              placeholder={t('awsFlow.saved.namePlaceholder')}
              disabled={!q}
              data-testid="saved-name"
            />
          </Field>
          <Button
            type="submit"
            variant="primary"
            disabled={!q || !name.trim()}
            data-testid="saved-save"
          >
            {t('awsFlow.search.save')}
          </Button>
          {!q && <p className="w-full text-xs text-ink-muted">{t('awsFlow.saved.nothing')}</p>}
          {q && (
            <code dir="ltr" className="block w-full break-all text-xs text-ink-muted">
              {q}
            </code>
          )}
        </form>
        {error && (
          <p role="alert" className="text-status-down" data-testid="saved-error">
            {error}
          </p>
        )}
        <p className="text-xs text-ink-muted">
          {t('awsFlow.saved.count', { n: all.length, max: SAVED_FILTERS_MAX })}
        </p>
        {list.length === 0 ? (
          <p className="text-ink-muted">{t('awsFlow.saved.empty')}</p>
        ) : (
          <ul className="divide-y divide-line" data-testid="saved-list">
            {list.map((x, i) => {
              const errs = filterErrors(checks[i]?.error);
              const invalid = !!errs;
              return (
                <li
                  key={x.name}
                  className="space-y-1 py-2"
                  data-saved={x.name}
                  data-invalid={invalid}
                >
                  {renaming?.from === x.name ? (
                    <form
                      className="flex flex-wrap items-center gap-2"
                      onSubmit={(e) => {
                        e.preventDefault();
                        if (save({ name: renaming.to, expr: x.expr }, x.name)) setRenaming(null);
                      }}
                    >
                      <Input
                        value={renaming.to}
                        maxLength={SAVED_NAME_MAX}
                        aria-label={t('awsFlow.saved.rename')}
                        onChange={(e) => setRenaming({ from: x.name, to: e.target.value })}
                        className="flex-1"
                      />
                      <Button type="submit" size="sm" variant="primary">
                        {t('common.save')}
                      </Button>
                      <Button size="sm" onClick={() => setRenaming(null)}>
                        {t('common.cancel')}
                      </Button>
                    </form>
                  ) : (
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="min-w-0 flex-1 font-medium">{x.name}</span>
                      <Button
                        size="sm"
                        variant="primary"
                        onClick={() => onApply(x.expr)}
                        data-testid="saved-apply"
                      >
                        {t(invalid ? 'awsFlow.saved.edit' : 'awsFlow.saved.apply')}
                      </Button>
                      <Button size="sm" onClick={() => setRenaming({ from: x.name, to: x.name })}>
                        {t('awsFlow.saved.rename')}
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() =>
                          setList(
                            all.filter((y) => !(savedScope(y) === scope && y.name === x.name)),
                          )
                        }
                        data-testid="saved-delete"
                      >
                        {t('common.delete')}
                      </Button>
                    </div>
                  )}
                  <code
                    dir="ltr"
                    className={cx(
                      'block break-all text-xs',
                      invalid ? 'text-status-down' : 'text-ink-muted',
                    )}
                  >
                    {x.expr}
                  </code>
                  {errs?.[0] && (
                    <p className="text-xs text-status-down" data-testid="saved-invalid">
                      {t('awsFlow.saved.invalid')} {errText(errs[0])}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </Modal>
  );
}

/** Copy link: the page URL with the filter, range and view (shareable). */
export function CopyLinkButton({ search }: { search: string }) {
  const { t } = useTranslation();
  const toast = useToast();
  return (
    <Button
      size="sm"
      variant="ghost"
      onClick={() => {
        const url = `${window.location.origin}/flows${search ? `?${search}` : ''}`;
        void navigator.clipboard?.writeText(url);
        toast.push('success', t('awsFlow.search.linkCopied'));
      }}
      data-testid="copy-link"
      title={t('awsFlow.search.copyLink')}
    >
      <LinkIcon size={13} /> {t('awsFlow.search.copyLink')}
    </Button>
  );
}
