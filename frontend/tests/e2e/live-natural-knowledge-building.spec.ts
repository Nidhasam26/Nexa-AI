import path from "node:path";
import { expect, test, type Locator, type TestInfo } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

function screenshotPath(testInfo: TestInfo, filename: string): string {
  const overrideDir = process.env.NATURAL_KB_SCREENSHOT_DIR?.trim();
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

test.describe("Natural Knowledge Building Across Multiple Domains & Document Structures", () => {
  test.skip(
    process.env.PLAYWRIGHT_LIVE_GEMINI !== "1",
    "Set PLAYWRIGHT_LIVE_GEMINI=1 to verify multi-domain natural knowledge building on live Gemini/PG/Qdrant."
  );

  test("builds structured facts, relationships, dates, tables, rules, updates & contradictions across real conversations and documents", async ({
    page,
  }, testInfo) => {
    test.setTimeout(420_000);
    const suffix = Date.now().toString(36);
    const email = uniqueEmail("natural_kb");
    const password = `NaturalKB!Pass_${suffix}_2026`;
    console.log(`NATURAL_KB_USER_EMAIL=${email}`);

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/register");
    await page.getByLabel("Display name").fill("Natural KB Evaluator");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 20_000 });

    // 1. Casual statement must NOT auto-persist
    const casualBubble = await sendTurnAndWait(
      page,
      "Robotics Lab has capacity 30.",
      1
    );
    await expect(
      casualBubble.getByTestId("message-autonomous-acquisition")
    ).toHaveCount(0);

    // 2. People & role relationship with abbreviated title ("Dr.")
    const roleBubble = await sendTurnAndWait(
      page,
      "Remember that Dr. Elena Vance is the Dean of Engineering.",
      2
    );
    await expect(roleBubble.getByTestId("message-intent-badge")).toContainText(
      "Knowledge Acquisition"
    );
    await expect(
      roleBubble.getByTestId("autonomous-lifecycle-badge")
    ).toContainText("persisted");

    // 3. Compound multi-fact instruction (location + capacity)
    const multiBubble = await sendTurnAndWait(
      page,
      "Save that AI Research Lab is in Room 402 and its capacity is 48.",
      3
    );
    await expect(multiBubble.getByTestId("message-intent-badge")).toContainText(
      "Knowledge Acquisition"
    );
    const multiCard = multiBubble.getByTestId("message-autonomous-acquisition");
    await expect(multiCard).toContainText(/2 fact/i);
    await expect(multiCard).toContainText(/room-402/i);
    await expect(multiCard).toContainText(/48/);

    // 4. Explicit deadline date fact + contextual follow-up + non-possessive update
    const dateBubble = await sendTurnAndWait(
      page,
      "Remember that the project submission deadline is 2026-11-20.",
      4
    );
    await expect(
      dateBubble.getByTestId("autonomous-lifecycle-badge")
    ).toContainText("persisted");

    const updateCapBubble = await sendTurnAndWait(
      page,
      "Update AI Research Lab capacity to 55.",
      5
    );
    await expect(
      updateCapBubble.getByTestId("autonomous-lifecycle-badge")
    ).toContainText("persisted");
    await expect(
      updateCapBubble.getByTestId("message-autonomous-acquisition")
    ).toContainText(/55/);
    await page.screenshot({
      path: screenshotPath(testInfo, "natural_kb_conversational.png"),
      fullPage: true,
    });

    // 5. Completely new conversation cross-domain recall & unverified provenance
    await page.getByRole("button", { name: /New chat/i }).first().click();
    const recallBubble = await sendTurnAndWait(
      page,
      "Who is the Dean of Engineering and what is AI Research Lab capacity?",
      1
    );
    await expect(recallBubble).toContainText(/Elena Vance/i);
    await expect(recallBubble).toContainText(/55/);
    await expect(
      recallBubble.getByTestId("epistemic-badge-conflict")
    ).toHaveCount(0);
    await expect(recallBubble).not.toContainText(
      /Conflict Disclosure|direct conflict/i
    );
    await expect(recallBubble).toContainText(/unverified|user-provided|user-confirmed/i);
    await recallBubble.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      recallBubble.getByTestId("grounding-chip-verified")
    ).toHaveCount(0);
    await expect(
      recallBubble.getByTestId("grounding-resolved-unverified-list")
    ).toContainText(/55/);
    await expect(
      recallBubble.getByTestId("grounding-resolved-unverified-list")
    ).not.toContainText(/\b48\b/);
    await page.screenshot({
      path: screenshotPath(testInfo, "natural_kb_cross_recall.png"),
      fullPage: true,
    });

    // 6. Document upload with Markdown table + numeric classification rule
    const dirMarkdown =
      "# Enterprise Org Directory\n\n" +
      "| Department | Employee Count | Location |\n" +
      "|---|---|---|\n" +
      "| Platform Engineering | 42 | Building North |\n" +
      "| Research Ethics | 12 | Room 210 |\n\n" +
      "Minimum Lab Safety Score: 85\n" +
      "Departments with more than 30 employees are classified as Enterprise.\n";

    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "enterprise-org-directory.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(dirMarkdown),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      "enterprise-org-directory",
      { timeout: 15_000 }
    );

    const docBubble = await sendTurnAndWait(
      page,
      "Understand this organization directory and classification policy.",
      2
    );
    await expect(
      docBubble.getByTestId("message-autonomous-acquisition")
    ).toContainText("persisted");

    const reasonBubble = await sendTurnAndWait(
      page,
      "How is Platform Engineering classified under policy rules?",
      3
    );
    await expect(
      reasonBubble.getByTestId("epistemic-badge-inferred")
    ).toBeVisible({ timeout: 15_000 });
    await expect(reasonBubble).toContainText(/Enterprise/i);
    await reasonBubble.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      reasonBubble.getByTestId("grounding-derived-summaries-list")
    ).toContainText(/enterprise/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "natural_kb_table_doc.png"),
      fullPage: true,
    });

    // 7. Contradictory threshold update surfaces conflict cleanly without overwriting 85
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "safety-score-revision.md",
      mimeType: "text/markdown",
      buffer: Buffer.from("Minimum Lab Safety Score: 95\n"),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      /conflict/i,
      { timeout: 15_000 }
    );
    const conflictBubble = await sendTurnAndWait(
      page,
      "Understand this revised safety policy.",
      4
    );
    await expect(
      conflictBubble.getByTestId("autonomous-conflict-list")
    ).toBeVisible({ timeout: 15_000 });
    await page.screenshot({
      path: screenshotPath(testInfo, "natural_kb_conflict.png"),
      fullPage: true,
    });
    await conflictBubble.getByTestId("autonomous-keep-existing-btn").click();
    await expect(
      conflictBubble.getByTestId("autonomous-resolution-note")
    ).toContainText(/Kept existing/i, { timeout: 10_000 });

    // 8. Mobile check (390x844) cleanly without horizontal overflow
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(300);
    const hasOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1
    );
    expect(hasOverflow).toBe(false);
    await page.screenshot({
      path: screenshotPath(testInfo, "natural_kb_mobile.png"),
      fullPage: true,
    });
  });
});
