// [1.8.1] "Also revoke API tokens" (docs/api.md [1.8.1] Auth): a password change, an admin password
// reset and "sign out everywhere" end the user's API tokens too, unless this is unchecked.
import { useTranslation } from 'react-i18next';
import type { ApiToken } from '../api/types';
import { CHECKBOX } from './kit';
import { HelpTip, useHelpFieldId } from './HelpTip';

/** Active API tokens of a user in a token list (undefined while unknown). */
export function activeTokenCount(
  items: ApiToken[] | undefined,
  userId?: number,
): number | undefined {
  if (!items) return undefined;
  return items.filter((x) => x.state === 'active' && (userId === undefined || x.user_id === userId))
    .length;
}

export function RevokeTokensCheckbox({
  checked,
  onChange,
  count,
  disabled,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  /** active API tokens of the user, when known */
  count?: number;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const helpId = useHelpFieldId();
  const box = (
    <label
      className="flex min-w-0 cursor-pointer items-start gap-2.5 text-[14.5px]"
      data-testid="revoke-api-tokens"
    >
      <input
        id={helpId}
        type="checkbox"
        className={`${CHECKBOX} mt-0.5 shrink-0`}
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="grid min-w-0 gap-0.5">
        <span className="font-medium">{t('revokeTokens.label')}</span>
        <span className="text-[13px] text-ink-muted">{t('revokeTokens.why')}</span>
        {count !== undefined && (
          <span className="text-[13px] text-ink-muted" data-testid="revoke-api-tokens-count">
            {count === 0
              ? t('revokeTokens.none')
              : t(checked ? 'revokeTokens.count' : 'revokeTokens.countKept', { count })}
          </span>
        )}
      </span>
    </label>
  );
  if (!helpId) return box;
  return (
    <span className="flex items-start gap-1">
      {box}
      <HelpTip
        helpKey="help.account.revokeTokens"
        fieldId={helpId}
        label={t('revokeTokens.label')}
      />
    </span>
  );
}
