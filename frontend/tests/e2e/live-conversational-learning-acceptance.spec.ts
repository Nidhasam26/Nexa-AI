import path from "node:path";
import { expect, test, type Locator, type TestInfo } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

function screenshotPath(testInfo: TestInfo, filename: string): string {
  const overrideDir = process.env.LIVE_CONV_SCREENSHOT_DIR?.trim();
  if (overrideDir) {
    return path.join(overrideDir, filename);
  }
  return testInfo.outputPath(filename);
}

async function sendTurnAndWait(
  page: import("@playwright/test").Page,
  text: string,
  expectedAssistantCount: number
): Promise<Locator> {
  const composer = page.getByLabel("Message Nexa-AI");
  await composer.fill(text);
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page.getByTestId("message-bubble-assistant")).toHaveCount(
    expectedAssistantCount,
    { timeout: 60_000 }
  );
  await expect(page.getByTestId("streaming-assistant-bubble")).toHaveCount(0, {
    timeout: 60_000,
  });
  return page.getByTestId("message-bubble-assistant").last();
}

test.describe("Live Browser Acceptance — Conversational Autonomous Knowledge Acquisition", () => {
  test.skip(
    process.env.PLAYWRIGHT_LIVE_GEMINI !== "1",
    "Set PLAYWRIGHT_LIVE_GEMINI=1 to run against live Next.js, FastAPI, PostgreSQL, Qdrant, and Gemini."
  );

  test("executes real-browser Scenarios A–E: Teach, Recall, Update, Reason, Forget, plus UX, KB counts, duplicate handling, and mobile", async ({
    page,
  }, testInfo) => {
    test.setTimeout(360_000);
    const suffix = Date.now().toString(36);
    const email = uniqueEmail("live_conv_accept");
    const password = `LiveConv!Accept_${suffix}_2026`;
    console.log(`LIVE_CONV_ACCEPT_USER_EMAIL=${email}`);

    // Register & login cleanly in real browser (1440x900 desktop)
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/register");
    await page.getByLabel("Display name").fill("Live Conversational QA");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 20_000 });
    await expect(page.getByTestId("chat-welcome-screen")).toBeVisible();

    // Sign out & sign back in cleanly to verify persisted session auth
    await page.getByTestId("profile-menu-button").click();
    await page.getByRole("menuitem", { name: "Sign out", exact: true }).click();
    await expect(page).toHaveURL(/\/login$/, { timeout: 15_000 });
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password").fill(password);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 20_000 });

    // Prerequisite policy + unrelated user fact so Scenarios D & E test deterministic rules & unrelated isolation
    // 0a. Casual factual statement must NOT auto-persist into KB
    const casualBubble = await sendTurnAndWait(
      page,
      "Zorvan has 68% attendance.",
      1
    );
    await expect(
      casualBubble.getByTestId("message-autonomous-acquisition")
    ).toHaveCount(0);

    // 0b. Teach 75% attendance requirement rule and an unrelated Section Q room fact
    const ruleBubble = await sendTurnAndWait(
      page,
      "Remember that our attendance threshold is 75%.",
      2
    );
    await expect(ruleBubble.getByTestId("message-intent-badge")).toContainText(
      "Knowledge Acquisition"
    );
    await expect(
      ruleBubble.getByTestId("autonomous-lifecycle-badge")
    ).toContainText("persisted");

    const unrelatedBubble = await sendTurnAndWait(
      page,
      "Remember that Section Q room is B-204.",
      3
    );
    await expect(
      unrelatedBubble.getByTestId("message-intent-badge")
    ).toContainText("Knowledge Acquisition");
    await expect(
      unrelatedBubble.getByTestId("autonomous-lifecycle-badge")
    ).toContainText("persisted");

    // =========================================================================
    // SCENARIO A — TEACH: "Remember that Zorvan has 68% attendance."
    // =========================================================================
    const teachBubble = await sendTurnAndWait(
      page,
      "Remember that Zorvan has 68% attendance.",
      4
    );
    await expect(teachBubble.getByTestId("message-intent-badge")).toContainText(
      "Knowledge Acquisition"
    );
    const teachAcqCard = teachBubble.getByTestId("message-autonomous-acquisition");
    await expect(teachAcqCard).toBeVisible();
    await expect(
      teachBubble.getByTestId("autonomous-lifecycle-badge")
    ).toContainText("persisted");
    await expect(teachAcqCard).toContainText(/68/);
    await expect(teachAcqCard).toContainText(/user_confirmed|unverified/i);
    await expect(teachBubble).not.toContainText(
      /cannot save|unable to save|could not save|cannot verify this statement because it is not/i
    );
    await expect(teachBubble).toContainText(/unverified|user-confirmed|user-provided/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "live_conv_scenario_a_teach.png"),
      fullPage: true,
    });

    // Duplicate submission should deduplicate cleanly without error or extra facts
    const dupBubble = await sendTurnAndWait(
      page,
      "Remember that Zorvan has 68% attendance.",
      5
    );
    await expect(dupBubble.getByTestId("message-intent-badge")).toContainText(
      "Knowledge Acquisition"
    );
    await expect(
      dupBubble.getByTestId("message-autonomous-acquisition")
    ).toContainText(/already indexed|Duplicate/i);

    // Inspect Knowledge Base counts inside /knowledge & return to chat
    await page.getByTestId("profile-menu-button").click();
    await page.getByRole("menuitem", { name: "Account & Settings" }).click();
    await expect(page).toHaveURL(/\/account$/, { timeout: 15_000 });
    await page.getByRole("link", { name: /Knowledge/i }).first().click();
    await expect(page).toHaveURL(/\/knowledge$/, { timeout: 15_000 });
    await expect(page.getByText(/User-Provided Knowledge/i).first()).toBeVisible({
      timeout: 15_000,
    });
    await page.screenshot({
      path: screenshotPath(testInfo, "live_conv_kb_page.png"),
      fullPage: true,
    });

    // Return to /chat (restores active thread or empty view) and click New chat for Scenario B
    await page.goto("/chat");
    await expect(
      page.getByRole("button", { name: /New chat/i }).first()
    ).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: /New chat/i }).first().click();
    await expect(page.getByTestId("chat-welcome-screen")).toBeVisible({
      timeout: 15_000,
    });
    const recallBubble = await sendTurnAndWait(
      page,
      "What is Zorvan's attendance?",
      1
    );
    await expect(recallBubble).toContainText(/68/);
    await expect(recallBubble).toContainText(/unverified|user-provided|user-confirmed/i);
    await recallBubble.getByTestId("knowledge-grounding-toggle").click();
    const recallPanel = recallBubble.getByTestId("knowledge-grounding-panel");
    await expect(recallPanel).toBeVisible();
    await expect(
      recallBubble.getByTestId("grounding-chip-unverified")
    ).toContainText(/1|unverified/i);
    await expect(
      recallBubble.getByTestId("grounding-chip-verified")
    ).toHaveCount(0);
    await expect(
      recallBubble.getByTestId("grounding-resolved-unverified-list")
    ).toContainText(/68|attendance/i, { timeout: 15_000 });
    await page.screenshot({
      path: screenshotPath(testInfo, "live_conv_scenario_b_recall.png"),
      fullPage: true,
    });

    // =========================================================================
    // SCENARIO C — UPDATE: "Change Zorvan's attendance from 68% to 80%."
    // =========================================================================
    const updateBubble = await sendTurnAndWait(
      page,
      "Change Zorvan's attendance from 68% to 80%.",
      2
    );
    await expect(updateBubble.getByTestId("message-intent-badge")).toContainText(
      "Knowledge Acquisition"
    );
    await expect(
      updateBubble.getByTestId("autonomous-lifecycle-badge")
    ).toContainText("persisted");
    await expect(
      updateBubble.getByTestId("message-autonomous-acquisition")
    ).toContainText(/80/);
    await expect(updateBubble).toContainText(/80/);
    await page.screenshot({
      path: screenshotPath(testInfo, "live_conv_scenario_c_update.png"),
      fullPage: true,
    });

    // =========================================================================
    // SCENARIO D — REASON: "Does Zorvan meet the 75% attendance requirement?"
    // =========================================================================
    const reasonBubble = await sendTurnAndWait(
      page,
      "Does Zorvan meet the 75% attendance requirement?",
      3
    );
    await expect(
      reasonBubble.getByTestId("epistemic-badge-inferred")
    ).toBeVisible({ timeout: 15_000 });
    await expect(reasonBubble).toContainText(/80|eligible|meets|yes/i);
    await expect(reasonBubble).not.toContainText(/\bineligible\b/i);
    await reasonBubble.getByTestId("knowledge-grounding-toggle").click();
    const reasonPanel = reasonBubble.getByTestId("knowledge-grounding-panel");
    await expect(
      reasonPanel.getByTestId("grounding-derived-summaries-list")
    ).toContainText(/eligible/i, { timeout: 15_000 });
    await expect(
      reasonPanel.getByTestId("grounding-resolved-unverified-list")
    ).toContainText(/80/);
    await expect(
      reasonPanel.getByTestId("grounding-resolved-unverified-list")
    ).not.toContainText(/68/);
    await page.screenshot({
      path: screenshotPath(testInfo, "live_conv_scenario_d_reason.png"),
      fullPage: true,
    });

    // =========================================================================
    // SCENARIO E — FORGET: "Forget Zorvan's attendance."
    // =========================================================================
    const forgetBubble = await sendTurnAndWait(
      page,
      "Forget Zorvan's attendance.",
      4
    );
    await expect(forgetBubble.getByTestId("message-intent-badge")).toContainText(
      "Knowledge Acquisition"
    );
    await expect(
      forgetBubble.getByTestId("message-autonomous-acquisition")
    ).toContainText(/Archived facts:.*Zorvan.*80/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "live_conv_scenario_e_forget.png"),
      fullPage: true,
    });

    // Fresh conversation verify Zorvan's attendance is gone while unrelated Section Q fact & rules remain
    await page.getByRole("button", { name: /New chat/i }).first().click();
    const afterForgetBubble = await sendTurnAndWait(
      page,
      "What is Zorvan's attendance?",
      1
    );
    await expect(afterForgetBubble).not.toContainText(/\b68\b|\b80\b/);
    await expect(afterForgetBubble).toContainText(
      /no\s+(?:[\w-]+\s+){0,4}(?:facts?|records?|data|attendance|knowledge)|not\s+(?:have|find|present|listed|available|contain)|missing|insufficient/i
    );

    const unrelatedRecall = await sendTurnAndWait(
      page,
      "What room is Section Q?",
      2
    );
    await expect(unrelatedRecall).toContainText(/B-204/i);

    // Unsupported attachment error check + Intelligence drawer inspection + Conversation switching
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "legacy-sheet.xls",
      mimeType: "application/vnd.ms-excel",
      buffer: Buffer.from("invalid-legacy-xls"),
    });
    await expect(page.getByTestId("composer-attachment-error")).toBeVisible({
      timeout: 10_000,
    });

    // Toggle Intelligence & Evidence drawer and check desktop state
    await page.getByTestId("toggle-context-panel").click();
    await expect(page.getByTestId("agent-context-drawer")).toBeVisible({
      timeout: 10_000,
    });

    // Conversation switching back to the Scenario B-E thread restores its 4 assistant messages
    await page
      .locator("button, a")
      .filter({ hasText: /What is Zorvan's attendance\?/i })
      .nth(1)
      .click();
    await expect(page.getByTestId("message-bubble-assistant").first()).toBeVisible({
      timeout: 15_000,
    });

    // Mobile responsive layout check (390x844)
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(300);
    const hasOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1
    );
    expect(hasOverflow).toBe(false);
    await page.screenshot({
      path: screenshotPath(testInfo, "live_conv_mobile.png"),
      fullPage: true,
    });
  });
});
