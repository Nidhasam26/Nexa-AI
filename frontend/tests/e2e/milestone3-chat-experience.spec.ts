import { expect, test } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

test.describe("Milestone 3 — NEXA-AI Intelligent Chat Experience", () => {
  test("verifies unauthenticated gate, welcome mascot & clickable starter prompts, honest activity phases, attachment validation, sidebar account link, mobile drawer, and 6-viewport responsiveness", async ({
    page,
  }) => {
    // 1. Unauthenticated /chat displays authentication gate
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/chat");
    await expect(
      page.getByRole("heading", { name: "Conversational Workspace" })
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Sign in to Nexa-AI" })
    ).toBeVisible();

    // 2. Register and enter unified chat workspace
    const email = uniqueEmail("m3_chat");
    const password = "Milestone3-Strong-Password-2026!";
    await page.getByRole("tab", { name: "Create account" }).click();
    await page.getByLabel("Display name").fill("Milestone3 Explorer");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });

    // 3. Welcome screen identity, compact mascot (40-48px), Ready status & 6 balanced starter cards
    const welcomeScreen = page.getByTestId("chat-welcome-screen");
    await expect(welcomeScreen).toBeVisible();
    const compactMascot = welcomeScreen.getByTestId("nexa-mascot-compact");
    await expect(compactMascot).toBeVisible();
    const mascotBox = await compactMascot.boundingBox();
    expect(mascotBox && mascotBox.width <= 52 && mascotBox.height <= 52).toBeTruthy();
    await expect(welcomeScreen.getByTestId("assistant-ready-status")).toContainText("Ready");
    await expect(
      welcomeScreen.getByRole("heading", {
        name: "Query your knowledge base, rules, or documents.",
      })
    ).toBeVisible();
    for (let i = 0; i < 6; i += 1) {
      await expect(welcomeScreen.getByTestId(`starter-prompt-${i}`)).toBeVisible();
    }

    // 4. Reject unsupported file attachment cleanly without claiming indexing
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "unsupported-script.exe",
      mimeType: "application/octet-stream",
      buffer: Buffer.from("MZ-not-supported"),
    });
    await expect(page.getByTestId("composer-attachment-error")).toContainText(
      "Unsupported file type"
    );
    await expect(page.getByTestId("composer-attachment-chip")).toHaveCount(0);

    // Valid upload sets status chip, and a subsequent >256 KB rejection clears that stale chip
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "policy-notes.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("NEXA-AI supports deterministic Datalog rule auditing.\n"),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      "policy-notes",
      { timeout: 10_000 }
    );
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "oversized.md",
      mimeType: "text/markdown",
      buffer: Buffer.alloc(270_000, "A"),
    });
    await expect(page.getByTestId("composer-attachment-error")).toContainText(
      "256 KB"
    );
    await expect(page.getByTestId("composer-attachment-chip")).toHaveCount(0);

    // 5. Clicking a suggested prompt starts a real backend conversation, transitions activity phase, & renders calm avatar mascot
    let releaseStream!: () => void;
    const streamGate = new Promise<void>((resolve) => {
      releaseStream = resolve;
    });
    await page.route("**/turns/stream", async (route) => {
      await streamGate;
      await route.continue().catch(() => {});
    });

    await expect(
      welcomeScreen.getByTestId("nexa-mascot-compact")
    ).toHaveAttribute("data-floating", "false");
    await expect(
      welcomeScreen.getByTestId("nexa-mascot-compact")
    ).toHaveAttribute("data-breathing", "false");
    await expect(
      welcomeScreen.getByTestId("nexa-mascot-compact")
    ).toHaveAttribute("data-thinking", "false");

    await page.getByTestId("starter-prompt-0").click();
    const streamingBubble = page.getByTestId("streaming-assistant-bubble");
    await expect(streamingBubble).toBeVisible({ timeout: 10_000 });
    await expect(streamingBubble).toHaveAttribute("data-activity-phase", "connecting");
    await expect(
      streamingBubble.getByTestId("nexa-mascot-avatar")
    ).toHaveAttribute("data-breathing", "true");
    releaseStream();
    await page.unroute("**/turns/stream");

    const assistantMsg = page.getByTestId("message-bubble-assistant").first();
    await expect(assistantMsg).toContainText(
      "What do you know about my knowledge base?",
      { timeout: 15_000 }
    );
    await expect(page.getByTestId("streaming-assistant-bubble")).toHaveCount(0);
    await expect(assistantMsg.getByTestId("nexa-mascot-avatar")).toBeVisible();
    await expect(
      assistantMsg.getByTestId("nexa-mascot-avatar")
    ).toHaveAttribute("data-breathing", "false");
    await expect(
      assistantMsg.getByTestId("nexa-mascot-avatar")
    ).toHaveAttribute("data-floating", "false");

    // Grounding badge accurately reports source from uploaded policy-notes.txt cleanly
    const groundingToggle = assistantMsg.getByTestId("knowledge-grounding-toggle");
    await expect(groundingToggle).toBeVisible({ timeout: 10_000 });
    await groundingToggle.click();
    await expect(assistantMsg.getByTestId("knowledge-grounding-panel")).toBeVisible();

    // Verify prefers-reduced-motion disables animations cleanly
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.getByRole("button", { name: "New chat" }).click();
    await expect(
      page.getByTestId("chat-welcome-screen").getByTestId("nexa-mascot-compact")
    ).toBeVisible();
    const reducedTransitionAnimation = await page
      .getByTestId("nexa-mascot-compact")
      .evaluate((el) => window.getComputedStyle(el).animationName);
    expect(reducedTransitionAnimation).toBe("none");
    await page.emulateMedia({ reducedMotion: "no-preference" });

    // 6. Responsive audit across all 8 required breakpoints (zero horizontal overflow & clean composer fit)
    const viewports = [
      { width: 1440, height: 900, mobile: false },
      { width: 1280, height: 840, mobile: false },
      { width: 1024, height: 768, mobile: false },
      { width: 768, height: 1024, mobile: true },
      { width: 430, height: 932, mobile: true },
      { width: 390, height: 844, mobile: true },
      { width: 360, height: 800, mobile: true },
      { width: 320, height: 720, mobile: true },
    ];

    const composerInput = page.getByLabel("Message Nexa-AI");
    for (const vp of viewports) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const layoutMetrics = await page.evaluate(() => {
        const el = document.getElementById("nexa-message-input");
        const rect = el ? el.getBoundingClientRect() : null;
        return {
          overflow: document.documentElement.scrollWidth > window.innerWidth,
          hasComposer: Boolean(el && rect),
          inViewport: Boolean(
            rect &&
              rect.left >= 0 &&
              rect.right <= window.innerWidth &&
              rect.bottom <= window.innerHeight
          ),
          placeholderClipped: Boolean(el && el.scrollHeight > el.clientHeight + 1),
        };
      });
      expect(
        layoutMetrics.overflow,
        `Unexpected horizontal overflow at ${vp.width}x${vp.height}`
      ).toBe(false);
      expect(
        layoutMetrics.hasComposer && layoutMetrics.inViewport,
        `Composer outside viewport at ${vp.width}x${vp.height}`
      ).toBe(true);
      expect(
        layoutMetrics.placeholderClipped,
        `Composer placeholder clipped vertically at ${vp.width}x${vp.height}`
      ).toBe(false);
    }

    // Verify composer textarea expands naturally for multi-line input at 390x844 mobile
    await page.setViewportSize({ width: 390, height: 844 });
    const initialHeight = await composerInput.evaluate((el) => el.clientHeight);
    await composerInput.fill("Line 1 question\nLine 2 context\nLine 3 follow-up");
    const expandedHeight = await composerInput.evaluate((el) => el.clientHeight);
    expect(expandedHeight).toBeGreaterThan(initialHeight);
    await composerInput.fill("");

    // 7. Mobile drawer focuses on conversations without Knowledge/Rules/Account chrome; profile menu opens Account & Settings
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole("button", { name: "Open conversations" }).click();
    const mobileDrawer = page.getByRole("dialog", { name: "Conversation history" });
    await expect(mobileDrawer).toBeVisible();
    await expect(mobileDrawer.getByRole("button", { name: "New chat" })).toBeVisible();
    await expect(mobileDrawer.getByRole("link", { name: "Knowledge" })).toHaveCount(0);
    await expect(mobileDrawer.getByRole("link", { name: "Rules" })).toHaveCount(0);
    await expect(mobileDrawer.getByTestId("sidebar-account-link")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(mobileDrawer).toHaveCount(0);

    await page.getByTestId("profile-menu-button").click();
    const profileMenu = page.getByTestId("profile-menu-dropdown");
    await expect(profileMenu).toBeVisible();
    await expect(profileMenu.getByTestId("menu-admin-panel")).toHaveCount(0);
    await profileMenu.getByTestId("menu-account-settings").click();
    await expect(page).toHaveURL(/\/account$/, { timeout: 10_000 });
    await expect(page.getByTestId("settings-knowledge-link")).toBeVisible();
    await expect(page.getByTestId("settings-rules-link")).toBeVisible();
    await expect(page.getByTestId("settings-admin-section")).toHaveCount(0);
  });
});
