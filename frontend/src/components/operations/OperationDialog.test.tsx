// [ops] useOperationDialog: one request_id per confirm (kept for a retry after an error, new after
// a start), the finish work runs once.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { mockFetch, Wrap } from '../../test/v13';
import { mkOp, opsRoutes } from '../../test/opsFixtures';
import { DialogProgress, useOperationDialog } from './OperationDialog';

afterEach(() => vi.unstubAllGlobals());

function Probe({ onFinished }: { onFinished: () => void }) {
  const d = useOperationDialog(true, onFinished);
  return (
    <div>
      <button onClick={() => d.run('sensors.bulk_delete', { sensor_ids: [1] })}>go</button>
      <DialogProgress dialog={d} onClose={() => undefined} resultText={() => 'done-text'} />
    </div>
  );
}

describe('[ops] useOperationDialog', () => {
  it('retries with the same request_id, then a new one; finish runs once', async () => {
    let n = 0;
    const op = mkOp(5, 'sensors.bulk_delete');
    const calls = mockFetch((m, url) => {
      if (m === 'POST' && url === '/api/operations' && ++n === 1)
        return { status: 503, body: { error: { code: 'internal_error', message: 'x' } } };
      return opsRoutes(op)(m, url);
    });
    const onFinished = vi.fn();
    render(
      <Wrap>
        <Probe onFinished={onFinished} />
      </Wrap>,
    );
    fireEvent.click(screen.getByText('go'));
    await waitFor(() => expect(n).toBe(1));
    fireEvent.click(screen.getByText('go'));
    expect(await screen.findByText('done-text')).toBeTruthy();
    await waitFor(() => expect(onFinished).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByText('go'));
    await waitFor(() => expect(n).toBe(3));
    const ids = calls
      .filter((c) => c.url === '/api/operations')
      .map((c) => (c.body as { request_id: string }).request_id);
    expect(ids[0]).toBe(ids[1]);
    expect(ids[2]).not.toBe(ids[1]);
  });
});

describe('[ops] R5: too many active operations', () => {
  it('the dialog shows the refusal in words', async () => {
    mockFetch((m, url) =>
      m === 'POST' && url === '/api/operations'
        ? {
            status: 409,
            body: {
              error: {
                code: 'too_many_operations',
                message: 'too many',
                details: [{ max: 20, active: 20 }],
              },
            },
          }
        : undefined,
    );
    function ErrProbe() {
      const d = useOperationDialog(true);
      return (
        <div>
          <button onClick={() => d.run('sensors.bulk_delete', { sensor_ids: [1] })}>go</button>
          <span data-testid="err">{d.shownError?.message}</span>
        </div>
      );
    }
    render(
      <Wrap>
        <ErrProbe />
      </Wrap>,
    );
    fireEvent.click(screen.getByText('go'));
    await waitFor(() => expect(screen.getByTestId('err').textContent).toMatch(/active operations/));
    expect(screen.getByTestId('err').textContent).not.toBe('too many');
  });
});
