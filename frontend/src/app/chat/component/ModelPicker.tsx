import { useRef, useState, type KeyboardEvent, type PointerEvent } from "react";

import { ContextMenu, type ContextMenuItem } from "../../component/ContextMenu";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import {
  buttonText,
  menuEntries,
  resolveChoice,
  type ModelChoiceOption,
  type ModelDefault,
} from "../model-choice";

export interface ModelPickerProps {
  /** Endpoints this account may choose (the me-assignment's `selectable_endpoints`). */
  readonly options: readonly ModelChoiceOption[];
  /** The stored choice; null is Default. For a new chat this is page state. */
  readonly value: number | null;
  /** What Default resolves to here: the schedule slot for a schedule's conversation, else the primary. */
  readonly fallback: ModelDefault;
  /** Names a stored choice that is no longer selectable. */
  readonly unavailableLabel?: string | null;
  readonly status: "loading" | "error" | "ready";
  /** Disabled while a run streams or awaits approval, or the thread is archived. */
  readonly lockedReason?: "running" | "archived" | null;
  readonly saving: boolean;
  readonly onChange: (endpointId: number | null) => void;
}

function isCoarsePointer(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(pointer: coarse)").matches
  );
}

/**
 * The composer-foot model button and its radio menu. A change applies from
 * the next message; history keeps the model that wrote it.
 */
export function ModelPicker({
  options,
  value,
  fallback,
  unavailableLabel = null,
  status,
  lockedReason = null,
  saving,
  onChange,
}: ModelPickerProps) {
  const { t } = useI18n();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [menu, setMenu] = useState<{
    readonly anchor: DOMRect;
    readonly trigger: HTMLButtonElement;
  } | null>(null);
  const [announcement, setAnnouncement] = useState("");

  const resolved = resolveChoice(options, value, fallback);
  const text = buttonText(resolved, unavailableLabel);
  let full: string;
  if (status !== "ready") {
    full = t("chat.model.default");
  } else if (text.kind === "default") {
    full = text.label
      ? t("chat.model.defaultWith", { label: text.label })
      : t("chat.model.default");
  } else if (text.kind === "unavailable") {
    full = t("chat.model.unavailable", { label: text.label });
  } else {
    full = text.label;
  }
  const unavailable = status === "ready" && text.kind === "unavailable";

  let title = full;
  if (lockedReason === "running") {
    title = t("chat.model.lockedRunning");
  } else if (lockedReason === "archived") {
    title = t("chat.model.lockedArchived");
  } else if (unavailable) {
    title = t("chat.model.unavailableHint");
  }

  const disabled = status === "loading" || lockedReason !== null;

  const open = () => {
    const trigger = triggerRef.current;
    if (!trigger || disabled) {
      return;
    }
    setMenu({ anchor: trigger.getBoundingClientRect(), trigger });
  };

  const choose = (endpointId: number | null, label: string) => {
    if (endpointId === value) {
      return;
    }
    setAnnouncement(t("chat.model.changed", { label }));
    onChange(endpointId);
  };

  const items: ContextMenuItem[] =
    status === "error"
      ? [
          {
            id: "error",
            label: t("chat.model.loadError"),
            icon: "info",
            disabled: true,
            onSelect: () => undefined,
          },
        ]
      : menuEntries(options, value, fallback, unavailableLabel).map((entry) => {
          if (entry.kind === "default") {
            const label = t("chat.model.default");
            return {
              id: "default",
              label,
              icon: "spark",
              checked: entry.checked,
              detail: entry.detail ?? undefined,
              onSelect: () =>
                choose(
                  null,
                  fallback.label
                    ? t("chat.model.defaultWith", { label: fallback.label })
                    : label,
                ),
            };
          }
          if (entry.kind === "option") {
            return {
              id: `endpoint-${entry.id}`,
              label: entry.label,
              icon: "spark",
              checked: entry.checked,
              detail: entry.detail ?? undefined,
              onSelect: () => choose(entry.id, entry.label),
            };
          }
          return {
            id: `unavailable-${entry.id}`,
            label: t("chat.model.unavailable", { label: entry.label }),
            icon: "spark",
            checked: true,
            disabled: true,
            hint: t("chat.model.unavailableHint"),
            onSelect: () => undefined,
          };
        });

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      open();
    }
  };

  // On a phone, keep the message box focused until the menu takes focus, so
  // the closing keyboard's resize does not close the menu at once.
  const handlePointerDown = (event: PointerEvent<HTMLButtonElement>) => {
    if (isCoarsePointer()) {
      event.preventDefault();
    }
  };

  const showPrefix = status === "ready" && text.kind === "default" && Boolean(text.label);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={[
          "chat-model-btn",
          unavailable ? "chat-model-btn--unavailable" : null,
        ]
          .filter(Boolean)
          .join(" ")}
        aria-haspopup="menu"
        aria-expanded={menu !== null}
        aria-label={t("chat.model.triggerAria", { label: full })}
        aria-busy={status === "loading" || saving || undefined}
        title={title}
        disabled={disabled}
        onClick={open}
        onKeyDown={handleKeyDown}
        onPointerDown={handlePointerDown}
      >
        <span className="chat-model-btn__text">
          {showPrefix ? (
            <>
              <span className="chat-model-btn__prefix">
                {t("chat.model.default")}
                {" · "}
              </span>
              {text.label}
            </>
          ) : (
            full
          )}
        </span>
        <Icon name="chevron-down" size={12} />
      </button>
      <span className="visually-hidden" aria-live="polite">
        {announcement}
      </span>
      {menu ? (
        <ContextMenu
          x={0}
          y={0}
          anchor={menu.anchor}
          items={items}
          label={t("chat.model.menuLabel")}
          onClose={() => setMenu(null)}
          returnFocus={menu.trigger}
        />
      ) : null}
    </>
  );
}
