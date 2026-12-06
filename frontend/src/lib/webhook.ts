// [1.8.1] Webhook channel secrets are write-only (docs/api.md [1.8.1] Webhook channel secrets):
// responses carry url: null, url_set, url_host and the header NAMES (values null). Pure helpers.
import { urlHost } from './teams';

/** null when OK, else an i18n key. `required` on create (a stored URL is kept on edit). */
export function webhookUrlError(url: string, required: boolean): string | null {
  const v = url.trim();
  if (!v) return required ? 'validation.required' : null;
  if (v.length > 2048) return 'webhook.urlLong';
  if (!/^https?:\/\//i.test(v) || !urlHost(v)) return 'webhook.urlInvalid';
  return null;
}

/** The edit text of the stored headers: one "Name:" line each, the value left empty (= keep). */
export function storedHeadersText(headers: Record<string, unknown> | null | undefined): string {
  return Object.keys(headers ?? {})
    .map((k) => `${k}:`)
    .join('\n');
}

/**
 * The request `headers` from the edit text. A stored header with an empty value keeps its stored
 * value (null); a value replaces it; a line removed deletes the header. `missing`: new header
 * names without a value (the server would answer 422).
 */
export function webhookHeadersInput(
  text: string,
  stored: Record<string, unknown> | null | undefined,
): { headers: Record<string, string | null>; missing: string[] } {
  const known = new Map(Object.keys(stored ?? {}).map((k) => [k.toLowerCase(), k]));
  const headers: Record<string, string | null> = {};
  const missing: string[] = [];
  for (const line of text.split('\n')) {
    const i = line.indexOf(':');
    if (i <= 0) continue;
    const k = line.slice(0, i).trim();
    if (!k) continue;
    const v = line.slice(i + 1).trim();
    if (v) headers[k] = v;
    else if (known.has(k.toLowerCase())) headers[known.get(k.toLowerCase())!] = null;
    else missing.push(k);
  }
  return { headers, missing };
}
