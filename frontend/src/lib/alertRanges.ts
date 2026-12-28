// [help] Ranges of the alert rule and notification channel forms (backend AlertRuleCreate /
// WebhookConfig; settingsRanges.test.ts compares them): the forms' min / max and the (i) help.
export const ALERT_RANGES = {
  /** rule delay, seconds */
  delay_s: { min: 0, max: 86400, def: 0 },
  /** escalation after, minutes (backend escalation_after_s 60–604800) */
  escalation_after_min: { min: 1, max: 10080 },
  /** reminder interval, minutes (backend repeat_every_s 300–604800) */
  repeat_every_min: { min: 5, max: 10080 },
  /** webhook timeout, seconds */
  webhook_timeout_s: { min: 1, max: 60, def: 10 },
};
