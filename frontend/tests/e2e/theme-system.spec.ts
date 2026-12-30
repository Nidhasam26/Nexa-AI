import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const suffix = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${suffix}@example.com`;
}

async function maybeCapture(
  page: import("@playwright/test").Page,
  fileName: string
): Promise<void> {
  const dir = process.env.NEXA_AFTER_SCREENSHOT_DIR;
  if (!dir) {
    return;
  }
  fs.mkdirSync(dir, { recursive: true });
  await page.screenshot({ path: path.join(dir, fileName), fullPage: false });
}

test.describe("NEXA-AI Theme System (Dark / Light / System) & Visual Refinement", () => {
  test("supports Dark, Light, and System modes, persists across reloads without flash or storage leaks, and styles all workspaces", async ({
    page,
  }) => {
    test.setTimeout(90_000);
    const pageErrors: string[] = [];
    const consoleErrors: string[] = [];
    const cspViolations: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        consoleErrors.push(msg.text());
      }
    });
    await page.addInitScript(() => {
      window.addEventListener("securitypolicyviolation", (event) => {
        (
          window as unknown as { __cspViolations?: string[] }
        ).__cspViolations?.push(`${event.violatedDirective}:${event.blockedURI}`);
      });
      (window as unknown as { __cspViolations: string[] }).__cspViolations = [];
    });

    await page.setViewportSize({ width: 1440, height: 900 });

    // 1. Default System tracks OS prefers-color-scheme
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/login");
    await expect(page.locator("html")).toHaveAttribute("data-theme-preference", "system");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect(page.getByTestId("theme-option-system")).toHaveAttribute("aria-pressed", "true");
    const darkLoginBg = await page.evaluate(
      () => getComputedStyle(document.body).backgroundColor
    );
    expect(darkLoginBg).toBe("rgb(11, 15, 25)");
    await maybeCapture(page, "after_login_dark.png");

    await page.emulateMedia({ colorScheme: "light" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await expect
      .poll(() =>
        page.evaluate(() => getComputedStyle(document.body).backgroundColor)
      )
      .toBe("rgb(248, 250, 252)");
    await page.waitForTimeout(200);
    await maybeCapture(page, "after_login_light.png");

    // 2. Switch to Dark explicitly on /login and register a real account
    await page.getByTestId("theme-option-dark").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme-preference", "dark");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");

    const email = uniqueEmail("theme_e2e");
    const password = "Theme-E2E-Strong-Password-2026!";

    await page.getByRole("tab", { name: "Create account" }).click();
    await page.getByLabel("Display name").fill("Theme Inspector");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 20_000 });

    // Confirm dark preference persisted across navigation and zero localStorage pollution
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    const storageCounts = await page.evaluate(() => ({
      localLen: Object.keys(window.localStorage).length,
      sessionLen: Object.keys(window.sessionStorage).length,
    }));
    expect(storageCounts).toEqual({ localLen: 0, sessionLen: 0 });
    await expect(page.getByTestId("chat-welcome-screen")).toBeVisible();
    await maybeCapture(page, "after_chat_welcome_dark.png");

    // 3. Switch to Light mode in header, verify SSR emits data-theme="light" (zero FOUC), send message
    await page.getByTestId("theme-option-light").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme-preference", "light");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await expect
      .poll(() =>
        page.evaluate(() => getComputedStyle(document.body).backgroundColor)
      )
      .toBe("rgb(248, 250, 252)");

    await maybeCapture(page, "after_chat_welcome_light.png");

    // Verify SSR HTML already contains data-theme="light" before JS hydration
    const ssrChatResponse = await page.request.get("/chat");
    expect(ssrChatResponse.status()).toBe(200);
    const ssrHtml = await ssrChatResponse.text();
    expect(ssrHtml).toContain('data-theme="light"');

    // Reload page and confirm Light persists before and after hydration
    await page.addInitScript(() => {
      document.addEventListener("DOMContentLoaded", () => {
        (
          window as unknown as { __domLoadedTheme?: string }
        ).__domLoadedTheme = document.documentElement.dataset.theme;
      });
    });
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    const domLoadedTheme = await page.evaluate(
      () => (window as unknown as { __domLoadedTheme?: string }).__domLoadedTheme
    );
    expect(domLoadedTheme).toBe("light");

    // Send a real message and capture Dark & Light active conversation views
    await page.getByLabel("Message Nexa-AI").fill("What can you help me with using your knowledge base and rules?");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(page.getByTestId("message-bubble-assistant").first()).toBeVisible({
      timeout: 30_000,
    });
    await page.waitForTimeout(800);
    await maybeCapture(page, "after_chat_active_light.png");

    await page.getByTestId("theme-option-dark").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await page.waitForTimeout(250);
    await maybeCapture(page, "after_chat_active_dark.png");

    // Switch back to Light via profile dropdown menu
    await page.getByTestId("profile-menu-button").click();
    const dropdown = page.getByTestId("profile-menu-dropdown");
    await expect(dropdown).toBeVisible();
    await dropdown.getByTestId("theme-menu-option-light").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await page.keyboard.press("Escape");
    await expect(dropdown).toBeHidden();

    // Check Intelligence & Evidence drawer in Light mode
    await page.getByTestId("toggle-context-panel").click();
    await expect(page.getByTestId("agent-context-drawer")).toBeVisible();
    await page.getByRole("button", { name: "Close intelligence and evidence context" }).click();

    // 4. Account Appearance panel & Knowledge / Rules pages in Light mode
    await page.getByTestId("profile-menu-button").click();
    await page.getByTestId("profile-menu-dropdown").getByTestId("menu-account-settings").click();
    await expect(page).toHaveURL(/\/account$/);
    await expect(page.getByTestId("settings-appearance-section")).toBeVisible();
    await expect(page.getByTestId("theme-panel-option-light")).toHaveAttribute("aria-pressed", "true");
    await maybeCapture(page, "after_account_light.png");

    await page.goto("/knowledge");
    await expect(page.getByRole("heading", { name: "Knowledge Management" })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await maybeCapture(page, "after_knowledge_light.png");

    await page.goto("/rules");
    await expect(
      page.getByRole("heading", { name: "Declarative Knowledge Rules" })
    ).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await maybeCapture(page, "after_rules_light.png");

    // 5. Switch to System via /account panel and verify dynamic light -> dark switch
    await page.goto("/account");
    await page.getByTestId("theme-panel-option-system").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme-preference", "system");
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await page.emulateMedia({ colorScheme: "light" });
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");

    // 6. Tablet (768x1024) & Mobile (390x844) responsiveness in Light & Dark without overflow
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.goto("/chat");
    await expect(page.getByTestId("message-bubble-assistant").first()).toBeVisible({
      timeout: 15_000,
    });
    const tabletOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > document.documentElement.clientWidth
    );
    expect(tabletOverflow).toBe(false);

    await page.setViewportSize({ width: 390, height: 844 });
    const mobileOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > document.documentElement.clientWidth
    );
    expect(mobileOverflow).toBe(false);
    await maybeCapture(page, "after_chat_mobile_light.png");

    await page.getByTestId("theme-option-dark").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await page.waitForTimeout(200);
    await maybeCapture(page, "after_chat_mobile_dark.png");

    const recordedViolations = await page.evaluate(
      () => (window as unknown as { __cspViolations?: string[] }).__cspViolations ?? []
    );
    cspViolations.push(...recordedViolations);
    expect(cspViolations).toEqual([]);

    // Clean up test user conversations
    const loginResp = await page.request.post("/api/v1/auth/login", {
      data: { email, password },
    });
    if (loginResp.ok()) {
      const { access_token } = (await loginResp.json()) as { access_token: string };
      const convResp = await page.request.get("/api/v1/conversations?limit=50", {
        headers: { Authorization: `Bearer ${access_token}` },
      });
      if (convResp.ok()) {
        const list = (await convResp.json()) as { items: Array<{ id: string }> };
        for (const item of list.items) {
          await page.request.delete(`/api/v1/conversations/${item.id}`, {
            headers: { Authorization: `Bearer ${access_token}` },
          });
        }
      }
    }

    expect(pageErrors).toEqual([]);
    expect(consoleErrors).toEqual([]);
  });
});
