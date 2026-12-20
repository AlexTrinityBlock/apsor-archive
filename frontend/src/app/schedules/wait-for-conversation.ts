/** How often a first run's conversation is looked for, and for how long. */
export const CONVERSATION_POLL_MS = 1_000;
export const CONVERSATION_WAIT_MS = 20_000;

interface WaitOptions {
  readonly intervalMs?: number;
  readonly timeoutMs?: number;
  /** Stops the wait, for instance when the page unmounts. */
  readonly signal?: AbortSignal;
  readonly sleep?: (ms: number) => Promise<void>;
}

const pause = (ms: number) =>
  new Promise<void>((resolve) => {
    setTimeout(resolve, ms);
  });

/**
 * A schedule's first run creates its conversation, so right after Run now the
 * id may still be missing. Look again every `intervalMs` until it appears;
 * `null` when the wait times out, is aborted, or a look fails.
 */
export async function waitForConversation(
  initial: number | null,
  load: () => Promise<{ readonly conversation_id: number | null }>,
  {
    intervalMs = CONVERSATION_POLL_MS,
    timeoutMs = CONVERSATION_WAIT_MS,
    signal,
    sleep = pause,
  }: WaitOptions = {},
): Promise<number | null> {
  if (initial !== null) {
    return initial;
  }
  for (let waited = 0; waited < timeoutMs; waited += intervalMs) {
    await sleep(intervalMs);
    if (signal?.aborted) {
      return null;
    }
    try {
      const { conversation_id: id } = await load();
      if (id !== null) {
        return signal?.aborted ? null : id;
      }
    } catch {
      return null;
    }
  }
  return null;
}
