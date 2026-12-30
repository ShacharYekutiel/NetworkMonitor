// [1.10] *Limits* of the AWS inventory card: every global `cloud_inventory_*` / `aws_*_days` setting
// with its range and default, and the AWS tag keys kept with each resource (one per line).
// Saved through PUT /api/settings (only the changed keys).
import { type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import type { Settings, SettingsInput } from '../../api/types';
import {
  INVENTORY_LIMITS,
  splitTagKeys,
  tagKeysError,
  TAG_KEYS_MAX,
  ZERO_UNLIMITED,
  type InventoryLimitDef,
} from '../../lib/awsInventory';
import { useSettingsForm } from '../features/common';
import { ServerChangeNotice } from '../ServerChangeNotice';
import { Button, ErrorBox, Field, Input, Textarea, cx } from '../ui';

type LimitsForm = { nums: Record<string, string>; tagKeys: string };

function settingValue(s: Settings, k: string): unknown {
  return (s as unknown as Record<string, unknown>)[k];
}

function toForm(s: Settings): LimitsForm {
  const nums: Record<string, string> = {};
  for (const d of INVENTORY_LIMITS) {
    const v = settingValue(s, d.key);
    nums[d.key] = String(typeof v === 'number' ? v : d.def);
  }
  const tags = settingValue(s, 'cloud_inventory_tag_keys');
  return {
    nums,
    tagKeys: Array.isArray(tags) ? (tags as unknown[]).map(String).join('\n') : '',
  };
}

function numOk(raw: string, d: InventoryLimitDef): boolean {
  if (!/^\d+$/.test(raw.trim())) return false;
  const n = Number(raw);
  return n >= d.min && n <= d.max;
}

export function AwsInventoryLimits({ settings }: { settings: Settings }) {
  const { t, i18n } = useTranslation();
  const { form, save, submit } = useSettingsForm(settings, toForm);
  const v = form.values;
  const set = form.setValues;
  const fmt = (n: number) => n.toLocaleString(i18n.language);
  const bad = Object.fromEntries(
    INVENTORY_LIMITS.map((d) => [d.key, !numOk(v.nums[d.key] ?? '', d)]),
  );
  const tagErr = tagKeysError(splitTagKeys(v.tagKeys));
  const invalid = Object.values(bad).some(Boolean) || !!tagErr;
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (invalid) return;
    submit(
      (x) =>
        ({
          ...Object.fromEntries(INVENTORY_LIMITS.map((d) => [d.key, Number(x.nums[d.key])])),
          cloud_inventory_tag_keys: splitTagKeys(x.tagKeys),
        }) as unknown as SettingsInput,
    );
  };
  return (
    <form onSubmit={onSubmit} className="space-y-4" data-testid="inv-limits">
      <ServerChangeNotice form={form} />
      <p className="text-xs text-ink-muted">{t('awsInventory.limits.intro')}</p>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {INVENTORY_LIMITS.map((d) => (
          <Field
            key={d.key}
            label={t(`awsInventory.limit.${d.key}.label`)}
            help={`help.awsInventory.${d.key}`}
            hint={
              <>
                <span className={cx('block', bad[d.key] && 'text-status-down')}>
                  {t('awsInventory.limits.range', {
                    min: fmt(d.min),
                    max: fmt(d.max),
                    def: fmt(d.def),
                  })}
                  {ZERO_UNLIMITED.has(d.key) && ` · ${t('awsInventory.limits.zeroUnlimited')}`}
                </span>
                <span className="block">{t(`awsInventory.limit.${d.key}.reason`)}</span>
              </>
            }
          >
            <Input
              type="number"
              min={d.min}
              max={d.max}
              step={1}
              value={v.nums[d.key] ?? ''}
              onChange={(e) => set((x) => ({ ...x, nums: { ...x.nums, [d.key]: e.target.value } }))}
              dir="ltr"
              aria-invalid={bad[d.key]}
              data-testid={`inv-limit-${d.key}`}
            />
          </Field>
        ))}
      </div>
      <Field
        label={t('awsInventory.limits.tagKeys')}
        help="help.awsInventory.cloud_inventory_tag_keys"
        hint={
          tagErr ? (
            <span className="text-status-down" data-error="tag_keys">
              {t(`awsInventory.err.${tagErr}`, { max: TAG_KEYS_MAX })}
            </span>
          ) : (
            t('awsInventory.limits.tagKeysHint', { max: TAG_KEYS_MAX })
          )
        }
      >
        <Textarea
          value={v.tagKeys}
          rows={4}
          onChange={(e) => set((x) => ({ ...x, tagKeys: e.target.value }))}
          dir="ltr"
          spellCheck={false}
          placeholder={'Name\nEnvironment\nOwner'}
          className="font-mono text-[12px]"
          aria-invalid={!!tagErr}
          data-testid="inv-tag-keys"
        />
      </Field>
      <ErrorBox error={save.error} />
      <div className="flex justify-end">
        <Button type="submit" variant="primary" busy={save.isPending} disabled={invalid}>
          {t('common.save')}
        </Button>
      </div>
    </form>
  );
}
