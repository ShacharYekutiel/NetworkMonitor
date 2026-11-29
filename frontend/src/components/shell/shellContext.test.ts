import { afterEach, describe, expect, it } from 'vitest';
import { focusMenuButton } from './shellContext';

function page() {
  document.body.innerHTML = `
    <header><button id="other">x</button><button aria-controls="nm-menu" data-testid="menu-button">☰</button></header>
    <aside id="nm-menu"><a href="/devices/1" id="item">dev</a></aside>
    <main><button id="outside">y</button></main>`;
  return (id: string) => document.getElementById(id) as HTMLElement;
}

describe('[1.7.0] focus leaves the closing menu sheet for the ☰ button', () => {
  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('moves focus from an item in the sheet to the button that controls it', () => {
    const $ = page();
    $('item').focus();
    expect(focusMenuButton('nm-menu')).toBe(true);
    expect(document.activeElement).toBe(document.querySelector('[data-testid=menu-button]'));
  });

  it('leaves focus alone when it is not inside the sheet (dialogs opened elsewhere)', () => {
    const $ = page();
    $('outside').focus();
    expect(focusMenuButton('nm-menu')).toBe(false);
    expect(document.activeElement).toBe($('outside'));
    document.body.focus();
    expect(focusMenuButton('missing')).toBe(false);
  });
});
