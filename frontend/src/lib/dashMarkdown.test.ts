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

  /** The rendered HTML parsed as a DOM, so the checks do not depend on how markup is spelled. */
  function dom(md: string): HTMLElement {
    const el = document.createElement('div');
    el.innerHTML = renderDashMarkdown(md);
    return el;
  }
  /** No executable or loading markup: no element other than Markdown's, no on* attribute, only http(s) hrefs. */
  function expectInert(el: HTMLElement) {
    const allowed = new Set([
      'P',
      'H1',
      'H2',
      'H3',
      'H4',
      'H5',
      'H6',
      'STRONG',
      'EM',
      'UL',
      'OL',
      'LI',
      'A',
      'CODE',
      'PRE',
      'BR',
      'HR',
      'BLOCKQUOTE',
      'DEL',
      'S',
    ]);
    for (const n of el.querySelectorAll('*')) {
      expect(allowed.has(n.tagName), n.tagName).toBe(true);
      for (const a of n.attributes) {
        expect(a.name.toLowerCase().startsWith('on'), a.name).toBe(false);
        if (a.name === 'href' || a.name === 'src') expect(a.value).toMatch(/^https?:\/\//i);
      }
    }
    expect(el.querySelector('script, img, iframe, object, embed, svg, style, link, b')).toBeNull();
  }

  it.each([
    '<script>alert(1)</script>',
    '<SCRIPT>alert(1)</SCRIPT>',
    '<ScRiPt>alert(1)</sCrIpT>',
    '<img src=x onerror=alert(1)>',
    '<IMG SRC=x ONERROR=alert(1)>',
    '<iMg sRc=x OnErRoR=alert(1)>',
    '<svg onload=alert(1)>',
    '<a href="javascript:alert(1)">x</a>',
    '<A HREF="JaVaScRiPt:alert(1)">x</A>',
    '<b>x</b> <iframe src="https://e.x"></iframe>',
    '[x](JaVaScRiPt:alert(1))',
    '[x](DATA:text/html;base64,PHNjcmlwdD4=)',
    '[x]( javascript:alert(1))',
    '![a](javascript:alert(1))',
  ])('never passes HTML or a script link through: %s', (src) => {
    const el = dom(`${src}\n\ntext after`);
    expectInert(el);
    expect(el.querySelector('a')).toBeNull();
    // raw markup stays visible as text
    if (src.startsWith('<')) expect(el.textContent).toContain(src.slice(0, 4));
  });

  it('links: http(s) only, with rel="noopener noreferrer" and a new tab', () => {
    const el = dom('[docs](https://example.com/a?b=1) [x](HTTP://h)');
    expectInert(el);
    const [a, b] = [...el.querySelectorAll('a')];
    expect([
      a.getAttribute('href'),
      a.getAttribute('rel'),
      a.getAttribute('target'),
      a.textContent,
    ]).toEqual(['https://example.com/a?b=1', 'noopener noreferrer', '_blank', 'docs']);
    expect(b?.getAttribute('href')?.toLowerCase()).toBe('http://h');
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
    const el = dom(`[click](${url})`);
    expect(el.querySelector('a')).toBeNull();
    expect(el.textContent).toContain('[click]');
  });

  it('no autolinks (bare URLs and <url> stay text)', () => {
    expect(dom('see https://example.com and <https://example.com>').querySelector('a')).toBeNull();
  });

  it('images render as their alt text only (no request)', () => {
    const el = dom('![the <b>logo</b>](https://example.com/x.png)');
    expectInert(el);
    expect(el.innerHTML).not.toContain('example.com');
    expect(el.textContent).toContain('the <b>logo</b>');
  });

  it('plain text for the kiosk: no syntax, no links', () => {
    expect(dashMarkdownText('# Title\n\nSee [docs](https://x.io) **now**\n\n```\ncode\n```')).toBe(
      'Title\nSee docs now\ncode',
    );
    expect(dashMarkdownText('line 1\nline 2 ![alt](https://h/i.png)')).toBe('line 1\nline 2 alt');
    expect(dashMarkdownText('')).toBe('');
  });
});
