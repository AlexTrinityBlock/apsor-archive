"""HTTP schema for the account's Librarian access switches."""

from pydantic import BaseModel, ConfigDict, Field


class LibrarianAccessSchema(BaseModel):
    """Which library changes wait for the person's approval in the chat."""

    model_config = ConfigDict(extra="forbid")

    ask_before_write: bool = Field(
        description="text_edit (create or edit a text file) waits for approval.",
    )
    ask_before_move: bool = Field(
        description="move_file_directory (move a file or folder) waits for approval.",
    )
    ask_before_trash: bool = Field(
        description="trash delete and restore wait for approval; list and search never do.",
    )
