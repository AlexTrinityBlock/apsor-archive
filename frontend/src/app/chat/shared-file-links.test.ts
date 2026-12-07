// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentEntrySchema } from "../generated-apis-types/schemas";
import { buildSharedFileLinks, sharedFileHref } from "./types";

const origin = { share_id: 7, item_kind: "folder", share_name: "Recipes", path: "/winter/stew.md" };

describe("sharedFileHref", () => {
  test("opens the folder that holds the file in Shared with me", () => {
    expect(sharedFileHref(origin)).toBe("/library/shared/7?path=%2Fwinter");
    expect(sharedFileHref({ ...origin, path: "/stew.md" })).toBe("/library/shared/7");
  });

  test("rejects anything that is not a share origin", () => {
    expect(sharedFileHref(null)).toBeNull();
    expect(sharedFileHref({ share_id: 0, path: "/a.md" })).toBeNull();
    expect(sharedFileHref({ share_id: 7 })).toBeNull();
  });
});

describe("buildSharedFileLinks", () => {
  test("maps shared file ids from search hits and reads, never own files", () => {
    const entries = [
      {
        kind: "pi.tool-result",
        data: {
          file_results: [
            { file_id: 41, shared: origin },
            { file_id: 42, shared: null },
          ],
        },
      },
      { kind: "pi.assistant", data: { file_id: 43, shared: origin } },
    ] as unknown as AgentEntrySchema[];
    const live = [{ file_id: 44, shared: { ...origin, path: "/a.md" } }];
    const links = buildSharedFileLinks(entries, live);
    expect([...links.keys()].sort()).toEqual([41, 44]);
    expect(links.get(41)).toBe("/library/shared/7?path=%2Fwinter");
    expect(links.get(44)).toBe("/library/shared/7");
  });
});
