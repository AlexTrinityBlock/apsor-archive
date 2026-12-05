/**
 * Focus after an approval decision (spec: never lose focus when the decided
 * card unmounts). The next waiting approval's heading takes focus at once;
 * otherwise the heading of the step card the decision produces, which the
 * live turn mounts a moment later, so it is looked for briefly.
 */

/** How long to look for the resulting step card, in polls of `POLL_MS`. */
const POLL_MS = 100;
const POLL_LIMIT = 50;

function focusHeading(container: Element | null): boolean {
  const heading = container?.querySelector<HTMLElement>("h3");
  if (!heading) {
    return false;
  }
  if (!heading.hasAttribute("tabindex")) {
    heading.setAttribute("tabindex", "-1");
  }
  heading.focus();
  return true;
}

/** Focus moved somewhere on purpose: leave it there. */
function focusIsElsewhere(): boolean {
  const active = document.activeElement;
  return active !== null && active !== document.body;
}

/** Returns a cleanup that stops looking. */
export function focusAfterDecision(nextApprovalId: number | null, callId: string): () => void {
  if (focusIsElsewhere()) {
    return () => undefined;
  }
  if (nextApprovalId !== null) {
    focusHeading(document.querySelector(`[data-approval-id="${nextApprovalId}"]`));
    return () => undefined;
  }
  const selector = `[data-call-id="${CSS.escape(callId)}"]`;
  let tries = 0;
  const timer = window.setInterval(() => {
    tries += 1;
    if (focusIsElsewhere() || focusHeading(document.querySelector(selector)) || tries >= POLL_LIMIT) {
      window.clearInterval(timer);
    }
  }, POLL_MS);
  return () => window.clearInterval(timer);
}
