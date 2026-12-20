/**
 * Why a scheduled run failed, in the plain words the Schedules page and the
 * chat failure notice share. Locale-free: callers map the kind to copy.
 */

/** The reader-facing cause of a failed scheduled run. */
export type ScheduleFailureKind = "provider" | "google" | "usage" | "generic";

/** The failure kind for a run's or a firing's `error_code`. */
export function scheduleFailureKind(errorCode: string | null | undefined): ScheduleFailureKind {
  const code = errorCode ?? "";
  if (code.startsWith("provider_")) {
    return "provider";
  }
  if (code.includes("google")) {
    return "google";
  }
  if (code === "usage_limit_exceeded") {
    return "usage";
  }
  return "generic";
}
