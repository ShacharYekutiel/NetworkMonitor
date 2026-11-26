import { describe, expect, it } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import '../i18n';
import { Modal } from './ui';

function Harness({ autoFocus }: { autoFocus: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        opener
      </button>
      <Modal open={open} title="Edit" onClose={() => setOpen(false)}>
        <input aria-label="name" autoFocus={autoFocus} />
      </Modal>
    </>
  );
}

describe('[1.6.0] Modal returns focus to the element it was opened from', () => {
  it.each([true, false])('with a field that has autoFocus: %s', (autoFocus) => {
    render(<Harness autoFocus={autoFocus} />);
    const opener = screen.getByRole('button', { name: 'opener' });
    act(() => opener.focus());
    fireEvent.click(opener);
    expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'name' }));
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(opener);
  });
});
