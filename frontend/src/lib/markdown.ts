// [3b] Safe Markdown for AI-written text (architecture § 14.5): markdown-it with HTML disabled, no
// images, no autolinks, links only for validated `nm:` refs (other links stay plain text).
import MarkdownIt from 'markdown-it';
import type { AssistantSource } from '../api/types';
import { isTableRef, resolveNmLink } from './assistant';

export type RenderOpts = {
  /** refs seen in tool results so far (streaming); null/undefined = trust the stored message */
  allowedRefs?: ReadonlySet<string> | null;
  sources?: AssistantSource[];
  /** [1.8.0] the stored answer's id: each Markdown table without a data link under it gets an
   *  "as shown in the chat" download slot (`data-nm-export="shown"`) */
  exportMessageId?: number | null;
};

type Env = RenderOpts & { __nm?: true };

const md = new MarkdownIt('default', {
  html: false,
  linkify: false,
  typographer: false,
  breaks: false,
});
md.disable(['image', 'autolink', 'html_inline', 'html_block']);
// Only nm: links are parsed as links; everything else stays text.
md.validateLink = (url: string) => /^nm:[a-z][a-z-]*\/[^\s<>"'`\\]{1,400}$/i.test(url);
md.normalizeLink = (url: string) => url.trim();
md.normalizeLinkText = (s: string) => s;

const escapeHtml = md.utils.escapeHtml;

/** Addresses, MACs and OIDs keep LTR inside RTL text. */
const LTR_RE =
  /\b(?:(?:\d{1,3}\.){3}\d{1,3}(?:\/\d{1,2})?|(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}|\d+(?:\.\d+){5,}|IP-\d+)\b/gi;
function textWithLtr(s: string): string {
  let out = '';
  let last = 0;
  for (const m of s.matchAll(LTR_RE)) {
    out += escapeHtml(s.slice(last, m.index)) + `<span dir="ltr">${escapeHtml(m[0])}</span>`;
    last = (m.index ?? 0) + m[0].length;
  }
  return out + escapeHtml(s.slice(last));
}

md.renderer.rules.text = (tokens, idx) => textWithLtr(tokens[idx].content);
md.renderer.rules.code_inline = (tokens, idx) =>
  `<code dir="ltr">${escapeHtml(tokens[idx].content)}</code>`;
md.renderer.rules.code_block = (tokens, idx) =>
  `<pre dir="ltr"><code>${escapeHtml(tokens[idx].content)}</code></pre>\n`;
md.renderer.rules.fence = (tokens, idx) =>
  `<pre dir="ltr"><code>${escapeHtml(tokens[idx].content)}</code></pre>\n`;

for (const name of [
  'paragraph_open',
  'list_item_open',
  'heading_open',
  'th_open',
  'td_open',
  'blockquote_open',
]) {
  const prev = md.renderer.rules[name];
  md.renderer.rules[name] = (tokens, idx, options, env, self) => {
    tokens[idx].attrSet('dir', 'auto');
    return prev ? prev(tokens, idx, options, env, self) : self.renderToken(tokens, idx, options);
  };
}

// Links: resolve nm: refs; unresolvable ones render as their text only.
md.core.ruler.push('nm_links', (state) => {
  const env = state.env as Env;
  for (const block of state.tokens) {
    if (block.type !== 'inline' || !block.children) continue;
    const kids = block.children;
    const stack: (boolean | 'table')[] = [];
    for (const tok of kids) {
      if (stack.at(-1) === 'table' && tok.type !== 'link_close') {
        // the label of a table link: the download control replaces it
        tok.type = 'text';
        tok.tag = '';
        tok.content = '';
        tok.attrs = null;
        continue;
      }
      if (tok.type === 'link_open') {
        const href = String(tok.attrGet('href') ?? '');
        // [1.8.0] `[Download](nm:table/<message>/<seq>)` → a download slot (Excel / CSV)
        const ref = href.toLowerCase().startsWith('nm:') ? href.slice(3) : '';
        if (isTableRef(ref) && (!env.allowedRefs || env.allowedRefs.has(ref))) {
          tok.type = 'nm_table';
          tok.tag = '';
          tok.attrs = null;
          tok.meta = { ref };
          stack.push('table');
          continue;
        }
        const tgt = resolveNmLink(href, { allowedRefs: env.allowedRefs, sources: env.sources });
        if (!tgt) {
          tok.type = 'text';
          tok.tag = '';
          tok.content = '';
          tok.attrs = null;
          stack.push(false);
          continue;
        }
        tok.attrs = [['href', tgt.href]];
        if (tgt.kind === 'internal') tok.attrSet('data-nm', '1');
        else {
          tok.attrSet('target', '_blank');
          tok.attrSet('rel', 'noopener noreferrer nofollow');
        }
        stack.push(true);
      } else if (tok.type === 'link_close') {
        const ok = stack.pop();
        if (ok !== true) {
          tok.type = 'text';
          tok.tag = '';
          tok.content = '';
        }
      }
    }
  }
  return true;
});

md.renderer.rules.nm_table = (tokens, idx) =>
  `<span class="nm-export" data-nm-export="data" data-ref="${escapeHtml(String(tokens[idx].meta?.ref ?? ''))}"></span>`;
md.renderer.rules.nm_shown_export = (tokens, idx) =>
  `<div class="nm-export" data-nm-export="shown" data-index="${Number(tokens[idx].meta?.index ?? 0)}"></div>\n`;

type Tok = { type: string; children?: Tok[] | null } | undefined;
const hasTableLink = (t: Tok) =>
  t?.type === 'inline' && !!t.children?.some((c) => c?.type === 'nm_table');

// [1.8.0] Markdown tables: count them in document order (the server's index) and add an "as
// shown" download slot after each one that has no data link right below it.
md.core.ruler.push('nm_tables', (state) => {
  const env = state.env as Env;
  if (env.exportMessageId == null) return true;
  const toks = state.tokens;
  let index = 0;
  for (let i = 0; i < toks.length; i++) {
    if (toks[i].type !== 'table_open') continue;
    const k = index++;
    let j = i;
    while (j < toks.length && toks[j].type !== 'table_close') j++;
    // the data link is written directly under its table (system prompt); one link binds one
    // table, so a table right after a link paragraph still gets its own "as shown" control
    const bound = hasTableLink(toks[j + 2]);
    if (!bound && j < toks.length) {
      const slot = new state.Token('nm_shown_export', '', 0);
      slot.block = true;
      slot.meta = { index: k };
      toks.splice(j + 1, 0, slot);
    }
    i = j;
  }
  return true;
});

/** HTML of an AI answer; safe to put into innerHTML (no raw HTML, no images, no foreign links). */
export function renderAnswer(src: string, opts: RenderOpts = {}): string {
  return md.render(src ?? '', { ...opts, __nm: true } as Env);
}
