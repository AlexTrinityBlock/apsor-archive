// @ts-expect-error Bun provides this module at test time.
import { describe, expect, test } from "bun:test";

import {
  legacyMemoryRedirect,
  MEMORIES_HOME_URL,
  libraryMemoryUrl,
  memoriesHomeUrl,
  memoryReaderUrl,
  readMemorySubject,
  clearWriteMemoryRequest,
  legacyLibraryRedirect,
  legacyNewMemoryRedirect,
  libraryFileUrl,
  libraryFolderUrl,
  librarySharedUrl,
  parseLibrarySharedUrl,
  parseLibraryMemoryUrl,
  parseLibraryUrl,
  readWriteMemoryRequest,
  writeMemoryUrl,
} from "./library-url";

describe("memory URLs", () => {
  test("carry the agent subject and drop the default", () => {
    expect(memoryReaderUrl(7, "user")).toBe("/library/memories/7");
    expect(memoryReaderUrl(7, "agent")).toBe("/library/memories/7?subject=agent");
    expect(memoriesHomeUrl("user")).toBe("/timeline");
    expect(memoriesHomeUrl("agent")).toBe("/timeline?subject=agent");
    expect(readMemorySubject(new URLSearchParams("subject=agent"))).toBe("agent");
    expect(readMemorySubject(new URLSearchParams("subject=story"))).toBe("user");
    expect(readMemorySubject(new URLSearchParams())).toBe("user");
  });

  test("round-trip the reader URL", () => {
    expect(libraryMemoryUrl(12)).toBe("/library/memories/12");
    expect(parseLibraryMemoryUrl(libraryMemoryUrl(12))).toEqual({
      kind: "read",
      rawId: "12",
    });
  });

  test("parse the index, new form, and an invalid id", () => {
    expect(parseLibraryMemoryUrl("/library/memories")).toEqual({ kind: "index" });
    expect(parseLibraryMemoryUrl("/library/memories/")).toEqual({ kind: "index" });
    expect(parseLibraryMemoryUrl("/library/memories/new")).toEqual({ kind: "new" });
    expect(parseLibraryMemoryUrl("/library/memories/abc")).toEqual({
      kind: "read",
      rawId: "abc",
    });
    expect(parseLibraryMemoryUrl("/library/memories/1/2")).toBeNull();
    expect(parseLibraryMemoryUrl("/library/files/3")).toBeNull();
  });

  test("build query strings", () => {
    expect(MEMORIES_HOME_URL).toBe("/timeline");
    expect(writeMemoryUrl([3, 4])).toBe(
      "/timeline?write=memory&supersedes=3&supersedes=4",
    );
    expect(writeMemoryUrl()).toBe("/timeline?write=memory");
  });

  test("the retired new-memory page redirects to the Timeline dialog", () => {
    expect(legacyNewMemoryRedirect("?supersedes=3&supersedes=4&x=1")).toBe(
      "/timeline?write=memory&supersedes=3&supersedes=4",
    );
    expect(legacyNewMemoryRedirect("")).toBe("/timeline?write=memory");
  });

  test("read and clear the Write memory dialog request", () => {
    const params = new URLSearchParams(
      "range=30&write=memory&supersedes=3&supersedes=4",
    );
    expect(readWriteMemoryRequest(params)).toEqual({ supersedes: "3, 4" });
    expect(readWriteMemoryRequest(new URLSearchParams("write=file"))).toBeNull();
    expect(readWriteMemoryRequest(new URLSearchParams(""))).toBeNull();
    expect(clearWriteMemoryRequest(params).toString()).toBe("range=30");
  });

  test("redirect legacy memory URLs", () => {
    // The Library has no Memories tab; the bare index opens the Timeline.
    expect(legacyMemoryRedirect("/memory", "")).toBe("/timeline");
    expect(legacyMemoryRedirect("/memory/", "?q=tea")).toBe("/timeline");
    expect(legacyMemoryRedirect("/memory/new", "?supersedes=3&supersedes=4")).toBe(
      "/library/memories/new?supersedes=3&supersedes=4",
    );
    expect(legacyMemoryRedirect("/memory/12", "?x=1")).toBe(
      "/library/memories/12?x=1",
    );
    expect(legacyMemoryRedirect("/memory/abc", "")).toBe("/library/memories/abc");
    expect(legacyMemoryRedirect("/library", "")).toBeNull();
    expect(legacyMemoryRedirect("/memoryx", "")).toBeNull();
  });

  test("memory paths are not folder or file routes", () => {
    expect(parseLibraryUrl("/library/memories")).toBeNull();
  });
});

describe("retired Media URLs", () => {
  test("redirect media paths to the same Files resource", () => {
    expect(legacyLibraryRedirect("/library/media", "")).toEqual({ to: "/library" });
    expect(legacyLibraryRedirect("/library/media/", "?q=x")).toEqual({
      to: "/library?q=x",
    });
    expect(legacyLibraryRedirect("/library/media/folders/a%20b", "")).toEqual({
      to: "/library/folders/a%20b",
    });
    expect(legacyLibraryRedirect("/library/media/files/7", "?chunk=2")).toEqual({
      to: "/library/files/7?chunk=2",
    });
  });

  test("redirect legacy media query links to Files", () => {
    expect(legacyLibraryRedirect("/library", "?tab=media&media=9")).toEqual({
      to: "/library/files/9",
    });
    expect(legacyLibraryRedirect("/library", "?tab=media&path=/a")).toEqual({
      to: "/library/folders/a",
    });
  });

  test("media is no longer a canonical collection", () => {
    expect(parseLibraryUrl("/library/media")).toBeNull();
    expect(parseLibraryUrl("/library/files/7")).toEqual({
      folderPath: null,
      fileId: 7,
    });
    expect(libraryFileUrl(7)).toBe("/library/files/7");
    expect(libraryFolderUrl("/a")).toBe("/library/folders/a");
  });
});

describe("shared-with-me URLs", () => {
  test("build and parse the index and one share", () => {
    expect(librarySharedUrl()).toBe("/library/shared");
    expect(librarySharedUrl(12)).toBe("/library/shared/12");
    expect(librarySharedUrl(12, "/a b/c")).toBe("/library/shared/12?path=%2Fa+b%2Fc");
    expect(parseLibrarySharedUrl("/library/shared")).toEqual({ kind: "index" });
    expect(parseLibrarySharedUrl("/library/shared/12/")).toEqual({ kind: "share", shareId: 12 });
  });

  test("reject anything that is not a positive id", () => {
    expect(parseLibrarySharedUrl("/library/shared/0")).toBeNull();
    expect(parseLibrarySharedUrl("/library/shared/abc")).toBeNull();
    expect(parseLibrarySharedUrl("/library/shared/1/2")).toBeNull();
    expect(parseLibrarySharedUrl("/library/files/1")).toBeNull();
  });
});
