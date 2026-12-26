import { useCallback } from "react";

import { ApiError } from "../../apis/fetch-client";
import { useI18n } from "./I18nProvider";
import type { TranslationKey } from "./locales";
import { getActiveLocale, translate, type Translate } from "./translate";

/**
 * Stable backend codes mapped to localized copy. Unknown codes fall back to
 * the server detail verbatim; provider/server text is never translated.
 */
const ERROR_CODE_KEYS = {
  invalid_request: "core.errors.invalid_request",
  unauthorized: "core.errors.unauthorized",
  authentication_required: "core.errors.unauthorized",
  invalid_credentials: "core.errors.invalid_credentials",
  account_disabled: "core.errors.account_disabled",
  password_change_required: "core.errors.password_change_required",
  current_password_invalid: "core.errors.current_password_invalid",
  account_not_found: "core.errors.account_not_found",
  username_taken: "core.errors.username_taken",
  cannot_disable_root: "core.errors.cannot_disable_root",
  last_root_protected: "core.errors.last_root_protected",
  cannot_impersonate_self: "core.errors.cannot_impersonate_self",
  cannot_impersonate_root: "core.errors.cannot_impersonate_root",
  account_not_impersonatable: "core.errors.account_not_impersonatable",
  not_impersonating: "core.errors.not_impersonating",
  impersonation_password_change_forbidden:
    "core.errors.impersonation_password_change_forbidden",
  impersonation_password_invalid:
    "core.errors.impersonation_password_invalid",
  setup_already_complete: "core.errors.setup_already_complete",
  invalid_username: "core.errors.invalid_username",
  invalid_profile: "core.errors.invalid_profile",
  weak_password: "core.errors.weak_password",
  password_mismatch: "core.errors.password_mismatch",
  login_throttled: "core.errors.login_throttled",
  avatar_unsupported: "core.errors.avatar_unsupported",
  avatar_too_large: "core.errors.avatar_too_large",
  avatar_not_found: "core.errors.avatar_not_found",
  avatar_storage_unavailable: "core.errors.avatar_storage_unavailable",
  storage_unavailable: "core.errors.storage_unavailable",
  agent_not_configured: "core.errors.agent_not_configured",
  agent_conversation_busy: "core.errors.agent_conversation_busy",
  agent_conversation_archived: "core.errors.agent_conversation_archived",
  agent_run_not_retryable: "core.errors.agent_run_not_retryable",
  agent_invalid_system_prompt: "core.errors.agent_invalid_system_prompt",
  agent_system_prompt_not_found: "core.errors.agent_system_prompt_not_found",
  usage_limit_exceeded: "core.errors.usage_limit_exceeded",
  agent_schedule_limit_reached: "core.errors.agent_schedule_limit_reached",
  agent_schedule_not_found: "core.errors.agent_schedule_not_found",
  endpoint_not_selectable: "core.errors.endpoint_not_selectable",
  web_usage_limit_exceeded: "core.errors.web_usage_limit_exceeded",
  invalid_usage_quota: "core.errors.invalid_usage_quota",
  model_not_assigned: "core.errors.model_not_assigned",
  provider_inactive: "core.errors.provider_inactive",
  ai_not_configured: "core.errors.ai_not_configured",
  invalid_vision_prompt: "core.errors.invalid_vision_prompt",
  file_index_rebuild_active: "core.errors.file_index_rebuild_active",
  file_index_up_to_date: "core.errors.file_index_up_to_date",
  file_index_rebuild_not_found: "core.errors.file_index_rebuild_not_found",
  file_index_rebuild_not_active: "core.errors.file_index_rebuild_not_active",
  ingest_job_conflict: "core.errors.ingest_job_conflict",
  ingest_source_stale: "core.errors.ingest_source_stale",
  move_busy: "core.errors.move_busy",
  ingest_target_changed: "core.errors.ingest_target_changed",
  approval_stale: "core.errors.approval_stale",
  file_move_refused: "core.errors.file_move_refused",
  file_version_conflict: "core.errors.file_version_conflict",
  unsupported_file_type: "core.errors.unsupported_file_type",
  file_not_found: "core.errors.file_not_found",
  trash_entry_not_found: "core.errors.trash_entry_not_found",
  trash_file_not_found: "core.errors.trash_file_not_found",
  trash_entry_busy: "core.errors.trash_entry_busy",
  trash_restore_conflict: "core.errors.trash_restore_conflict",
  trash_changed: "core.errors.trash_changed",
  invalid_trash_request: "core.errors.invalid_trash_request",
  storage_cleanup_active: "trash.admin.errors.active",
  storage_cleanup_preview_expired: "trash.admin.errors.expired",
  storage_cleanup_preview_changed: "trash.admin.errors.changed",
  admin_password_invalid: "trash.admin.errors.password",
  storage_cleanup_account_not_found: "trash.admin.errors.account",
  invalid_storage_cleanup: "trash.admin.errors.invalid",
  storage_cleanup_run_not_found: "trash.admin.errors.run",
  storage_cleanup_notice_not_found: "trash.admin.errors.notice",
  file_content_unavailable: "core.errors.file_content_unavailable",
  folder_copy_too_large: "library.errors.folderCopyTooLarge",
  system_folder_locked: "library.errors.systemFolderLocked",
  spreadsheet_archive_too_large: "library.errors.spreadsheetArchiveTooLarge",
  share_not_found: "library.errors.shareNotFound",
  share_recipient_invalid: "library.errors.shareRecipientInvalid",
  share_limit_reached: "library.errors.shareLimitReached",
  folder_download_too_large: "library.errors.folderDownloadTooLarge",
  shared_copy_too_large: "library.errors.sharedCopyTooLarge",
  invalid_directory_query: "library.errors.invalidDirectoryQuery",
  setup_required: "core.errors.setup_required",
  login_failed: "core.errors.login_failed",
  rate_limited: "core.errors.rate_limited",
  not_found: "core.errors.not_found",
  internal_error: "core.errors.internal_error",
  network_error: "core.errors.network_error",
  forbidden: "core.errors.forbidden",
  conflict: "core.errors.conflict",
  story_memory_read_only: "core.errors.story_memory_read_only",
} as const satisfies Record<string, TranslationKey>;

const DEFAULT_FALLBACK_KEY: TranslationKey = "core.errors.generic";

/** Resolves a stable API error code to a translation key, when known. */
export function errorCodeKey(
  code: string | null | undefined,
): TranslationKey | null {
  if (!code) {
    return null;
  }
  const key = ERROR_CODE_KEYS[code as keyof typeof ERROR_CODE_KEYS];
  return key ?? null;
}

/**
 * Localizes a known backend error code, otherwise shows the server detail, then
 * a generic localized message. Raw server/provider copy is never translated.
 */
export function translateApiError(
  error: unknown,
  t: Translate,
  fallbackKey: TranslationKey = DEFAULT_FALLBACK_KEY,
): string {
  if (error instanceof ApiError) {
    const knownKey = errorCodeKey(error.code);
    if (knownKey !== null) {
      return t(knownKey);
    }
    if (error.detail.trim().length > 0) {
      return error.detail;
    }
    return t(fallbackKey);
  }
  return t(fallbackKey);
}

/** The same mapping for plain modules that cannot call React hooks. */
export function translateApiErrorWithActiveLocale(
  error: unknown,
  fallbackKey: TranslationKey = DEFAULT_FALLBACK_KEY,
): string {
  return translateApiError(
    error,
    (key, vars) => translate(getActiveLocale(), key, vars),
    fallbackKey,
  );
}

/** Hook form used by components: re-renders when the locale changes. */
export function useApiErrorMessage(): (
  error: unknown,
  fallbackKey?: TranslationKey,
) => string {
  const { t } = useI18n();
  return useCallback(
    (error: unknown, fallbackKey?: TranslationKey) =>
      translateApiError(error, t, fallbackKey),
    [t],
  );
}
