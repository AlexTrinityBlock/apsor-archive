/**
 * Pure state machine for following a run the browser did not start (a
 * headless run). It decides what the transport does next: connect, wait and
 * reconnect with backoff, fall back to polling the stored entries, or stop.
 * The hook owns timers and fetches; everything here is deterministic.
 */

export type AttachPhase =
  | "connecting"
  | "live"
  | "reconnecting"
  | "polling"
  | "ended";

export interface AttachState {
  readonly phase: AttachPhase;
  /** Consecutive failed connection attempts since the last snapshot. */
  readonly failures: number;
}

export type AttachEvent =
  /** The first frame (the snapshot) arrived. */
  | { readonly type: "snapshot" }
  /** The run reached a terminal state (a `run_end` or an error event). */
  | { readonly type: "terminal" }
  /** The connection closed or failed without a terminal state. */
  | { readonly type: "dropped"; readonly status?: number | null }
  /** The polled run is no longer active. */
  | { readonly type: "poll_inactive" };

export interface AttachStep {
  readonly state: AttachState;
  /** Wait this long, then act per `state.phase`; null when nothing is due. */
  readonly delayMs: number | null;
}

export const ATTACH_BACKOFF_BASE_MS = 1000;
export const ATTACH_BACKOFF_MAX_MS = 10_000;
/** Consecutive failures after which the client polls instead. */
export const ATTACH_MAX_FAILURES = 4;
export const ATTACH_POLL_MS = 3000;

export function initialAttachState(): AttachState {
  return { phase: "connecting", failures: 0 };
}

/** Exponential backoff for the nth consecutive failure (1-based), capped. */
export function attachBackoffMs(failures: number): number {
  const exponent = Math.max(0, failures - 1);
  return Math.min(
    ATTACH_BACKOFF_MAX_MS,
    ATTACH_BACKOFF_BASE_MS * 2 ** exponent,
  );
}

/** A response status that retrying cannot fix: the run is gone or not ours. */
export function isFatalAttachStatus(status: number | null | undefined): boolean {
  return status === 401 || status === 403 || status === 404 || status === 410;
}

export function stepAttach(
  state: AttachState,
  event: AttachEvent,
): AttachStep {
  if (state.phase === "ended") {
    return { state, delayMs: null };
  }
  switch (event.type) {
    case "snapshot":
      return { state: { phase: "live", failures: 0 }, delayMs: null };
    case "terminal":
      return { state: { phase: "ended", failures: state.failures }, delayMs: null };
    case "poll_inactive":
      return { state: { phase: "ended", failures: state.failures }, delayMs: null };
    case "dropped": {
      if (isFatalAttachStatus(event.status)) {
        return { state: { phase: "ended", failures: state.failures }, delayMs: null };
      }
      const failures = state.failures + 1;
      if (failures >= ATTACH_MAX_FAILURES) {
        return { state: { phase: "polling", failures }, delayMs: ATTACH_POLL_MS };
      }
      return {
        state: { phase: "reconnecting", failures },
        delayMs: attachBackoffMs(failures),
      };
    }
  }
}

/** After a poll finds the run still active, the next poll (or a retry). */
export function stepPollStillActive(state: AttachState): AttachStep {
  return { state, delayMs: ATTACH_POLL_MS };
}

/**
 * Whether the page should attach: the stored conversation reports an active
 * headless run, no request-bound turn is streaming, and that run is not the
 * one already followed.
 */
export function shouldAttach(input: {
  readonly activeRunId: number | null;
  readonly attachedRunId: number | null;
  readonly requestBoundStreaming: boolean;
}): boolean {
  return (
    input.activeRunId !== null &&
    !input.requestBoundStreaming &&
    input.activeRunId !== input.attachedRunId
  );
}
