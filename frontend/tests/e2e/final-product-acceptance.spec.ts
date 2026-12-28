import path from "path";
import { expect, test, type TestInfo } from "@playwright/test";

function screenshotPath(testInfo: TestInfo, filename: string): string {
  const customDir = process.env.FINAL_ACCEPTANCE_SCREENSHOT_DIR?.trim();
  return customDir ? path.join(customDir, filename) : testInfo.outputPath(filename);
}

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

test.describe("Final Milestone — Unified Intelligent Assistant Product Acceptance (Scenarios A–E)", () => {
  test("verifies coherent user experience across Learning, Reasoning, Updating, Memory, General Assistant, Tools, Robot, Settings, and Mobile", async ({
    page,
  }, testInfo) => {
    test.setTimeout(120_000);
    const email = uniqueEmail("final_accept");
    const password = "FinalProductAccept!2026";

    // 1. Visual check: Login screen (preserve identity & calm layout)
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/login");
    await expect(
      page.getByRole("heading", { name: /Sign in to Nexa-AI/i })
    ).toBeVisible({ timeout: 15_000 });
    await page.waitForTimeout(250);
    await page.screenshot({
      path: screenshotPath(testInfo, "final_login.png"),
      fullPage: true,
    });

    // Register fresh isolated user
    await page.goto("/register");
    await page.getByLabel("Display name").fill("Product Evaluator");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });
    await expect(page.getByTestId("chat-welcome-screen")).toBeVisible();

    // Verify clean chat sidebar without technical DB/graph/rule clutter
    const sidebar = page.getByRole("complementary", {
      name: "Conversation history",
    });
    await expect(sidebar).toBeVisible();
    await expect(sidebar).not.toContainText("Vector database");
    await expect(sidebar).not.toContainText("Inference engine");
    await page.screenshot({
      path: screenshotPath(testInfo, "final_chat_welcome.png"),
      fullPage: true,
    });

    const composer = page.getByLabel("Message Nexa-AI");
    const sendPrompt = async (prompt: string) => {
      const idx = await page.getByTestId("message-bubble-assistant").count();
      await composer.fill(prompt);
      await page.getByRole("button", { name: "Send message" }).click();
      const bubble = page.getByTestId("message-bubble-assistant").nth(idx);
      await expect(bubble).toBeVisible({ timeout: 20_000 });
      return bubble;
    };

    // =========================================================================
    // SCENARIO A — LEARNING (Natural Document Upload + Extraction + Q&A + Evidence)
    // =========================================================================
    const handbookMd =
      "# University Academic Handbook\n\n" +
      "Students must maintain at least 75% attendance to qualify for examinations.\n" +
      "Central Library Weekday Hours: 22:00 closing time.\n";

    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "academic-handbook.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(handbookMd),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      "academic-handbook",
      { timeout: 12_000 }
    );

    const aLearn = await sendPrompt("Understand this handbook.");
    await expect(
      aLearn.getByTestId("message-autonomous-acquisition")
    ).toBeVisible({ timeout: 15_000 });
    await expect(
      aLearn.getByTestId("autonomous-lifecycle-badge")
    ).toContainText("persisted");

    const aQuestion = await sendPrompt(
      "What is the Central Library Weekday Hours closing time?"
    );
    await aQuestion.getByTestId("knowledge-grounding-toggle").click();
    const aPanel = aQuestion.getByTestId("knowledge-grounding-panel");
    await expect(aPanel).toContainText("academic-handbook", { timeout: 15_000 });
    await expect(aPanel).toContainText("22:00", { timeout: 10_000 });
    await page.screenshot({
      path: screenshotPath(testInfo, "final_scenario_a_learning.png"),
      fullPage: true,
    });

    // =========================================================================
    // SCENARIO B — DETERMINISTIC REASONING (68% -> ineligible, 80% -> eligible)
    // =========================================================================
    const bLearn = await sendPrompt("Remember that Zorvan's attendance is 68%.");
    await expect(
      bLearn.getByTestId("message-autonomous-acquisition")
    ).toContainText("68", { timeout: 15_000 });

    const b68 = await sendPrompt("What is Zorvan's examination eligibility?");
    await expect(b68.getByTestId("epistemic-badge-inferred")).toBeVisible({
      timeout: 15_000,
    });
    await b68.getByTestId("knowledge-grounding-toggle").click();
    await expect(b68.getByTestId("knowledge-grounding-panel")).toContainText(
      /ineligible/i
    );

    const bUpdate = await sendPrompt(
      "Change Zorvan's attendance from 68% to 80%."
    );
    await expect(
      bUpdate.getByTestId("message-autonomous-acquisition")
    ).toContainText("80", { timeout: 15_000 });

    const b80 = await sendPrompt("What is Zorvan's examination eligibility now?");
    await expect(b80.getByTestId("epistemic-badge-inferred")).toBeVisible({
      timeout: 15_000,
    });
    await b80.getByTestId("knowledge-grounding-toggle").click();
    const b80Panel = b80.getByTestId("knowledge-grounding-panel");
    await expect(b80Panel).toContainText(/eligible/i);
    await expect(b80Panel).not.toContainText(/ineligible/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "final_scenario_b_reasoning.png"),
      fullPage: true,
    });

    // =========================================================================
    // SCENARIO C — UPDATING KNOWLEDGE & CONTRADICTION SURFACING + ARCHIVAL CHECK
    // =========================================================================
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "revised-academic-policy.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(
        "# Revised Policy\n\nStudents must maintain at least 85% attendance to qualify for examinations.\n"
      ),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      "conflict",
      { timeout: 12_000 }
    );

    const cCompare = await sendPrompt(
      "Compare this revised policy with existing knowledge."
    );
    await expect(cCompare.getByTestId("autonomous-conflict-list")).toBeVisible({
      timeout: 15_000,
    });
    await page.screenshot({
      path: screenshotPath(testInfo, "final_scenario_c_conflict.png"),
      fullPage: true,
    });
    await cCompare.getByTestId("autonomous-keep-existing-btn").click();
    await expect(
      cCompare.getByTestId("autonomous-resolution-note")
    ).toContainText("Kept existing", { timeout: 10_000 });

    // Confirm outdated 68% fact is archived & excluded while 80% remains eligible under 75% rule
    const cVerifyAfterKeep = await sendPrompt(
      "Re-check Zorvan's examination eligibility after keeping existing policy."
    );
    await expect(
      cVerifyAfterKeep.getByTestId("epistemic-badge-inferred")
    ).toBeVisible({ timeout: 15_000 });
    await cVerifyAfterKeep.getByTestId("knowledge-grounding-toggle").click();
    const cPanelAfterKeep = cVerifyAfterKeep.getByTestId("knowledge-grounding-panel");
    await expect(cPanelAfterKeep).toContainText(/eligible/i);
    await expect(cPanelAfterKeep).not.toContainText(/ineligible/i);
    await expect(
      cPanelAfterKeep.getByTestId("grounding-resolved-unverified-list")
    ).not.toContainText("68");

    // =========================================================================
    // SCENARIO D — CONVERSATION INTELLIGENCE & SEPARATE PERSISTENT MEMORY
    // =========================================================================
    // Contextual follow-up within the same conversation referencing prior entity/topic without repeating "Zorvan"
    const followUp = await sendPrompt("Does that meet the attendance threshold?");
    await followUp.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      followUp.getByTestId("knowledge-grounding-panel")
    ).toContainText(/75|attendance|academic-handbook/i, { timeout: 10_000 });

    // Separate persistent memory proposal
    const memPrompt = await sendPrompt(
      "Remember that I prefer concise bulleted executive summaries."
    );
    await expect(
      memPrompt.getByTestId("message-memory-proposal")
    ).toBeVisible({ timeout: 15_000 });
    await memPrompt
      .getByTestId("message-memory-proposal")
      .getByRole("button", { name: "Approve" })
      .click();
    await expect(
      memPrompt.getByTestId("message-memory-proposal")
    ).toContainText("Saved");

    // Start brand new conversation -> temporary chat context resets, persistent memory recalls
    await page.getByRole("button", { name: "New chat" }).click();
    await expect(page.getByTestId("chat-welcome-screen")).toBeVisible();

    const recallTurn = await sendPrompt(
      "What is Zorvan's examination eligibility under the policy?"
    );
    await expect(
      recallTurn.getByTestId("message-memory-used-badge")
    ).toBeVisible({ timeout: 15_000 });
    await recallTurn.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      recallTurn.getByTestId("knowledge-grounding-panel")
    ).toContainText(/eligible/i);
    await page.screenshot({
      path: screenshotPath(testInfo, "final_scenario_d_memory.png"),
      fullPage: true,
    });

    // Conversation History restoration: switch back to the earlier conversation cleanly
    await sidebar.getByText("Understand this handbook.").click();
    await expect(page.getByTestId("message-bubble-user").first()).toContainText(
      "Understand this handbook.",
      { timeout: 10_000 }
    );

    // =========================================================================
    // SCENARIO E — GENERAL ASSISTANT, CALCULATION, RESEARCH GUARD, TOOLS & UNSUPPORTED
    // =========================================================================
    await page.getByRole("button", { name: "New chat" }).click();
    const generalReply = await sendPrompt("Hello!");
    await expect(
      generalReply.getByTestId("message-intent-badge")
    ).toContainText(/Direct Conversation/i, { timeout: 15_000 });

    const calcReply = await sendPrompt("Calculate (240 * 1.15) + 24.");
    await expect(calcReply.getByTestId("message-tool-executions")).toContainText(
      "math.evaluate_expression · succeeded",
      { timeout: 15_000 }
    );

    // Unsupported/restricted research URL triggers honest SSRF protection
    const ssrfReply = await sendPrompt(
      "Research http://127.0.0.1:8000/secret and summarize."
    );
    await expect(
      ssrfReply.getByTestId("message-research-status-note")
    ).toContainText("SSRF", { timeout: 15_000 });

    // Authorized tool execution inside Intelligence & Evidence Drawer
    await page.getByRole("button", { name: "Intelligence & Evidence" }).click();
    const drawer = page.getByTestId("agent-context-drawer");
    await expect(drawer).toBeVisible();
    const toolsPanel = drawer.getByTestId("controlled-tools-panel");
    await toolsPanel
      .getByTestId("tool-select")
      .selectOption("math.evaluate_expression");
    await toolsPanel.getByTestId("run-tool-button").click();
    await expect(toolsPanel.getByTestId("tool-execution-output")).toContainText(
      '"formatted": "138"',
      { timeout: 10_000 }
    );
    await page.screenshot({
      path: screenshotPath(testInfo, "final_scenario_e_tools.png"),
      fullPage: true,
    });
    await drawer
      .getByRole("button", { name: "Close intelligence and evidence context" })
      .click();

    // Unsupported file format shows clear, calm error scoped to composer error banner without crashing
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "legacy.xls",
      mimeType: "application/vnd.ms-excel",
      buffer: Buffer.from("legacy binary"),
    });
    await expect(page.getByTestId("composer-attachment-error")).toContainText(
      /Legacy binary|\.xls|unsupported/i,
      { timeout: 10_000 }
    );

    // Mobile responsive check (390x844)
    await page.setViewportSize({ width: 390, height: 844 });
    const hasMobileOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1
    );
    expect(hasMobileOverflow).toBe(false);
    await page.screenshot({
      path: screenshotPath(testInfo, "final_mobile_chat.png"),
      fullPage: true,
    });

    // Settings & Memory controls check via Profile Menu -> /account
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByTestId("profile-menu-button").click();
    await page.getByTestId("menu-account-settings").click();
    await expect(page).toHaveURL(/\/account$/, { timeout: 10_000 });
    await expect(page.getByTestId("settings-workspace-section")).toBeVisible();
    await expect(page.getByTestId("memory-settings-section")).toContainText(
      "concise bulleted executive summaries",
      { timeout: 10_000 }
    );
    await page.screenshot({
      path: screenshotPath(testInfo, "final_settings_account.png"),
      fullPage: true,
    });
  });
});
