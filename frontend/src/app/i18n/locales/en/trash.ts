/**
 * Paper basket strings (English source of truth). The word "trash" stays in
 * code only; the interface always says "paper basket". File and folder names,
 * paths, and conversation titles are archive content and are never translated.
 */
export const trash = {
  page: {
    eyebrow: "Kept for you",
    title: "Paper basket",
    description:
      "Things set aside from your File library. Restore them any time. Nothing here is ever deleted automatically.",
    loading: "Opening the paper basket…",
    listLabel: "Items in the paper basket",
    totals: "{count} items · {size}",
    note: "Items stay here until you restore them or delete them forever. Only you can delete forever; your librarian can only set things aside.",
  },
  search: {
    placeholder: "Search names in the paper basket",
    label: "Search the paper basket",
    submit: "Search",
    count: "{count} items match",
    none: "Nothing named “{q}” in the paper basket.",
    hint: "Search looks at file and folder names only.",
    clear: "Clear search",
    truncated: "Showing the first {count} matches. Type more of the name to narrow the search.",
  },
  view: {
    label: "View",
    location: "By location",
    recent: "Newest first",
  },
  crumb: {
    aria: "Location in the paper basket",
    root: "All locations",
    showAll: "Show the full path",
  },
  location: {
    countOne: "{count} item set aside here",
    countOther: "{count} items set aside here",
    open: "Open {name}, {count} items set aside here",
  },
  row: {
    folder: "Folder",
    filesOne: "{count} file",
    filesOther: "{count} files",
    foldersOne: "{count} folder",
    foldersOther: "{count} folders",
    deleted: "Deleted {time}",
    byYou: "by you",
    byLibrarian: "by your librarian",
    byLibrarianIn: "by your librarian in “{conversation}”",
    openConversation: "Open the conversation where your librarian set this aside",
    wasAt: "Was at {path}",
    insideEntry: "Inside deleted folder “{name}”",
    openLabel: "{name}, deleted {time} {by}",
    restore: "Restore",
    restoreNamed: "Restore {name}",
    restoreFolder: "Restore folder",
    restoreFile: "Restore file",
    restoring: "Restoring…",
    more: "More actions for {name}",
    menuLabel: "Actions for {name}",
    showLocation: "Show where it was",
    deleteForever: "Delete forever…",
    restoreError: "Couldn't restore “{name}”. {detail}",
    tryAgain: "Try again",
  },
  more: {
    show: "Show 50 more",
    loading: "Loading…",
    error: "Couldn't load more items.",
  },
  entry: {
    back: "Back to the paper basket",
    deletedFolder: "Deleted folder",
    partialHint:
      "Restore one file and it goes back to its own place; the rest stays here, and restoring it later puts it back into the same folder.",
    gone: "This item is no longer in the paper basket. It was restored or deleted forever.",
    allRestored: "Everything in “{name}” has been restored.",
    loading: "Opening the folder…",
    listLabel: "Contents of {name}",
    openFolder: "Open {name}, {files}",
    emptyLevel: "Nothing is left at this level.",
    levelGone: "That folder is not inside this deleted folder, so it opened at the top.",
    filesTruncated:
      "Only the first {count} files at this level are listed. Restore the whole folder, or search by name to find one file.",
  },
  empty: {
    title: "The paper basket is empty",
    description:
      "Files and folders you or your librarian set aside from the File library wait here until you restore them or delete them yourself.",
  },
  toast: {
    restored: "“{name}” is back in {folder}.",
    restoredRenamed: "{folder} already had “{name}”, so it came back as “{newName}”.",
    restoredMerged:
      "“{name}” is back in {folder}, together with what was already there. {count} files whose names were taken came back with “(restored)” in their names.",
    foldersRecreated: "Missing folders were recreated.",
    open: "Open",
    deletedForever: "“{name}” was deleted forever.",
    emptied: "The paper basket is empty. {count} items were deleted forever.",
    arrivedDuringEmpty: "{count} new items arrived while you were emptying and were kept.",
  },
  forever: {
    eyebrow: "Delete forever",
    title: "Delete “{name}” forever?",
    bodyFile:
      "This file ({size}) is erased from your archive, including the stored original. This cannot be undone.",
    bodyFolder:
      "This folder and the {files} in it ({size}) are erased from your archive, including the stored originals. This cannot be undone.",
    keep: "Keep it",
    submit: "Delete forever",
    pending: "Deleting…",
  },
  emptyAll: {
    button: "Empty paper basket…",
    eyebrow: "Empty paper basket",
    title: "Delete everything in the paper basket forever?",
    summary: "{count} items · {files} · {size}",
    byLibrarian: "{count} of them were set aside by your librarian.",
    advice: "Restore anything you want to keep first. This cannot be undone.",
    ack: "I understand these {count} items will be erased forever.",
    keep: "Keep everything",
    submit: "Empty paper basket",
    pending: "Emptying…",
    loading: "Counting what is in the paper basket…",
  },
};
