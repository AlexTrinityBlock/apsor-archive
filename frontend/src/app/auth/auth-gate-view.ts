/** The single screen `AuthGate` renders for the current auth snapshot. */
export type AuthGateView =
  | "loading"
  | "error"
  | "setup"
  | "login"
  | "change-password"
  | "app";

export interface AuthGateState {
  readonly isLoading: boolean;
  readonly loadError: string | null;
  readonly requiresSetup: boolean;
  readonly isAuthenticated: boolean;
  readonly mustChangePassword: boolean;
}

/**
 * Order the gate: loading, load error, first-run setup, sign-in, then the
 * blocking password change. A session that must change its password (a
 * temporary password from root, or the generated first-run or reset root
 * password) never reaches the archive outlet. The backend enforces the same
 * rule with `403 password_change_required`.
 */
export function resolveAuthGateView(state: AuthGateState): AuthGateView {
  if (state.isLoading) {
    return "loading";
  }
  if (state.loadError) {
    return "error";
  }
  if (state.requiresSetup) {
    return "setup";
  }
  if (!state.isAuthenticated) {
    return "login";
  }
  if (state.mustChangePassword) {
    return "change-password";
  }
  return "app";
}
