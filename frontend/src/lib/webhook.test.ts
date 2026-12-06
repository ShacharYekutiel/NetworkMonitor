import { describe, expect, it } from 'vitest';
import { storedHeadersText, webhookHeadersInput, webhookUrlError } from './webhook';

describe('[1.8.1] write-only webhook channel', () => {
  it('requires the URL only when nothing is stored', () => {
    expect(webhookUrlError('', true)).toBe('validation.required');
    expect(webhookUrlError('', false)).toBeNull();
    expect(webhookUrlError('ftp://x', false)).toBe('webhook.urlInvalid');
    expect(webhookUrlError('https://hooks.example.net/a?b=c', true)).toBeNull();
    expect(webhookUrlError('http://10.0.0.5:8080/x', true)).toBeNull();
  });

  it('shows stored header names without values', () => {
    expect(storedHeadersText({ Authorization: null, 'X-Team': null })).toBe(
      'Authorization:\nX-Team:',
    );
    expect(storedHeadersText(null)).toBe('');
  });

  it('keeps a stored header with an empty value, replaces, drops and flags new empty ones', () => {
    const r = webhookHeadersInput('authorization:\nX-New: 1\nX-Empty:\nnot a header', {
      Authorization: null,
      'X-Gone': null,
    });
    expect(r.headers).toEqual({ Authorization: null, 'X-New': '1' });
    expect(r.missing).toEqual(['X-Empty']);
  });
});
