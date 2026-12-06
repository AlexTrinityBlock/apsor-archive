// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { classifyFile, parseCsv, prettyJson } from "./viewer-utils";

describe("classifyFile", () => {
  test("renders structured text formats as text", () => {
    for (const extension of [".jsonl", ".toml", ".ini", ".env"]) {
      expect(
        classifyFile({
          mime_type: "application/octet-stream",
          extension,
        }),
      ).toBe("text");
    }
  });

  test("keeps JSON, CSV, and Markdown on their dedicated viewers", () => {
    expect(
      classifyFile({ mime_type: "application/json", extension: ".json" }),
    ).toBe("json");
    expect(classifyFile({ mime_type: "text/csv", extension: ".csv" })).toBe(
      "csv",
    );
    expect(
      classifyFile({ mime_type: "text/markdown", extension: ".md" }),
    ).toBe("markdown");
  });

  test("recognizes uppercase spreadsheet and presentation extensions", () => {
    expect(
      classifyFile({
        mime_type: "application/octet-stream",
        extension: ".XLSX",
      }),
    ).toBe("spreadsheet");
    expect(
      classifyFile({
        mime_type: "application/octet-stream",
        extension: ".XLSM",
      }),
    ).toBe("spreadsheet");
    expect(
      classifyFile({
        mime_type: "application/octet-stream",
        extension: ".PPTX",
      }),
    ).toBe("pptx");
  });

  test("recognizes a macro-enabled workbook by MIME alone", () => {
    expect(
      classifyFile({
        mime_type: "application/vnd.ms-excel.sheet.macroEnabled.12",
        extension: "",
      }),
    ).toBe("spreadsheet");
  });
});

describe("parseCsv", () => {
  test("ignores commas inside quoted fields when detecting the delimiter", () => {
    const table = parseCsv(
      [
        "id;description",
        '1;"alpha, beta, gamma"',
        '2;"delta, epsilon; zeta"',
      ].join("\n"),
    );

    expect(table.headers).toEqual(["id", "description"]);
    expect(table.rows).toEqual([
      ["1", "alpha, beta, gamma"],
      ["2", "delta, epsilon; zeta"],
    ]);
  });

  test("follows RFC 4180: a quote opens a field only right after the delimiter", () => {
    // Matches the backend chat mini-table, which reads CSV the same way.
    expect(parseCsv('first,second\na,"b,c"').rows).toEqual([["a", "b,c"]]);
    expect(parseCsv('first,second,third\na, "b,c"').rows).toEqual([["a", ' "b', 'c"']]);
  });

  test("detects tabs, strips a BOM, and skips blank rows", () => {
    const table = parseCsv("\uFEFFname\tage\n\n  \t \nAda\t36\n");

    expect(table.headers).toEqual(["name", "age"]);
    expect(table.rows).toEqual([["Ada", "36"]]);
  });

  test("keeps the row and column display limits", () => {
    const header = Array.from({ length: 45 }, (_, index) => `c${index}`).join(",");
    const row = Array.from({ length: 45 }, () => "x").join(",");
    const table = parseCsv([header, ...Array.from({ length: 502 }, () => row)].join("\n"));

    expect(table.headers).toHaveLength(40);
    expect(table.rows).toHaveLength(500);
    expect(table.rows[0]).toHaveLength(40);
    expect(table.totalRows).toBe(502);
    expect(table.truncated).toBe(true);
  });
});

describe("prettyJson", () => {
  test("accepts JSON with a leading byte-order mark", () => {
    const result = prettyJson('\uFEFF{"title":"archive","count":2}');

    expect(result.valid).toBe(true);
    expect(result.formatted).toBe(
      ['{', '  "title": "archive",', '  "count": 2', "}"].join("\n"),
    );
  });
});

describe("every accepted upload type has a renderer", () => {
  // Mirrors backend ALLOWED_EXTENSIONS; browsers sometimes send a generic MIME,
  // so the extension alone must still pick the right renderer.
  const cases: ReadonlyArray<readonly [string, string, string]> = [
    [".md", "text/markdown", "markdown"],
    [".markdown", "application/octet-stream", "markdown"],
    [".txt", "text/plain", "text"],
    [".log", "application/octet-stream", "text"],
    [".csv", "text/csv", "csv"],
    [".json", "application/json", "json"],
    [".jsonl", "application/jsonl", "text"],
    [".toml", "application/toml", "text"],
    [".ini", "text/plain", "text"],
    [".env", "application/octet-stream", "text"],
    [".html", "text/html", "html"],
    [".htm", "application/octet-stream", "html"],
    [".svg", "image/svg+xml", "svg"],
    [".svg", "application/octet-stream", "svg"],
    [".xml", "application/xml", "text"],
    [".css", "text/css", "text"],
    [".js", "text/javascript", "text"],
    [".yaml", "application/yaml", "text"],
    [".yml", "application/octet-stream", "text"],
    [".pdf", "application/pdf", "pdf"],
    [".docx", "application/octet-stream", "docx"],
    [".pptx", "application/octet-stream", "pptx"],
    [".xlsx", "application/octet-stream", "spreadsheet"],
    [".xlsm", "application/vnd.ms-excel.sheet.macroEnabled.12", "spreadsheet"],
    [".xls", "application/vnd.ms-excel", "spreadsheet"],
    [".ods", "application/vnd.oasis.opendocument.spreadsheet", "spreadsheet"],
    [".jpg", "image/jpeg", "image"],
    [".jpeg", "application/octet-stream", "image"],
    [".png", "image/png", "image"],
    [".webp", "image/webp", "image"],
  ];
  for (const [extension, mime, kind] of cases) {
    test(`${extension} (${mime}) -> ${kind}`, () => {
      expect(classifyFile({ extension, mime_type: mime })).toBe(kind);
    });
  }
});
