import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { createRequire } from "node:module";
import path from "node:path";
import vm from "node:vm";
import fs from "node:fs";
import ts from "typescript";

const require = createRequire(import.meta.url);

function loadTsModule(relPath: string) {
  const fullPath = path.resolve(process.cwd(), relPath);
  const source = fs.readFileSync(fullPath, "utf8");
  const transpiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} as Record<string, unknown> };
  const fn = new vm.Script(
    `(function(exports, require, module, __filename, __dirname) { ${transpiled.outputText} \n})`,
    { filename: fullPath }
  ).runInThisContext();
  fn(mod.exports, require, mod, fullPath, path.dirname(fullPath));
  return mod.exports;
}

const authValidation = loadTsModule("src/lib/authValidation.ts") as {
  MIN_PASSWORD_LENGTH: number;
  MAX_PASSWORD_LENGTH: number;
  validateAuthSubmission: (params: {
    mode: "login" | "register";
    email: string;
    displayName: string;
    password: string;
  }) => { ok: true; email: string; displayName: string } | { ok: false; error: string };
  evaluatePasswordGuidance: (password: string) => {
    length: number;
    ready: boolean;
    fillPercent: number;
    message: string;
  };
  deriveMascotMood: (params: {
    submitting: boolean;
    hasError: boolean;
    activeField: "none" | "name" | "email" | "password";
    showPassword: boolean;
  }) => string;
};

describe("NEXA-AI authentication validation & mascot mood derivation", () => {
  it("validates login email and password strictly without mutating password spaces", () => {
    assert.deepEqual(
      authValidation.validateAuthSubmission({
        mode: "login",
        email: "   ",
        displayName: "",
        password: "secret",
      }),
      { ok: false, error: "Please enter your email address." }
    );

    assert.deepEqual(
      authValidation.validateAuthSubmission({
        mode: "login",
        email: "not-an-email",
        displayName: "",
        password: "secret",
      }),
      { ok: false, error: "Please enter a valid email address." }
    );

    assert.deepEqual(
      authValidation.validateAuthSubmission({
        mode: "login",
        email: "alex@example.com",
        displayName: "",
        password: "",
      }),
      { ok: false, error: "Please enter your password." }
    );

    assert.deepEqual(
      authValidation.validateAuthSubmission({
        mode: "login",
        email: "  alex@example.com  ",
        displayName: "",
        password: "any-password",
      }),
      { ok: true, email: "alex@example.com", displayName: "" }
    );
  });

  it("enforces display name and 12–128 character bounds on registration", () => {
    assert.deepEqual(
      authValidation.validateAuthSubmission({
        mode: "register",
        email: "alex@example.com",
        displayName: "   ",
        password: "LongEnoughPassword123",
      }),
      { ok: false, error: "Please enter a display name." }
    );

    assert.deepEqual(
      authValidation.validateAuthSubmission({
        mode: "register",
        email: "alex@example.com",
        displayName: "Alex Rivera",
        password: "short",
      }),
      { ok: false, error: "Password must be at least 12 characters long." }
    );

    assert.deepEqual(
      authValidation.validateAuthSubmission({
        mode: "register",
        email: "alex@example.com",
        displayName: "Alex Rivera",
        password: "x".repeat(129),
      }),
      { ok: false, error: "Password must not exceed 128 characters." }
    );

    assert.deepEqual(
      authValidation.validateAuthSubmission({
        mode: "register",
        email: " alex@example.com ",
        displayName: " Alex Rivera ",
        password: "ValidPassphrase12!",
      }),
      { ok: true, email: "alex@example.com", displayName: "Alex Rivera" }
    );
  });

  it("computes accurate password guidance progress and readiness", () => {
    const empty = authValidation.evaluatePasswordGuidance("");
    assert.equal(empty.ready, false);
    assert.equal(empty.fillPercent, 0);
    assert.match(empty.message, /12–128 characters/);

    const partial = authValidation.evaluatePasswordGuidance("abc123");
    assert.equal(partial.ready, false);
    assert.equal(partial.fillPercent, 50);
    assert.match(partial.message, /6 more characters/);

    const ready = authValidation.evaluatePasswordGuidance("ValidPassphrase12!");
    assert.equal(ready.ready, true);
    assert.equal(ready.fillPercent, 100);
    assert.match(ready.message, /Ready \(18\/128 characters\)/);
  });

  it("derives mascot mood transitions cleanly with submitting and error precedence", () => {
    assert.equal(
      authValidation.deriveMascotMood({
        submitting: true,
        hasError: true,
        activeField: "password",
        showPassword: false,
      }),
      "submitting"
    );
    assert.equal(
      authValidation.deriveMascotMood({
        submitting: false,
        hasError: true,
        activeField: "email",
        showPassword: false,
      }),
      "error"
    );
    assert.equal(
      authValidation.deriveMascotMood({
        submitting: false,
        hasError: false,
        activeField: "password",
        showPassword: false,
      }),
      "typing_password"
    );
    assert.equal(
      authValidation.deriveMascotMood({
        submitting: false,
        hasError: false,
        activeField: "password",
        showPassword: true,
      }),
      "focused"
    );
    assert.equal(
      authValidation.deriveMascotMood({
        submitting: false,
        hasError: false,
        activeField: "none",
        showPassword: false,
      }),
      "welcome"
    );
  });
});
