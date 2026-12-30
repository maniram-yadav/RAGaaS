import { describe, expect, it } from "vitest";

import { normalizeEmail, validateLogin, validateSignup } from "../../../features/auth/validation";

const valid = { name: "Ada", email: "ada@example.com", password: "12345678" };

describe("validateSignup mirrors the backend's SignupRequest", () => {
  it("accepts valid input, including both ends of each length limit", () => {
    expect(validateSignup(valid)).toEqual({});
    expect(validateSignup({ ...valid, password: "p".repeat(128) })).toEqual({});
    expect(validateSignup({ ...valid, name: "n".repeat(255) })).toEqual({});
  });

  it.each([
    ["name", ""],
    ["name", "n".repeat(256)],
    ["password", "1234567"],
    ["password", "p".repeat(129)],
    ["email", ""],
    ["email", "ada"],
    ["email", "ada@localhost"],
    ["email", "ada @example.com"],
  ])("rejects %s = %j", (field, value) => {
    expect(Object.keys(validateSignup({ ...valid, [field]: value }))).toEqual([field]);
  });

  it("counts characters like the backend, not UTF-16 units", () => {
    expect(validateSignup({ ...valid, password: "😀".repeat(7) })).toHaveProperty("password");
    expect(validateSignup({ ...valid, password: "😀".repeat(128) })).toEqual({});
  });
});

describe("validateLogin", () => {
  it("requires both fields but applies no password length rule", () => {
    expect(Object.keys(validateLogin({ email: "", password: "" }))).toEqual(["email", "password"]);
    expect(validateLogin({ email: valid.email, password: "x" })).toEqual({});
  });
});

describe("normalizeEmail", () => {
  it("trims and lowercases only the domain", () => {
    expect(normalizeEmail("  Ada@Example.COM ")).toBe("Ada@example.com");
    expect(normalizeEmail("ada")).toBe("ada");
  });
});
