// [dash-D1] The `text` widget's Markdown (architecture § IT.2.7): markdown-it with `html: false`,
// `linkify: false`, images rendered as their alt text, links only `http:` / `https:` (anything
// else stays text) with rel="noopener noreferrer" target="_blank". The source never reaches the
// DOM as HTML: markdown-it escapes every character of it.
import MarkdownIt from 'markdown-it';

const md = new MarkdownIt('default', {
  html: false,
  linkify: false,
  typographer: false,
  breaks: true,
});
md.disable(['html_inline', 'html_block', 'autolink']);
md.validateLink = (url: string) => /^https?:\/\/[^\s<>"'`\\]+$/i.test(url.trim());

const escapeHtml = md.utils.escapeHtml;

// images: the alt text only (no request to any address written in a dashboard)
md.renderer.rules.image = (tokens, idx) => escapeHtml(tokens[idx].content);

md.renderer.rules.link_open = (tokens, idx, options, _env, self) => {
  tokens[idx].attrSet('rel', 'noopener noreferrer');
  tokens[idx].attrSet('target', '_blank');
  tokens[idx].attrSet('dir', 'ltr');
  return self.renderToken(tokens, idx, options);
};

for (const name of ['paragraph_open', 'list_item_open', 'heading_open', 'blockquote_open']) {
  md.renderer.rules[name] = (tokens, idx, options, _env, self) => {
    tokens[idx].attrSet('dir', 'auto');
    return self.renderToken(tokens, idx, options);
  };
}

/** The widget's HTML (safe: escaped text and the whitelisted tags of CommonMark only). */
export function renderDashMarkdown(src: string): string {
  return md.render(src ?? '');
}

/** Kiosk / plain rendering: the text without Markdown syntax and without links. */
export function dashMarkdownText(src: string): string {
  const tokens = md.parse(src ?? '', {});
  const out: string[] = [];
  for (const t of tokens) {
    if (t.type === 'inline')
      out.push(
        (t.children ?? [])
          .map((c) =>
            c.type === 'text' || c.type === 'code_inline'
              ? c.content
              : c.type === 'image'
                ? c.content
                : c.type === 'softbreak' || c.type === 'hardbreak'
                  ? '\n'
                  : '',
          )
          .join(''),
      );
    else if (t.type === 'fence' || t.type === 'code_block') out.push(t.content.replace(/\n$/, ''));
  }
  return out.join('\n');
}
