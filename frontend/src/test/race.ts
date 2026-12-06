// Test helper (Vitest only): reproduce "a click right after an asynchronous state change".
//
// When state arrives outside a user event (a query or mutation answer, a live refresh), React
// commits the DOM and runs passive effects in a later task. `useMutation` hands its observer a new
// `mutationFn` only in such an effect, so a `mutationFn` that reads render state still holds the
// previous render's values in between. A MutationObserver callback runs right after the commit,
// before those effects: clicking from there hits that window every time, not only under CI load.

/**
 * Arm before triggering the asynchronous change: as soon as `ready()` holds after a DOM change,
 * `target()` is clicked (native click, outside `act`) and the promise resolves.
 */
export function clickWhenReady(
  ready: () => boolean,
  target: () => HTMLElement,
  root: Node = document.body,
): Promise<void> {
  return new Promise((resolve) => {
    const mo = new MutationObserver(() => {
      if (!ready()) return;
      mo.disconnect();
      target().click();
      resolve();
    });
    mo.observe(root, { childList: true, subtree: true, attributes: true, characterData: true });
  });
}
