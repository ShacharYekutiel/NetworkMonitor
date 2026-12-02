// [dash-D1] The text widget's Markdown is text only (architecture § IT.2.7).
import { describe, expect, it } from 'vitest';
import { dashMarkdownText, renderDashMarkdown } from './dashMarkdown';

describe('[dash-D1] text widget Markdown', () => {
  it('renders basic Markdown', () => {
    const html = renderDashMarkdown('# Title\n\n**bold** and *it*\n\n- a\n- b');
    expect(html).toContain('<h1 dir="auto">Title</h1>');
    expect(html).toContain('<strong>bold</strong>');
    expect(html).toContain('<li dir="auto">a</li>');
  });

  it('never passes HTML through', () => {
    const html = renderDashMarkdown(
      '<script>alert(1)</script>\n\n<img src=x onerror=alert(1)> <b>x</b>',
    );
    expect(html).not.toMatch(/<script|<img|<b>/);
    expect(html).toContain('&lt;script&gt;');
    expect(html).toContain('&lt;img src=x onerror=alert(1)&gt;');
  });

  it('links: http(s) only, with rel="noopener noreferrer" and a new tab', () => {
    const html = renderDashMarkdown('[docs](https://example.com/a?b=1) [x](http://h)');
    expect(html).toContain(
      '<a href="https://example.com/a?b=1" rel="noopener noreferrer" target="_blank" dir="ltr">docs</a>',
    );
    expect(html).toContain('href="http://h"');
  });

  it.each([
    'javascript:alert(1)',
    'JaVaScRiPt:alert(1)',
    'data:text/html;base64,PHNjcmlwdD4=',
    'vbscript:x',
    'file:///etc/passwd',
    '/relative',
    'mailto:a@b.c',
  ])('a %s link stays text', (url) => {
    const html = renderDashMarkdown(`[click](${url})`);
    expect(html).not.toContain('<a ');
    expect(html).toContain('[click]');
  });

  it('no autolinks (bare URLs and <url> stay text)', () => {
    const html = renderDashMarkdown('see https://example.com and <https://example.com>');
    expect(html).not.toContain('<a ');
  });

  it('images render as their alt text only (no request)', () => {
    const html = renderDashMarkdown('![the <b>logo</b>](https://example.com/x.png)');
    expect(html).not.toMatch(/<img|example\.com/);
    expect(html).toContain('the &lt;b&gt;logo&lt;/b&gt;');
  });

  it('plain text for the kiosk: no syntax, no links', () => {
    expect(dashMarkdownText('# Title\n\nSee [docs](https://x.io) **now**\n\n```\ncode\n```')).toBe(
      'Title\nSee docs now\ncode',
    );
    expect(dashMarkdownText('line 1\nline 2 ![alt](https://h/i.png)')).toBe('line 1\nline 2 alt');
    expect(dashMarkdownText('')).toBe('');
  });
});
