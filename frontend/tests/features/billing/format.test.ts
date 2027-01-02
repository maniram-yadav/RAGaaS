import { describe, expect, it } from "vitest";

import { formatMoney, planLimits } from "../../../features/billing/format";
import { plan } from "./helpers";

describe("formatMoney", () => {
  it.each([
    [2_900, "USD", "$29.00"],
    [1_999, "EUR", "€19.99"],
    [-500, "USD", "-$5.00"],
    [500, "JPY", "¥500"],
    [0, "USD", "$0.00"],
  ])("%s %s is %s", (amount, currency, text) => {
    expect(formatMoney(amount, currency)).toBe(text);
  });
});

describe("planLimits", () => {
  it("lists only the enforced quotas", () => {
    expect(planLimits(plan())).toEqual(["500 documents", "2,000,000 chat tokens per month"]);
  });

  it("calls a quota that the plan doesn't name unlimited, but not one of 0", () => {
    expect(planLimits(plan({ quotas_json: { max_docs: 0 } }))).toEqual([
      "0 documents",
      "Unlimited chat tokens per month",
    ]);
  });
});
