import { describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import '../i18n';
import { Modal, ModalActions } from './ui';

function LongForm({ onSubmit }: { onSubmit: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        opener
      </button>
      <Modal open={open} title="Long form" onClose={() => setOpen(false)} testId="long">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            onSubmit();
            setOpen(false);
          }}
        >
          {Array.from({ length: 30 }, (_, i) => (
            <input key={i} aria-label={`field ${i}`} />
          ))}
          <ModalActions>
            <button type="button" onClick={() => setOpen(false)}>
              Cancel
            </button>
            <button type="submit">Save</button>
          </ModalActions>
        </form>
      </Modal>
    </>
  );
}

describe('[1.7.0] dialog actions stay visible on long forms', () => {
  it('the body scrolls inside a dialog bounded by the viewport; header and footer do not shrink', () => {
    render(
      <Modal open title="T" onClose={() => {}} footer={<button type="button">OK</button>}>
        <p>body</p>
      </Modal>,
    );
    const dialog = screen.getByRole('dialog');
    expect(dialog.className).toMatch(/\bflex\b/);
    expect(dialog.className).toContain('flex-col');
    expect(dialog.className).toContain('max-h-[calc(100dvh-8vh-1.5rem)]');
    const body = dialog.querySelector('[data-modal-body]')!;
    expect(body.className).toContain('overflow-y-auto');
    expect(body.className).toContain('min-h-0');
    expect(body.className).toContain('flex-1');
    const footer = dialog.querySelector('[data-modal-footer]')!;
    expect(footer.className).toContain('shrink-0');
    expect(body.contains(footer)).toBe(false);
    expect(dialog.querySelector('header')!.className).toContain('shrink-0');
  });

  it('ModalActions is a sticky bar at the bottom of the scrolling body, inside the form', () => {
    const onSubmit = vi.fn();
    render(<LongForm onSubmit={onSubmit} />);
    fireEvent.click(screen.getByRole('button', { name: 'opener' }));
    const save = screen.getByRole('button', { name: 'Save' });
    const bar = save.closest('[data-modal-actions]') as HTMLElement;
    expect(bar).not.toBeNull();
    expect(bar.className).toContain('sticky');
    expect(bar.className).toContain('-bottom-4');
    expect(bar.className).toContain('bg-surface');
    expect(bar.closest('[data-modal-body]')).not.toBeNull();
    expect(bar.closest('form')).not.toBeNull();
    expect(bar.parentElement!.lastElementChild).toBe(bar);
    // default layout of the old action rows
    expect(bar.className).toContain('justify-end');
  });

  it('a custom layout replaces the default one', () => {
    render(
      <Modal open title="T" onClose={() => {}}>
        <ModalActions className="flex flex-wrap gap-4">
          <button type="button">A</button>
        </ModalActions>
      </Modal>,
    );
    const bar = screen.getByRole('button', { name: 'A' }).parentElement!;
    expect(bar.className).toContain('flex-wrap');
    expect(bar.className).not.toContain('justify-end');
    expect(bar.className).toContain('sticky');
  });

  it('submit from the sticky bar works and focus returns to the opener', () => {
    const onSubmit = vi.fn();
    render(<LongForm onSubmit={onSubmit} />);
    const opener = screen.getByRole('button', { name: 'opener' });
    act(() => opener.focus());
    fireEvent.click(opener);
    expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'field 0' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it('Cancel in the sticky bar closes and returns focus too', () => {
    render(<LongForm onSubmit={() => {}} />);
    const opener = screen.getByRole('button', { name: 'opener' });
    act(() => opener.focus());
    fireEvent.click(opener);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(opener);
  });
});
