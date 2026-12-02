/**
 * Companion story model: the persona text and the story memories a search
 * surfaced in its tool data. Story memories are central, read-only memories
 * root edits for every account; they are shown as written, never translated,
 * and never presented as archive evidence.
 */

export const PERSONA_MAX = 4000;

export interface CompanionPersona {
  readonly text: string;
  readonly isDefault: boolean;
}

type JsonObject = Readonly<Record<string, unknown>>;

function isObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function readId(value: unknown): string | null {
  if (typeof value === "number" && Number.isFinite(value)) {
    return String(value);
  }
  return typeof value === "string" && value.length > 0 && value.length <= 80 ? value : null;
}

export interface SurfacedLore {
  readonly id: string;
  readonly text: string;
}

/** Story memories the search tool surfaced beside archive evidence (`data.lore`). */
export function readSurfacedLore(data: unknown): readonly SurfacedLore[] {
  if (!isObject(data) || !Array.isArray(data.lore)) {
    return [];
  }
  const items: SurfacedLore[] = [];
  for (const raw of data.lore) {
    if (!isObject(raw) || typeof raw.text !== "string") {
      continue;
    }
    const id = readId(raw.id);
    const text = raw.text.trim();
    if (id !== null && text.length > 0) {
      items.push({ id, text });
    }
    if (items.length >= 3) {
      break;
    }
  }
  return items;
}
