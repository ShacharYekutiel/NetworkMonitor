// [ops] /templates?walk=:id: the walk result, and "Draft a template from this walk" opens the wizard
// on its walk step with that walk (the draft request carries its id).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../i18n';
import { mockFetch, Wrap } from '../test/v13';
import { TemplateDraftWizard } from '../components/assistant/TemplateDraftWizard';
import { WalkResultDialog } from './TemplatesPage';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const walk = (status: string) => ({
  id: 5,
  device_id: 7,
  status,
  subtrees: ['system'],
  counts: { system: 12 },
  total: 12,
  outcomes: [],
  error_code: null,
  error: null,
  started_at: '2026-12-03T08:00:00Z',
  finished_at: status === 'running' ? null : '2026-12-03T08:01:00Z',
});

describe('[ops] walk result from My operations', () => {
  it('offers the draft for an ok walk only', async () => {
    mockFetch((_m, url) =>
      url.startsWith('/api/assistant/template-drafts/walks/5')
        ? { status: 200, body: walk('ok') }
        : undefined,
    );
    const onDraft = vi.fn();
    render(
      <Wrap>
        <WalkResultDialog id={5} onClose={() => undefined} onDraft={onDraft} />
      </Wrap>,
    );
    fireEvent.click(await screen.findByTestId('walk-draft'));
    expect(onDraft).toHaveBeenCalled();
  });

  it('no draft for a failed walk', async () => {
    mockFetch((_m, url) =>
      url.startsWith('/api/assistant/template-drafts/walks/5')
        ? { status: 200, body: walk('failed') }
        : undefined,
    );
    render(
      <Wrap>
        <WalkResultDialog id={5} onClose={() => undefined} onDraft={() => undefined} />
      </Wrap>,
    );
    await screen.findByTestId('walk-status');
    expect(screen.queryByTestId('walk-draft')).toBeNull();
  });

  it('the wizard opens on the walk step and drafts from that walk', async () => {
    const calls = mockFetch((m, url) => {
      if (url.startsWith('/api/assistant/template-drafts/walks/5'))
        return { status: 200, body: walk('ok') };
      if (m === 'POST' && url === '/api/assistant/template-drafts')
        return { status: 200, body: { cannot_draft: { reason: 'x' } } };
      return undefined;
    });
    render(
      <Wrap>
        <TemplateDraftWizard initialWalkId={5} onClose={() => undefined} />
      </Wrap>,
    );
    await screen.findByTestId('walk-status');
    const draft = screen.getByTestId('draft-template');
    await waitFor(() => expect(draft).toBeEnabled());
    fireEvent.click(draft);
    await waitFor(() =>
      expect(calls.find((c) => c.url === '/api/assistant/template-drafts')?.body).toMatchObject({
        walk_id: 5,
      }),
    );
  });
});
