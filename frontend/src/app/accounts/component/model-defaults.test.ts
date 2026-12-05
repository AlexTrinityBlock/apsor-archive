// @ts-expect-error Bun provides this module at test time.
import { describe, expect, test } from "bun:test";

import { effortSuggestions } from "../../../lib/reasoning-effort";
import {
  connectionFingerprint,
  connectionPayload,
  effectiveConnection,
  prefillFromEndpoint,
  storedUsesDefaults,
  type ConnectionFields,
} from "./model-defaults";

const ENDPOINT = { model: "deepseek-pro", reasoning_effort: "high" };

function fields(overrides: Partial<ConnectionFields> = {}): ConnectionFields {
  return {
    endpointId: "3",
    model: "",
    effort: "",
    useDefaults: true,
    ...overrides,
  };
}

describe("effectiveConnection", () => {
  test("defaults mode sends the endpoint's model and effort", () => {
    expect(
      effectiveConnection(fields({ model: "typed", effort: "low" }), ENDPOINT),
    ).toEqual({ model: "deepseek-pro", effort: "high" });
  });

  test("an endpoint without a default effort omits it", () => {
    expect(effectiveConnection(fields(), { model: "m" })).toEqual({
      model: "m",
      effort: "",
    });
  });

  test("override mode keeps typed values and an empty effort omits", () => {
    expect(
      effectiveConnection(
        fields({ useDefaults: false, model: " own ", effort: "" }),
        ENDPOINT,
      ),
    ).toEqual({ model: "own", effort: "" });
  });

  test("a blank override model falls back to the endpoint's model", () => {
    expect(
      effectiveConnection(
        fields({ useDefaults: false, model: "  ", effort: "max" }),
        ENDPOINT,
      ),
    ).toEqual({ model: "deepseek-pro", effort: "max" });
  });
});

describe("connectionPayload", () => {
  test("defaults mode stores null for both fields", () => {
    expect(connectionPayload(fields({ model: "x", effort: "y" }))).toEqual({
      model: null,
      effort: null,
    });
  });

  test("override mode stores trimmed values and the explicit omit", () => {
    expect(
      connectionPayload(
        fields({ useDefaults: false, model: " m ", effort: "  " }),
      ),
    ).toEqual({ model: "m", effort: "" });
    expect(
      connectionPayload(fields({ useDefaults: false, model: "", effort: "low" })),
    ).toEqual({ model: null, effort: "low" });
  });
});

describe("prefill and stored state", () => {
  test("prefill copies the endpoint defaults into the fields", () => {
    expect(prefillFromEndpoint(fields({ useDefaults: false }), ENDPOINT)).toEqual(
      fields({ useDefaults: false, model: "deepseek-pro", effort: "high" }),
    );
    expect(prefillFromEndpoint(fields(), undefined)).toEqual(fields());
  });

  test("only a stored pair of nulls follows the endpoint", () => {
    expect(storedUsesDefaults(null, null)).toBe(true);
    expect(storedUsesDefaults("m", null)).toBe(false);
    expect(storedUsesDefaults(null, "")).toBe(false);
  });

  test("the fingerprint is empty without an endpoint", () => {
    expect(connectionFingerprint("", { model: "m", effort: "" })).toBe("");
    expect(connectionFingerprint("3", { model: "m", effort: "low" })).toBe(
      "3|m|low",
    );
  });
});

describe("effortSuggestions", () => {
  test("known kinds have their own list and unknown kinds the widest", () => {
    expect(effortSuggestions("anthropic")).toContain("xhigh");
    expect(effortSuggestions("deepseek")).toContain("none");
    expect(effortSuggestions("something-else")).toContain("minimal");
  });
});
