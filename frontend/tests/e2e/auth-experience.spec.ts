import { expect, test } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

test.describe("NEXA-AI Premium Authentication & Robot Mascot Identity", () => {
  test("supports dedicated /register, password visibility & mascot reactions, login, protected routes, and logout against real backend", async ({
    page,
  }) => {
    const email = uniqueEmail("auth_exp");
    const password = "NexaAuthExperience2026!";

    // 1. Navigate to dedicated /register route on desktop
    await page.setViewportSize({ width: 1280, height: 840 });
    await page.goto("/register");

    await expect(page.getByTestId("auth-desktop-showcase")).toBeVisible();
    await expect(page.getByTestId("nexa-mascot-hero")).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Create your Nexa-AI account" })
    ).toBeVisible();
    await expect(page.getByTestId("auth-password-guidance")).toContainText(
      "Use 12–128 characters"
    );

    // Focus tracking and password visibility eye toggle drive mascot state cleanly
    await page.getByLabel("Display name").focus();
    await expect(page.getByTestId("nexa-mascot-hero")).toHaveAttribute(
      "data-mood",
      "focused"
    );

    await page.getByLabel("Display name").fill("Aria Patel");
    await page.getByLabel("Email address").fill(email);

    const passwordInput = page.getByLabel("Password", { exact: true });
    await passwordInput.focus();
    await expect(page.getByTestId("nexa-mascot-hero")).toHaveAttribute(
      "data-mood",
      "typing_password"
    );
    await passwordInput.fill("short");
    await expect(page.getByTestId("auth-password-guidance")).toContainText(
      "7 more characters needed"
    );

    await passwordInput.fill(password);
    await expect(page.getByTestId("auth-password-guidance")).toContainText(
      "Ready (23/128 characters)"
    );
    await expect(passwordInput).toHaveAttribute("type", "password");

    const toggleVisibility = page.getByTestId("toggle-password-visibility");
    await toggleVisibility.click();
    await expect(passwordInput).toHaveAttribute("type", "text");
    await expect(toggleVisibility).toHaveAttribute("aria-label", "Hide characters");
    await passwordInput.focus();
    await expect(page.getByTestId("nexa-mascot-hero")).toHaveAttribute(
      "data-mood",
      "focused"
    );

    await toggleVisibility.click();
    await expect(passwordInput).toHaveAttribute("type", "password");

    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });

    // 2. Authenticated users visiting /login or /register redirect automatically to /chat
    await page.goto("/login");
    await expect(page).toHaveURL(/\/chat$/, { timeout: 10_000 });
    await page.goto("/register");
    await expect(page).toHaveURL(/\/chat$/, { timeout: 10_000 });

    // 3. Logout redirects to /login and protected routes require authentication
    await page.getByRole("button", { name: /Aria Patel/i }).click();
    await page.getByRole("menuitem", { name: "Sign out", exact: true }).click();
    await expect(page).toHaveURL(/\/login$/, { timeout: 10_000 });
    await expect(
      page.getByRole("heading", { name: "Sign in to Nexa-AI" })
    ).toBeVisible();

    for (const protectedPath of ["/chat", "/knowledge", "/rules", "/account"]) {
      await page.goto(protectedPath);
      await expect(
        page.getByRole("heading", { name: "Sign in to Nexa-AI" })
      ).toBeVisible({ timeout: 10_000 });
    }

    // 4. Sign back in via /login with valid credentials
    await page.goto("/login");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });
  });

  test("handles invalid credentials, client validation errors, loading state, duplicate-submit prevention, and network failures", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 840 });
    await page.goto("/login");

    // 1. Client validation error
    await page.getByRole("button", { name: "Sign in" }).click();
    const errorAlert = page.getByTestId("auth-error-alert");
    await expect(errorAlert).toBeVisible();
    await expect(errorAlert).toContainText("Please enter your email address.");
    await expect(page.getByTestId("nexa-mascot-hero")).toHaveAttribute(
      "data-mood",
      "error"
    );

    // 2. Real backend invalid credentials (401)
    await page.getByLabel("Email address").fill(uniqueEmail("nonexistent"));
    await page.getByLabel("Password", { exact: true }).fill("WrongPassword12345!");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(errorAlert).toBeVisible({ timeout: 10_000 });
    await expect(errorAlert).toContainText("request_id=");
    await expect(page.getByTestId("nexa-mascot-hero")).toHaveAttribute(
      "data-mood",
      "error"
    );

    // Ensure stale server request_id does not leak into a subsequent client validation error
    await page.getByLabel("Email address").fill("");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(errorAlert).toContainText("Please enter your email address.");
    await expect(errorAlert).not.toContainText("request_id=");

    // 3. Loading state & duplicate-submit lock while request is in flight
    let interceptedCount = 0;
    let releaseLogin!: () => void;
    const loginGate = new Promise<void>((resolve) => {
      releaseLogin = resolve;
    });

    await page.route("**/api/v1/auth/login", async (route) => {
      interceptedCount += 1;
      await loginGate;
      await route.abort("failed");
    });

    const submitButton = page.getByTestId("auth-submit-button");
    await page.getByLabel("Email address").fill("retry-test@example.com");
    await page.getByLabel("Password", { exact: true }).fill("TestingLock12345!");

    await submitButton.click();
    await expect(submitButton).toBeDisabled();
    await expect(submitButton).toHaveAttribute("aria-busy", "true");
    await expect(submitButton).toContainText("Signing in...");
    await expect(page.getByTestId("nexa-mascot-hero")).toHaveAttribute(
      "data-mood",
      "submitting"
    );

    // Attempt programmatic Enter key / force click duplicate submit while disabled
    await page.getByLabel("Password", { exact: true }).press("Enter");
    expect(interceptedCount).toBe(1);

    // Release delayed network failure -> triggers friendly fallback error and unlocks form
    releaseLogin();
    await expect(errorAlert).toContainText(
      "Unable to reach the authentication service",
      { timeout: 10_000 }
    );
    await expect(submitButton).toBeEnabled();
    await page.unroute("**/api/v1/auth/login");

    // 4. Route links navigate cleanly between /login and /register
    await page.getByTestId("auth-switch-route-link").click();
    await expect(page).toHaveURL(/\/register$/);
    await page.getByTestId("auth-switch-route-link").click();
    await expect(page).toHaveURL(/\/login$/);
  });

  test("adapts across desktop, tablet, and narrow mobile viewports without horizontal overflow", async ({
    page,
  }) => {
    const viewports = [
      { name: "desktop-1440", width: 1440, height: 900, expectDesktop: true },
      { name: "laptop-1280", width: 1280, height: 840, expectDesktop: true },
      { name: "tablet-1024", width: 1024, height: 768, expectDesktop: true },
      { name: "tablet-768", width: 768, height: 1024, expectDesktop: false },
      { name: "mobile-390", width: 390, height: 844, expectDesktop: false },
      { name: "narrow-mobile", width: 320, height: 720, expectDesktop: false },
    ];

    for (const routePath of ["/login", "/register"]) {
      for (const vp of viewports) {
        await page.setViewportSize({ width: vp.width, height: vp.height });
        await page.goto(routePath);

        const activeShowcase = vp.expectDesktop
          ? page.getByTestId("auth-desktop-showcase")
          : page.getByTestId("auth-mobile-showcase");

        if (vp.expectDesktop) {
          await expect(page.getByTestId("auth-desktop-showcase")).toBeVisible();
          await expect(page.getByTestId("auth-mobile-showcase")).toBeHidden();
        } else {
          await expect(page.getByTestId("auth-mobile-showcase")).toBeVisible();
          await expect(page.getByTestId("nexa-mascot-compact")).toBeVisible();
          await expect(page.getByTestId("auth-desktop-showcase")).toBeHidden();
        }

        const showcaseBoxStyle = await activeShowcase.evaluate((el) => {
          const style = window.getComputedStyle(el);
          return {
            borderTopWidth: style.borderTopWidth,
            backgroundColor: style.backgroundColor,
            backgroundImage: style.backgroundImage,
            boxShadow: style.boxShadow,
          };
        });
        expect(showcaseBoxStyle.borderTopWidth).toBe("0px");
        expect(showcaseBoxStyle.backgroundColor).toBe("rgba(0, 0, 0, 0)");
        expect(showcaseBoxStyle.backgroundImage).toBe("none");
        expect(showcaseBoxStyle.boxShadow).toBe("none");

        const formRoot = page.getByTestId("auth-form-card");
        await expect(formRoot).toBeVisible();
        const formBoxStyle = await formRoot.evaluate((el) => {
          const style = window.getComputedStyle(el);
          return {
            borderTopWidth: style.borderTopWidth,
            backgroundColor: style.backgroundColor,
            backgroundImage: style.backgroundImage,
            boxShadow: style.boxShadow,
          };
        });
        expect(formBoxStyle.borderTopWidth).toBe("0px");
        expect(formBoxStyle.backgroundColor).toBe("rgba(0, 0, 0, 0)");
        expect(formBoxStyle.backgroundImage).toBe("none");
        expect(formBoxStyle.boxShadow).toBe("none");
        await expect(page.getByTestId("auth-submit-button")).toBeVisible();

        const hasOverflow = await page.evaluate(
          () => document.documentElement.scrollWidth > window.innerWidth
        );
        expect(
          hasOverflow,
          `Horizontal overflow on ${routePath} at ${vp.name} (${vp.width}x${vp.height})`
        ).toBe(false);
      }
    }
  });
});
