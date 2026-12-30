import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { describe, it } from "node:test";
import vm from "node:vm";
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

const themeLib = loadTsModule("src/lib/theme.ts") as {
  parseThemePreference: (raw: unknown) => "dark" | "light" | "system";
  resolveTheme: (pref: "dark" | "light" | "system", sysDark: boolean) => "dark" | "light";
  readThemeCookie: (cookieStr: string | null | undefined) => "dark" | "light" | "system";
  buildThemeCookieString: (pref: "dark" | "light" | "system", isHttps?: boolean) => string;
  THEME_INIT_SCRIPT: string;
};

describe("NEXA-AI Theme Helpers", () => {
  it("parses valid preferences and defaults invalid values to system", () => {
    assert.equal(themeLib.parseThemePreference("dark"), "dark");
    assert.equal(themeLib.parseThemePreference("LIGHT"), "light");
    assert.equal(themeLib.parseThemePreference("system"), "system");
    assert.equal(themeLib.parseThemePreference("invalid"), "system");
    assert.equal(themeLib.parseThemePreference(null), "system");
  });

  it("resolves theme preference cleanly against OS prefers-color-scheme", () => {
    assert.equal(themeLib.resolveTheme("dark", false), "dark");
    assert.equal(themeLib.resolveTheme("light", true), "light");
    assert.equal(themeLib.resolveTheme("system", true), "dark");
    assert.equal(themeLib.resolveTheme("system", false), "light");
  });

  it("reads and formats nexa_theme cookie cleanly without touching unrelated cookies", () => {
    assert.equal(themeLib.readThemeCookie("nexa_csrf_token=abc; nexa_theme=light"), "light");
    assert.equal(themeLib.readThemeCookie("other_nexa_theme=light; nexa_theme=dark"), "dark");
    assert.equal(themeLib.readThemeCookie("nexa_csrf_token=abc"), "system");
    assert.equal(themeLib.readThemeCookie("nexa_theme=%ZZ"), "system");
    assert.equal(
      themeLib.buildThemeCookieString("light", false),
      "nexa_theme=light; Path=/; Max-Age=31536000; SameSite=Lax"
    );
    assert.match(themeLib.buildThemeCookieString("dark", true), /; Secure$/);
  });

  it("executes THEME_INIT_SCRIPT before paint without touching localStorage", () => {
    const runInit = (cookie: string, prefersDark: boolean) => {
      const classes = new Set<string>();
      const localStorageWrites: string[] = [];
      const root = {
        dataset: {} as Record<string, string>,
        style: {} as Record<string, string>,
        classList: {
          toggle(name: string, force?: boolean) {
            if (force) classes.add(name);
            else classes.delete(name);
          },
        },
      };
      const sandbox = {
        document: {
          cookie,
          documentElement: root,
        },
        window: {
          matchMedia: () => ({ matches: prefersDark }),
          localStorage: {
            setItem: (k: string) => localStorageWrites.push(k),
          },
        },
      };
      vm.runInNewContext(themeLib.THEME_INIT_SCRIPT, sandbox);
      return { root, classes, localStorageWrites };
    };

    const lightCookieRun = runInit("nexa_theme=light", true);
    assert.equal(lightCookieRun.root.dataset.themePreference, "light");
    assert.equal(lightCookieRun.root.dataset.theme, "light");
    assert.equal(lightCookieRun.classes.has("dark"), false);
    assert.equal(lightCookieRun.classes.has("light"), true);
    assert.equal(lightCookieRun.root.style.colorScheme, "light");
    assert.deepEqual(lightCookieRun.localStorageWrites, []);

    const systemDarkRun = runInit("", true);
    assert.equal(systemDarkRun.root.dataset.themePreference, "system");
    assert.equal(systemDarkRun.root.dataset.theme, "dark");
    assert.equal(systemDarkRun.classes.has("dark"), true);

    const systemLightRun = runInit("nexa_theme=system", false);
    assert.equal(systemLightRun.root.dataset.themePreference, "system");
    assert.equal(systemLightRun.root.dataset.theme, "light");
    assert.equal(systemLightRun.classes.has("light"), true);
  });
});
