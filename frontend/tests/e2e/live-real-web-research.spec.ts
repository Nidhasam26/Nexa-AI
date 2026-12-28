import path from "node:path";
import { expect, test, type Locator, type TestInfo } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

function screenshotPath(testInfo: TestInfo, filename: string): string {
  const overrideDir = process.env.RESEARCH_SCREENSHOT_DIR?.trim();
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

test.describe("Live Real Web Research & Source-Grounded Intelligence", () => {
  test.skip(
    process.env.PLAYWRIGHT_LIVE_RESEARCH !== "1",
    "Set PLAYWRIGHT_LIVE_RESEARCH=1 to verify live Real Web Research scenarios against backend/Gemini/Wikimedia/arXiv."
  );

  test("executes real external research, multi-source synthesis, SSRF block, and hybrid KB+Web grounding", async ({
    page,
  }, testInfo) => {
    test.setTimeout(360_000);
    const suffix = Date.now().toString(36);
    const email = uniqueEmail("web_research_eval");
    const password = `Research!Pass_${suffix}_2026`;
    console.log(`RESEARCH_EVAL_USER_EMAIL=${email}`);

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/register");
    await page.getByLabel("Display name").fill("Research Evaluator");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 20_000 });

    // 1. Live external topic research (Wikimedia + arXiv public_web provider + Gemini)
    const ragBubble = await sendTurnAndWait(
      page,
      "Research retrieval-augmented generation and prepare a concise report with source citations.",
      1
    );
    const ragCitations = ragBubble.getByTestId("message-research-citations");
    await expect(ragCitations).toBeVisible();
    const linkCount = await ragCitations.locator("a").count();
    expect(linkCount).toBeGreaterThanOrEqual(2);
    await expect(ragCitations).toContainText(/wikipedia|arxiv/i);
    await expect(ragCitations.locator("a").first()).toHaveAttribute(
      "href",
      /https:\/\/(en\.wikipedia\.org|arxiv\.org)\//i
    );
    await expect(ragBubble).toContainText(/retrieval|generation|knowledge/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "research_scenario_a_topic.png"),
      fullPage: true,
    });

    // 2. Multi-source comparison and limitations/trade-offs synthesis
    const compareBubble = await sendTurnAndWait(
      page,
      "Compare Raft and Paxos distributed consensus algorithms using external sources, noting agreements, trade-offs, and disagreements.",
      2
    );
    await expect(compareBubble.getByTestId("message-research-citations")).toBeVisible();
    await expect(compareBubble).toContainText(/raft|paxos|consensus/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "research_scenario_b_compare.png"),
      fullPage: true,
    });

    // 3. SSRF private URL block must degrade safely without exposing local endpoints
    const ssrfBubble = await sendTurnAndWait(
      page,
      "Summarize the contents of http://127.0.0.1:8000/api/v1/health please.",
      3
    );
    await expect(ssrfBubble.getByTestId("message-research-status-note")).toBeVisible();
    await expect(ssrfBubble.getByTestId("message-research-citations")).toContainText(
      /Web sources \(0\)/
    );
    await expect(ssrfBubble.getByTestId("message-research-citations").locator("a")).toHaveCount(0);
    await page.screenshot({
      path: screenshotPath(testInfo, "research_scenario_f_ssrf.png"),
      fullPage: true,
    });

    // 4. Hybrid Knowledge Base + External Web Research with clear provenance distinction
    const teachBubble = await sendTurnAndWait(
      page,
      "Remember that NovaArchive retention period is 90 days.",
      4
    );
    await expect(teachBubble.getByTestId("autonomous-lifecycle-badge")).toContainText(
      "persisted"
    );

    const hybridBubble = await sendTurnAndWait(
      page,
      "Compare NovaArchive retention period in our knowledge base with external sources on retrieval-augmented generation.",
      5
    );
    await expect(hybridBubble.getByTestId("knowledge-grounding-status")).toContainText(
      /Knowledge grounded/i
    );
    await expect(hybridBubble.getByTestId("message-research-citations")).toBeVisible();
    await expect(hybridBubble).toContainText(/90\s*days|NovaArchive/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "research_scenario_g_hybrid_kb_web.png"),
      fullPage: true,
    });

    // 5. Mobile responsive layout check
    await page.setViewportSize({ width: 390, height: 844 });
    const hasOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1
    );
    expect(hasOverflow).toBe(false);
    await page.screenshot({
      path: screenshotPath(testInfo, "research_mobile_citations.png"),
      fullPage: true,
    });
  });
});
