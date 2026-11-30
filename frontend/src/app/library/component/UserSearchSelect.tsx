import { useId, useMemo, useState, type KeyboardEvent } from "react";

import type { DirectoryAccountSchema } from "../../generated-apis-types/schemas";
import { useSearchUsers } from "../../generated-apis-types/users/users";
import { nextMenuIndex } from "../../component/context-menu";
import { useDebouncedValue } from "../../hook/useDebouncedValue";
import { useI18n } from "../../i18n";
import {
  accountLabel,
  isSearchableQuery,
  selectableAccounts,
  userSearchPhase,
  USER_SEARCH_DEBOUNCE_MS,
  USER_SEARCH_PAGE_SIZE,
} from "./user-search";

interface UserSearchSelectProps {
  readonly label: string;
  /** Accounts that already have access and should not be offered again. */
  readonly excludedUserIds: ReadonlySet<number>;
  readonly disabled?: boolean;
  readonly onSelect: (account: DirectoryAccountSchema) => void;
}

/**
 * An async, searchable account picker (ARIA combobox + listbox).
 *
 * Typing is debounced before `searchUsers` runs, and nothing is sent below the
 * two-character minimum. ArrowUp/ArrowDown/Home/End move the active option,
 * Enter picks it, and Escape closes the list before it closes the dialog.
 */
export function UserSearchSelect({
  label,
  excludedUserIds,
  disabled = false,
  onSelect,
}: UserSearchSelectProps) {
  const { t } = useI18n();
  const baseId = useId();
  const inputId = `${baseId}-input`;
  const listId = `${baseId}-list`;
  const [typed, setTyped] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const debounced = useDebouncedValue(typed, USER_SEARCH_DEBOUNCE_MS);
  const query = debounced.trim();
  const enabled = isSearchableQuery(query);

  const search = useSearchUsers(
    { q: query, limit: USER_SEARCH_PAGE_SIZE },
    { query: { enabled, staleTime: 15_000 } },
  );
  const options = useMemo(
    () =>
      enabled ? selectableAccounts(search.data?.accounts ?? [], excludedUserIds) : [],
    [enabled, excludedUserIds, search.data],
  );
  const phase = userSearchPhase({
    typed,
    debounced,
    fetching: enabled && search.isFetching,
    failed: enabled && search.isError,
    resultCount: options.length,
  });
  const expanded = open && phase !== "idle";
  const activeOption = active >= 0 && active < options.length ? options[active] : null;

  const pick = (account: DirectoryAccountSchema) => {
    onSelect(account);
    setTyped("");
    setActive(-1);
    setOpen(false);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    switch (event.key) {
      case "ArrowDown":
      case "ArrowUp":
      case "Home":
      case "End":
        if (event.key === "Home" || event.key === "End") {
          if (!expanded) {
            return;
          }
        }
        event.preventDefault();
        setOpen(true);
        setActive(nextMenuIndex(event.key, active, options.length));
        break;
      case "Enter":
        if (expanded && activeOption) {
          event.preventDefault();
          pick(activeOption);
        }
        break;
      case "Escape":
        if (expanded) {
          // Close the list only; the dialog's own Escape must not fire.
          event.preventDefault();
          event.stopPropagation();
          setOpen(false);
          setActive(-1);
        }
        break;
      default:
        break;
    }
  };

  let status: string | null = null;
  if (phase === "short") {
    status = t("library.share.searchShort");
  } else if (phase === "loading") {
    status = t("library.share.searchLoading");
  } else if (phase === "error") {
    status = t("library.share.searchFailed");
  } else if (phase === "empty") {
    status = t("library.share.searchEmpty");
  }

  return (
    <div className="library-user-search">
      <label className="library-field" htmlFor={inputId}>
        <span className="library-field__label">{label}</span>
        <input
          id={inputId}
          className="library-input"
          type="search"
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={expanded}
          aria-controls={listId}
          aria-activedescendant={
            expanded && activeOption ? `${listId}-${activeOption.user_id}` : undefined
          }
          placeholder={t("library.share.searchPlaceholder")}
          value={typed}
          disabled={disabled}
          autoComplete="off"
          spellCheck={false}
          data-autofocus
          onChange={(event) => {
            setTyped(event.target.value);
            setActive(-1);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setOpen(false)}
          onKeyDown={handleKeyDown}
        />
      </label>
      <ul
        id={listId}
        role="listbox"
        aria-label={label}
        className="library-user-search__list"
        hidden={!expanded || options.length === 0}
      >
        {options.map((account, index) => (
          <li
            key={account.user_id}
            id={`${listId}-${account.user_id}`}
            role="option"
            aria-selected={index === active}
            className={
              index === active
                ? "library-user-search__option is-active"
                : "library-user-search__option"
            }
            // Keep focus in the input so the blur does not close the list first.
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => pick(account)}
          >
            {accountLabel(account)}
          </li>
        ))}
      </ul>
      <p className="library-user-search__status" role="status" aria-live="polite">
        {expanded ? status : null}
      </p>
    </div>
  );
}
