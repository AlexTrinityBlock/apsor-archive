/**
 * The transport of an attached (headless) run: connect to the attach stream,
 * reconnect with backoff, and poll the stored run when the live bus is
 * unavailable. It always ends by emitting one `run_end` unless aborted.
 */
import { ApiError } from "../../../apis/fetch-client";
import {
  streamAgentAttach,
  type AgentStreamEvent,
} from "../../../apis/agent-stream";
import { getAgentActiveRun } from "../../generated-apis-types/agent/agent";
import {
  ATTACH_POLL_MS,
  initialAttachState,
  stepAttach,
  type AttachState,
} from "../attach-machine";

export interface FollowRunOptions {
  readonly conversationId: number;
  readonly runId: number;
  readonly signal: AbortSignal;
  readonly onEvent: (event: AgentStreamEvent) => void;
  /** A snapshot arrived; `reconnect` is true after the first one. */
  readonly onSnapshot: (reconnect: boolean) => void;
  /** The stored run changed while polling: refresh the stored entries. */
  readonly onPoll: () => void;
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise<void>((resolve) => {
    const timer = window.setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        window.clearTimeout(timer);
        resolve();
      },
      { once: true },
    );
  });
}

/** Poll the stored run until it settles; returns the final run status. */
async function pollUntilSettled(
  options: FollowRunOptions,
): Promise<string | null> {
  const { conversationId, runId, signal } = options;
  while (!signal.aborted) {
    await wait(ATTACH_POLL_MS, signal);
    if (signal.aborted) {
      return null;
    }
    try {
      const { run } = await getAgentActiveRun(conversationId);
      if (!run || run.id !== runId || run.status !== "running") {
        return run?.status === "waiting" ? "waiting" : "completed";
      }
      options.onPoll();
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        return "failed";
      }
    }
  }
  return null;
}

export async function followRun(options: FollowRunOptions): Promise<void> {
  const { conversationId, runId, signal, onEvent } = options;
  let machine: AttachState = initialAttachState();
  let snapshots = 0;
  let covered = new Set<number>();
  let ended = false;
  const finish = (status: string) => {
    if (!ended) {
      ended = true;
      onEvent({ type: "run_end", data: { run_id: runId, status } });
    }
  };

  while (!signal.aborted && !ended) {
    let liveUnavailable = false;
    let status: number | null = null;
    try {
      await streamAgentAttach({
        conversationId,
        runId,
        signal,
        onSnapshot: (snapshot) => {
          machine = stepAttach(machine, { type: "snapshot" }).state;
          covered = new Set(
            snapshot.entries.flatMap((entry) =>
              typeof entry.id === "number" ? [entry.id] : [],
            ),
          );
          snapshots += 1;
          options.onSnapshot(snapshots > 1);
        },
        onLiveUnavailable: () => {
          liveUnavailable = true;
        },
        onEvent: (event) => {
          // An event published before the snapshot was read repeats an entry
          // the snapshot already holds.
          const entryId = (event.data as { entry_id?: number | null }).entry_id;
          if (typeof entryId === "number" && covered.has(entryId)) {
            return;
          }
          ended ||= event.type === "run_end";
          onEvent(event);
        },
      });
    } catch (error) {
      status = error instanceof ApiError ? error.status : null;
    }
    if (ended || signal.aborted) {
      return;
    }
    const step = stepAttach(
      liveUnavailable
        ? { phase: "polling", failures: Number.POSITIVE_INFINITY }
        : machine,
      { type: "dropped", status },
    );
    machine = step.state;
    if (machine.phase === "ended") {
      finish("failed");
    } else if (machine.phase === "polling") {
      const settled = await pollUntilSettled(options);
      if (settled !== null) {
        finish(settled);
      }
      return;
    } else {
      await wait(step.delayMs ?? ATTACH_POLL_MS, signal);
    }
  }
}
