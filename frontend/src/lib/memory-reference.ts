/**
 * The canonical, copyable location of one memory: the `[memory:id]` label.
 *
 * It is the same token the agent cites and its tools accept (`read_memory`
 * takes "the memory id, as in [memory:id]"), so a reader can paste it back
 * into chat to point at the memory, and the chat renders it as a citation
 * chip that opens the memory. It never depends on the deployment's host name.
 */
export function memoryReference(memoryId: number): string {
  return `[memory:${memoryId}]`;
}
