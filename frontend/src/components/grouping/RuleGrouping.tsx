// [grouping] Alert rule form: "Grouping" — Default (global: Wait) / Wait / Immediate — with the
// computed sentence on when the first message about a device goes out (alert-grouping.md F4).
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../../api/endpoints';
import { GROUPING_MODES, type GroupingMode } from '../../api/types';
import { firstMessage, firstMessageText } from '../../lib/grouping';
import { Field, Select } from '../ui';

export function RuleGroupingField({
  value,
  onChange,
  delayS,
}: {
  value: GroupingMode | null;
  onChange: (v: GroupingMode | null) => void;
  delayS: number;
}) {
  const { t } = useTranslation();
  // admins only (the rule form is): the global mode and window for the sentence
  const settings = useQuery({ queryKey: qk.settings, queryFn: endpoints.settings });
  const s = settings.data;
  const globalMode: GroupingMode = s?.alert_grouping_mode ?? 'wait';
  const windowS = s?.alert_grouping_window_s ?? 30;
  const enabled = s?.alert_grouping_enabled ?? true;
  const n = s?.alert_grouping_min_sensors ?? 3;
  const sentence = firstMessageText(t, firstMessage({ delayS, mode: value, globalMode, windowS }));
  return (
    <Field
      label={t('groupingRule.label')}
      help="help.alertRule.grouping"
      hint={
        <span className="grid gap-0.5" data-testid="rule-grouping-sentence">
          <span className="font-medium text-ink">{sentence}</span>
          <span>{t('groupingRule.mayDiffer', { n })}</span>
          {!enabled && <span className="text-status-warning">{t('groupingRule.globalOff')}</span>}
        </span>
      }
    >
      <Select
        value={value ?? ''}
        data-testid="rule-grouping-mode"
        onChange={(e) => onChange((e.target.value || null) as GroupingMode | null)}
      >
        <option value="">
          {t('groupingRule.default', { mode: t(`groupingSettings.modeValue.${globalMode}`) })}
        </option>
        {GROUPING_MODES.map((m) => (
          <option key={m} value={m}>
            {t(`groupingSettings.modeValue.${m}`)}
          </option>
        ))}
      </Select>
    </Field>
  );
}
