import path from "node:path";
import { expect, test, type Locator, type TestInfo } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

function screenshotPath(testInfo: TestInfo, filename: string): string {
  const overrideDir = process.env.COGNITIVE_SCREENSHOT_DIR?.trim();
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

test.describe("Live Unified Cognitive Intelligence — Scenarios A–G", () => {
  test.skip(
    process.env.PLAYWRIGHT_LIVE_GEMINI !== "1",
    "Set PLAYWRIGHT_LIVE_GEMINI=1 to verify Scenarios A–G on live Gemini/PostgreSQL/Qdrant."
  );

  test("executes Scenarios A–G end-to-end as one unified assistant without fabricating capabilities", async ({
    page,
  }, testInfo) => {
    test.setTimeout(420_000);
    const suffix = Date.now().toString(36);
    const email = uniqueEmail("cognitive_eval");
    const password = `Cognitive!Pass_${suffix}_2026`;
    console.log(`COGNITIVE_EVAL_USER_EMAIL=${email}`);

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/register");
    await page.getByLabel("Display name").fill("Cognitive Evaluator");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 20_000 });

    // Scenario A: Research honest degradation when search provider is unconfigured
    const researchBubble = await sendTurnAndWait(
      page,
      "Research the latest developments in AI and prepare a concise report.",
      1
    );
    await expect(researchBubble).toContainText(
      /unavailable|not enabled|disabled|unconfigured|cannot|live web search/i
    );
    await expect( researchBubble.getByTestId("message-research-status-note") ).toBeVisible();
    await page.screenshot({
      path: screenshotPath(testInfo, "cog_scenario_a_research.png"),
      fullPage: true,
    });

    // Scenario B: Spreadsheet CSV attachment analysis (trends, anomaly, totals)
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "q1-cloud-expenses.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(
        "Month,Spend\nJan,1200\nFeb,1250\nMar,1300\nApr,4900\n",
        "utf-8"
      ),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toBeVisible({
      timeout: 30_000,
    });
    const sheetBubble = await sendTurnAndWait(
      page,
      "Analyze this spreadsheet and identify trends, anomalies, and useful conclusions.",
      2
    );
    await expect(sheetBubble).toContainText(/4,?900|anomaly|outlier|spike|increase/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "cog_scenario_b_spreadsheet.png"),
      fullPage: true,
    });

    // Scenario C: Expense calculation + math tool execution
    const calcBubble = await sendTurnAndWait(
      page,
      "Calculate the monthly expenses and identify where most money is spent: Rent: 1800, Food: 650, Travel: 420, Utilities: 280.",
      3
    );
    await expect(calcBubble).toContainText(/3,?150/);
    await expect(calcBubble).toContainText(/rent/i);
    await calcBubble.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      calcBubble.getByTestId("knowledge-grounding-panel")
    ).toContainText(/Calculation.*succeeded/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "cog_scenario_c_math.png"),
      fullPage: true,
    });

    // Scenario D: Python bug review + code.analyze_snippet tool execution
    const codeBubble = await sendTurnAndWait(
      page,
      "Review this Python code, identify bugs, and suggest corrections.\n```python\ndef append_item(x, items=[]):\n    if x == None:\n        return items\n    try:\n        items.append(x)\n    except:\n        pass\n    return items\n```",
      4
    );
    await codeBubble.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      codeBubble.getByTestId("knowledge-grounding-panel")
    ).toContainText(/Analyzed Code Snippet.*succeeded/i);
    await expect(codeBubble).toContainText(/mutable|default|is None|bare except/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "cog_scenario_d_code.png"),
      fullPage: true,
    });

    // Scenario E: Document comparison across two uploaded markdown documents
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "vendor-policy-v1.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(
        "# Vendor Policy v1\nRemote Access Window: 8 hours\nApproval Tier: Manager\n",
        "utf-8"
      ),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      /vendor[- ]policy[- ]v1/i,
      { timeout: 30_000 }
    );
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "vendor-policy-v2.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(
        "# Vendor Policy v2\nRemote Access Window: 4 hours\nApproval Tier: Security Lead\n",
        "utf-8"
      ),
    });
    await expect(page.getByTestId("composer-attachment-chip").last()).toContainText(
      /vendor[- ]policy[- ]v2/i,
      { timeout: 30_000 }
    );
    const compareBubble = await sendTurnAndWait(
      page,
      "Compare these two documents and explain their important differences.",
      5
    );
    await expect(compareBubble).toContainText(/8\s*hours|4\s*hours|Manager|Security Lead/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "cog_scenario_e_compare.png"),
      fullPage: true,
    });

    // Scenario F + Scenario G: Knowledge acquisition + Planning with project context
    const teachProjectBubble = await sendTurnAndWait(
      page,
      "Remember that Project Phoenix owner is Priya Nair and its launch deadline is 2026-12-15.",
      6
    );
    await expect(teachProjectBubble.getByTestId("autonomous-lifecycle-badge")).toContainText(
      "persisted"
    );

    const studyPlanBubble = await sendTurnAndWait(
      page,
      "Create a study plan using these deadlines and requirements: Distributed Systems exam on 2026-11-18 with 2 mock papers.",
      7
    );
    await expect(studyPlanBubble).toContainText(/2026-11-18|Distributed Systems|mock/i);

    const projectPlanBubble = await sendTurnAndWait(
      page,
      "Use the information you already know about my project to help me plan its next milestone.",
      8
    );
    await expect(projectPlanBubble).toContainText(/Phoenix|Priya Nair|2026-12-15/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "cog_scenario_g_planning.png"),
      fullPage: true,
    });
  });
});
