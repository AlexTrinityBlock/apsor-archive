"""Auth-domain errors."""


class AuthError(Exception):
    """Base class for authentication failures."""


class AuthenticationRequiredError(AuthError):
    def __init__(self) -> None:
        super().__init__("Authentication is required.")


class InvalidCredentialsError(AuthError):
    def __init__(self) -> None:
        super().__init__("Invalid username or password.")


class SetupAlreadyCompleteError(AuthError):
    def __init__(self) -> None:
        super().__init__("The owner account has already been created.")


class RootAccountMissingError(AuthError):
    def __init__(self) -> None:
        super().__init__("No root account exists yet.")


class InvalidUsernameError(AuthError):
    def __init__(self) -> None:
        super().__init__(
            "Username must be 3-64 characters, start and end with a letter or digit, "
            "and contain only letters, digits, dot, dash, or underscore."
        )


class InvalidProfileError(AuthError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class WeakPasswordError(AuthError):
    def __init__(self, detail: str = "Password must be between 10 and 256 characters.") -> None:
        super().__init__(detail)


class PasswordMismatchError(AuthError):
    def __init__(self) -> None:
        super().__init__("The password confirmation does not match.")


class LoginThrottledError(AuthError):
    def __init__(self) -> None:
        super().__init__("Too many login attempts. Try again later.")


class AccountDisabledError(AuthError):
    def __init__(self) -> None:
        super().__init__("This account is disabled.")


class PasswordChangeRequiredError(AuthError):
    def __init__(self) -> None:
        super().__init__("You must change your password before continuing.")


class ForbiddenError(AuthError):
    def __init__(self, detail: str = "You do not have permission to perform this action.") -> None:
        super().__init__(detail)


class CurrentPasswordInvalidError(AuthError):
    def __init__(self) -> None:
        super().__init__("The current password is invalid.")


class AccountNotFoundError(AuthError):
    def __init__(self, user_id: int) -> None:
        super().__init__(f"Account {user_id} was not found.")


class UsernameTakenError(AuthError):
    def __init__(self, username: str) -> None:
        super().__init__(f"Username {username} is already taken.")


class CannotDisableRootError(AuthError):
    def __init__(self) -> None:
        super().__init__("The root account cannot be disabled.")


class CannotDeleteRootError(AuthError):
    def __init__(self) -> None:
        super().__init__("The root account cannot be deleted.")


class AccountNotDisabledError(AuthError):
    """Only a disabled account can be deleted."""

    def __init__(self) -> None:
        super().__init__("Disable the account before deleting it.")


class AccountDeleteConfirmationError(AuthError):
    """The username typed to confirm a deletion does not name the account."""

    def __init__(self) -> None:
        super().__init__("Type the account's username to confirm the deletion.")


class AccountBusyError(AuthError):
    """Background work of the account is still running."""

    def __init__(self) -> None:
        super().__init__(
            "This account still has background work running. Try again in a few minutes."
        )


class LastRootProtectedError(AuthError):
    def __init__(self) -> None:
        super().__init__("The only root account must stay enabled.")


class CannotImpersonateSelfError(AuthError):
    def __init__(self) -> None:
        super().__init__("The root account cannot impersonate itself.")


class CannotImpersonateRootError(AuthError):
    def __init__(self) -> None:
        super().__init__("A root account cannot be impersonated.")


class AccountNotImpersonatableError(AuthError):
    def __init__(self) -> None:
        super().__init__("This account cannot be impersonated.")


class NotImpersonatingError(AuthError):
    def __init__(self) -> None:
        super().__init__("The current session is not an impersonation session.")


class ImpersonationPasswordChangeForbiddenError(AuthError):
    def __init__(self) -> None:
        super().__init__("A password cannot be changed while impersonating an account.")


class ImpersonationPasswordInvalidError(AuthError):
    def __init__(self) -> None:
        super().__init__("The root password is invalid.")


class AdminPasswordInvalidError(AuthError):
    """The root password re-entered to confirm an administrative action is wrong."""

    def __init__(self) -> None:
        super().__init__("The root password is invalid.")


class InvalidUsageQuotaError(AuthError):
    """An admin quota mutation that cannot be applied."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)


class InvalidDirectoryQueryError(AuthError):
    """An account-directory search outside the allowed query length."""

    def __init__(self, minimum: int, maximum: int) -> None:
        super().__init__(f"Search for an account with {minimum} to {maximum} characters.")


class AvatarUnsupportedError(AuthError):
    """The upload is not a decodable still image in an accepted format."""

    def __init__(self) -> None:
        super().__init__("Upload a PNG, JPEG, WebP, GIF, or AVIF image.")


class AvatarTooLargeError(AuthError):
    """The upload exceeds the avatar byte limit."""

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(f"An avatar upload may be at most {limit_bytes // (1024 * 1024)} MiB.")


class AvatarNotFoundError(AuthError):
    """The account has no avatar, or the caller may not see it."""

    def __init__(self) -> None:
        super().__init__("Avatar not found.")


class AvatarStorageError(AuthError):
    """The storage backend could not save or read the avatar."""

    def __init__(self) -> None:
        super().__init__("The avatar storage is unavailable. Try again later.")
