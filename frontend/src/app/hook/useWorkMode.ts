import { useSyncExternalStore } from "react";

import { getWorkMode, setWorkMode, subscribeWorkMode } from "../../lib/work-mode";

/** Server snapshot: there is no server render, but OFF is the safe default. */
function serverSnapshot(): boolean {
  return false;
}

/** Whether work mode is on in this browser; follows other tabs too. */
export function useWorkMode(): boolean {
  return useSyncExternalStore(subscribeWorkMode, getWorkMode, serverSnapshot);
}

/** The flag plus its setter, for the Settings toggle. */
export function useWorkModeSetting(): readonly [boolean, (value: boolean) => void] {
  return [useWorkMode(), setWorkMode] as const;
}
