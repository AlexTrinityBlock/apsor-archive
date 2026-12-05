"""Limits shared by the knowledge move service and the agent's move tool."""

# The most current files one ``move_file_directory`` call may carry. A move
# changes paths in one transaction; a larger tree moves one subfolder at a time.
MOVE_MAX_FILES = 10_000
