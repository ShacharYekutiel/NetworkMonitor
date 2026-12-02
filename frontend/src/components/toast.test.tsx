// [1.8.1] the shared toast: text only as before; an optional action runs and closes the toast.
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { ToastProvider, useToast } from './toast';

function Pusher({ action }: { action?: () => void }) {
  const toast = useToast();
  return (
    <button
      type="button"
      onClick={() =>
        toast.push('success', 'Saved.', action ? { label: 'Open', onClick: action } : undefined)
      }
    >
      push
    </button>
  );
}

describe('toast', () => {
  it('without an action: text only (unchanged)', () => {
    render(
      <ToastProvider>
        <Pusher />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByText('push'));
    expect(screen.getByRole('status')).toHaveTextContent('Saved.');
    expect(screen.queryByTestId('toast-action')).toBeNull();
  });

  it('with an action: a button that runs it and closes the toast', () => {
    const go = vi.fn();
    render(
      <ToastProvider>
        <Pusher action={go} />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByText('push'));
    fireEvent.click(screen.getByTestId('toast-action'));
    expect(go).toHaveBeenCalledOnce();
    expect(screen.queryByRole('status')).toBeNull();
  });
});
