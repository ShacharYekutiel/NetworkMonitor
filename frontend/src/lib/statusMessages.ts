// [1.11 F] The system's own sensor status messages and event texts in the viewer's language from
// their stable code (api.md § [1.11 F] "Message codes"): `Sensor.status_message_code`,
// `Event.message_code` and the dashboard / home rows' `message_code` = `{code, params}`. The
// stored English text stays the API's `message` (notifications, exports); the code is read back
// from it by the server, so rows written before 1.11 render too. The texts are
// `statusMessages.<code>` (en / he); their English equals the server's text exactly (a backend
// test compares them), and a code is used only while its English IS the shown message: a live
// update that changes the message before its code follows shows the message as it is.
import type { TFunction } from 'i18next';

export type MessageCode = { code: string; params?: Record<string, unknown> | null };

/** The separator of a summary's parts (as the server joins them). */
const SEP: Record<string, string> = { include_summary: '; ' };
/** Parameters that are themselves names to translate: `statusMessages.<map>.<value>`. */
const NAMED: Record<string, string> = {
  resource_type: 'cloudNoun',
  collector: 'collectorName',
  cloud_type: 'cloudType',
};

export function isMessageCode(v: unknown): v is MessageCode {
  return !!v && typeof v === 'object' && typeof (v as MessageCode).code === 'string';
}

/** Names from the device or the cloud (Latin text) inside a right-to-left sentence: wrapped in
 *  first-strong isolates so "ב-core-sw: 1 נוספו" keeps its order. Never in English, whose text
 *  must equal the stored message. */
const ISOLATE = [
  'template',
  'device',
  'name',
  'names',
  'resource',
  'account',
  'label',
  'state',
  'provider',
  'type',
  // [1.11 F] the cloud layer's events: resource ids, setting keys, object keys, AWS codes
  'id',
  'key',
  'object',
  'code',
  'reasons',
];

function render(t: TFunction, c: MessageCode, rtl = false): string | null {
  const key = `statusMessages.${c.code}`;
  const params: Record<string, unknown> = { ...(c.params ?? {}) };
  if (Array.isArray(params.parts)) {
    const parts = (params.parts as unknown[]).map((p) =>
      isMessageCode(p) ? render(t, p, rtl) : null,
    );
    if (parts.some((p) => p === null)) return null;
    params.parts = parts.join(SEP[c.code] ?? ', ');
  }
  for (const [name, map] of Object.entries(NAMED)) {
    const v = params[name];
    if (typeof v === 'string') params[name] = t(`statusMessages.${map}.${v}`, { defaultValue: v });
  }
  if (rtl) {
    for (const name of ISOLATE) {
      const v = params[name];
      if (typeof v === 'string' && v) params[name] = `\u2068${v}\u2069`;
    }
  }
  const out = t(key, { ...params, defaultValue: '' });
  return typeof out === 'string' && out ? out : null;
}

/**
 * `message` in the language of `t` from its code, or null (no code, an unknown code, or a code
 * whose English is not the message: the caller shows the message).
 */
export function codeText(
  t: TFunction,
  en: TFunction,
  message: string | null | undefined,
  code: MessageCode | null | undefined,
  /** the language of `t` is right-to-left (names are then isolated) */
  rtl = false,
): string | null {
  if (!isMessageCode(code) || typeof message !== 'string' || !message) return null;
  if (render(en, code) !== message) return null;
  return render(t, code, rtl);
}
