import { useId, useRef, useState, type ChangeEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { useAuth } from "../../auth/AuthProvider";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { useToast } from "../../component/Toast";
import { UserAvatar } from "../../component/UserAvatar";
import {
  getGetAuthStatusQueryKey,
  getListAccountsQueryKey,
  useDeleteUserAvatar,
  useUploadUserAvatar,
} from "../../generated-apis-types";
import type { AuthStatusSchema } from "../../generated-apis-types/schemas";
import { useApiErrorMessage, useI18n } from "../../i18n";
import { AVATAR_ACCEPT, isAvatarTooLarge } from "../avatar-upload";

/**
 * The signed-in account's avatar: preview, upload or replace, and remove.
 * Changes apply immediately rather than with the profile form's Save, so the
 * buttons are plain `type="button"` controls inside that form.
 */
export function ProfileAvatar() {
  const { t } = useI18n();
  const { user } = useAuth();
  const apiErrorMessage = useApiErrorMessage();
  const queryClient = useQueryClient();
  const toast = useToast();
  const inputRef = useRef<HTMLInputElement>(null);
  const helpId = useId();
  const [error, setError] = useState<string | null>(null);

  const applyVersion = (version: string | null) => {
    const key = getGetAuthStatusQueryKey();
    const status = queryClient.getQueryData<AuthStatusSchema>(key);
    if (status?.user) {
      queryClient.setQueryData<AuthStatusSchema>(key, {
        ...status,
        user: { ...status.user, avatar_version: version },
      });
    }
    // Root's account cards show avatars too.
    void queryClient.invalidateQueries({ queryKey: getListAccountsQueryKey() });
  };

  const fail = (caught: unknown) => {
    const message = apiErrorMessage(caught, "memory.common.genericError");
    setError(message);
    toast.error(message);
  };

  const upload = useUploadUserAvatar({
    mutation: {
      onSuccess: (data) => {
        applyVersion(data.avatar_version);
        setError(null);
        toast.success(t("memory.profile.avatarSavedToast"));
      },
      onError: fail,
    },
  });
  const remove = useDeleteUserAvatar({
    mutation: {
      onSuccess: () => {
        applyVersion(null);
        setError(null);
        toast.success(t("memory.profile.avatarRemovedToast"));
      },
      onError: fail,
    },
  });

  if (!user) {
    return null;
  }

  const busy = upload.isPending || remove.isPending;
  const hasAvatar = Boolean(user.avatar_version);
  const name = user.display_name || user.username;

  const choose = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    // Reset so choosing the same file again still fires a change.
    event.target.value = "";
    if (!file) {
      return;
    }
    if (isAvatarTooLarge(file.size)) {
      const message = t("core.errors.avatar_too_large");
      setError(message);
      toast.error(message);
      return;
    }
    setError(null);
    upload.mutate({ data: { file } });
  };

  let uploadLabel = t("memory.profile.avatarUpload");
  if (upload.isPending) {
    uploadLabel = t("memory.profile.avatarUploading");
  } else if (hasAvatar) {
    uploadLabel = t("memory.profile.avatarReplace");
  }

  return (
    <div className="profile-avatar">
      <UserAvatar
        className="profile-avatar__mark"
        userId={user.user_id}
        version={user.avatar_version}
        fallback={Array.from(name.trim()).slice(0, 2).join("").toUpperCase() || "?"}
      />
      <div className="profile-avatar__body">
        <span className="field-label">{t("memory.profile.avatarLabel")}</span>
        <div className="profile-avatar__actions">
          <input
            ref={inputRef}
            className="visually-hidden"
            type="file"
            accept={AVATAR_ACCEPT}
            onChange={choose}
            tabIndex={-1}
            aria-hidden="true"
          />
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => inputRef.current?.click()}
            disabled={busy}
            aria-describedby={helpId}
          >
            <Icon name="image" size={13} />
            {uploadLabel}
          </Button>
          {hasAvatar ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => remove.mutate()}
              disabled={busy}
            >
              <Icon name="trash" size={13} />
              {t("memory.profile.avatarRemove")}
            </Button>
          ) : null}
        </div>
        <span id={helpId} className="field-help">
          {t("memory.profile.avatarHelp")}
        </span>
        {error ? (
          <span className="profile-avatar__error" role="alert">
            {error}
          </span>
        ) : null}
      </div>
    </div>
  );
}
