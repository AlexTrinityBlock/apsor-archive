// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { readToolOutput } from "./tool-output";
import { readToolResultMeta, type ResourceMeta } from "./types";

const RESOURCE: ResourceMeta = {
  resourceType: "file",
  resourceId: 7,
  viewerUrl: "/viewer/file/7",
  title: "report.pdf",
  mimeType: "application/pdf",
  rawFilePath: "uploads/report.pdf",
  chunk: null,
  page: null,
  thumbnail: null,
  excerpt: null,
  previewText: null,
  previewTextTruncated: false,
  livePreview: false,
  previewTable: null,
  version: null,
  sizeBytes: null,
  memorySubject: null,
};

function plotData(): Record<string, unknown> {
  return {
    tool: "render_plot",
    plot: {
      version: 1,
      format: "plotly",
      title: "Monthly totals",
      caption: null,
      figure: { data: [{ type: "bar", x: ["Jan"], y: [4] }] },
      stats: null,
    },
  };
}

describe("readToolOutput", () => {
  test("a valid chart is presented output", () => {
    const output = readToolOutput({ data: plotData(), resource: null });

    expect(output.hasPlot).toBe(true);
    expect(output.presented).toBe(true);
  });

  test("a presented resource is output even without a preview", () => {
    const output = readToolOutput({ data: null, resource: RESOURCE });

    expect(output.hasResource).toBe(true);
    expect(output.presented).toBe(true);
  });

  test("diagnostic tool results stay folded", () => {
    const output = readToolOutput({
      data: { tool: "web_search", results: [] },
      resource: null,
    });

    expect(output.hasPlot).toBe(false);
    expect(output.hasResource).toBe(false);
    expect(output.presented).toBe(false);
  });

  test("read_file, read_memory, and historical present_resource cards all render", () => {
    const cards: [string, Record<string, unknown>][] = [
      [
        "read_file",
        {
          resource_type: "file",
          resource_id: 7,
          viewer_url: "/viewer/file/7?chunk=1",
          title: "report.pdf",
          chunk: 1,
        },
      ],
      [
        "read_memory",
        {
          resource_type: "memory",
          resource_id: 3,
          viewer_url: "/viewer/memory/3",
          title: "Plum tree",
          excerpt: "We planted the plum tree.",
        },
      ],
      [
        "present_resource",
        {
          resource_type: "file",
          resource_id: 7,
          viewer_url: "/viewer/file/7",
          title: "report.pdf",
        },
      ],
    ];
    for (const [tool, resource] of cards) {
      const meta = readToolResultMeta({
        id: 1,
        kind: "pi.tool-result",
        model: [],
        data: { tool, status: "ok", resource },
      } as unknown as Parameters<typeof readToolResultMeta>[0]);
      expect(meta.resource?.resourceType).toBe(resource.resource_type as "file" | "memory");
      expect(readToolOutput(meta).presented).toBe(true);
    }
    const plain = readToolResultMeta({
      id: 2,
      kind: "pi.tool-result",
      model: [],
      data: { tool: "read_file", status: "ok", chunks: [] },
    } as unknown as Parameters<typeof readToolResultMeta>[0]);
    expect(readToolOutput(plain).presented).toBe(false);
  });

  test("a malformed plot is not presented as a chart", () => {
    const output = readToolOutput({
      data: { tool: "render_plot", plot: { title: "Broken" } },
      resource: null,
    });

    expect(output.hasPlot).toBe(false);
    expect(output.presented).toBe(false);
  });
});
