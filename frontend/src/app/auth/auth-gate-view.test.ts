// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { type AuthGateState, resolveAuthGateView } from "./auth-gate-view";

const signedIn: AuthGateState = {
  isLoading: false,
  loadError: null,
  requiresSetup: false,
  isAuthenticated: true,
  mustChangePassword: false,
};

describe("auth gate view", () => {
  test("a forced password change blocks the archive outlet", () => {
    expect(resolveAuthGateView({ ...signedIn, mustChangePassword: true })).toBe(
      "change-password",
    );
    expect(resolveAuthGateView(signedIn)).toBe("app");
  });

  test("an auto-initialized root signs in first, then must change its password", () => {
    // Root already exists, so setup is closed and the sign-in screen comes first.
    expect(resolveAuthGateView({ ...signedIn, isAuthenticated: false })).toBe("login");
    expect(resolveAuthGateView({ ...signedIn, mustChangePassword: true })).toBe(
      "change-password",
    );
  });

  test("loading, load errors, setup, and sign-in come before the forced change", () => {
    const forced = { ...signedIn, mustChangePassword: true };
    expect(resolveAuthGateView({ ...forced, isLoading: true })).toBe("loading");
    expect(resolveAuthGateView({ ...forced, loadError: "offline" })).toBe("error");
    expect(resolveAuthGateView({ ...forced, requiresSetup: true })).toBe("setup");
    expect(resolveAuthGateView({ ...forced, isAuthenticated: false })).toBe("login");
  });
});
