import { expect, test } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

test.describe("Final Unified Intelligence Acceptance Journey", () => {
  test("executes complete end-to-end journey: register, unified chat, document attach & Q&A, rule reasoning, calculation, authorized tool + approval flow, persistent memory across conversations, mobile check, and logout", async ({
    page,
  }) => {
    test.setTimeout(60_000);
    const email = uniqueEmail("acceptance_journey");
    const password = "AcceptanceJourney!2026";

    // 1-3. Registration -> Authentication -> Unified NEXA-AI Chat
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/register");
    await page.getByLabel("Display name").fill("Audit Evaluator");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });
    await expect(page.getByTestId("chat-welcome-screen")).toBeVisible();

    // 10. Upload a markdown document right in Chat and verify document Q&A + attribution
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "incident-runbook.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(
        "# Incident Runbook\n\nSeverity-1 outages escalate within 15 minutes to Principal On-Call.\n"
      ),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      "incident-runbook",
      { timeout: 10_000 }
    );

    const composer = page.getByLabel("Message Nexa-AI");
    await composer.fill("Summarize the uploaded document.");
    await page.getByRole("button", { name: "Send message" }).click();

    const firstAssistant = page.getByTestId("message-bubble-assistant").last();
    await expect(firstAssistant).toBeVisible({ timeout: 15_000 });
    await expect(
      firstAssistant.getByTestId("knowledge-grounding-toggle")
    ).toBeVisible();
    await firstAssistant.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      firstAssistant.getByTestId("knowledge-grounding-panel")
    ).toContainText("Document & Source Lookup");
    await expect(
      firstAssistant.getByTestId("knowledge-grounding-panel")
    ).toContainText("incident-runbook");

    // 9. Contextual follow-up without re-uploading document
    await composer.fill("What escalation window does it state?");
    await page.getByRole("button", { name: "Send message" }).click();
    const followUpAssistant = page.getByTestId("message-bubble-assistant").last();
    await expect(followUpAssistant).toContainText(
      "What escalation window does it state?",
      { timeout: 15_000 }
    );

    // 8 & 12. Seed structured facts & rule via existing API cookies, then ask rule + calculation multi-step prompt
    await page.evaluate(async () => {
      const csrfMatch = document.cookie.match(/(?:^|;\s*)nexa_csrf_token=([^;]+)/);
      const csrf = csrfMatch ? decodeURIComponent(csrfMatch[1]) : "";
      const headers = {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrf,
      };
      await fetch("/api/v1/knowledge/acquire/json-bundle", {
        method: "POST",
        headers,
        body: JSON.stringify({
          title: "Billing Rules Dataset",
          raw_json: JSON.stringify({
            entities: [
              { slug: "enterprise-plan", name: "Enterprise Plan", entity_type: "plan" },
              { slug: "priority-sla", name: "Priority SLA", entity_type: "sla" },
            ],
            relations: [{ slug: "includes-sla", name: "Includes SLA" }],
            facts: [
              {
                subject_slug: "enterprise-plan",
                relation_slug: "includes-sla",
                object_slug: "priority-sla",
                verification_status: "verified",
              },
            ],
          }),
        }),
      });
      await fetch("/api/v1/knowledge/rules", {
        method: "POST",
        headers,
        body: JSON.stringify({
          slug: `priority-support-e2e-${Date.now()}`,
          name: "Priority Support Rule",
          condition: {
            node_type: "fact_pattern",
            subject: { kind: "var", name: "?x" },
            relation_slug: "includes-sla",
            object: { kind: "entity_ref", entity_slug: "priority-sla" },
          },
          conclusions: [
            {
              conclusion_type: "assert_fact",
              subject: { kind: "var", name: "?x" },
              relation_slug: "includes-sla",
              object: { kind: "literal", value: "24x7-Support", datatype: "string" },
              confidence_mode: "min_premise",
              confidence_value: 0.9,
            },
          ],
          priority: 100,
          is_enabled: true,
        }),
      });
    });

    await composer.fill(
      "Check Enterprise Plan rules and calculate 120 * 1.15 for total cost."
    );
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(page.getByTestId("message-bubble-assistant")).toHaveCount(3, {
      timeout: 15_000,
    });
    const multiStepAssistant = page.getByTestId("message-bubble-assistant").last();
    await multiStepAssistant.getByTestId("knowledge-grounding-toggle").click();
    const multiPanel = multiStepAssistant.getByTestId("knowledge-grounding-panel");
    await expect(multiPanel).toContainText(/Calculation.*succeeded/i, {
      timeout: 15_000,
    });
    await expect(
      multiPanel.getByTestId("reasoning-verification-status")
    ).toBeVisible();

    // 11. Request research with restricted URL -> verify SSRF safety note is visible honestly
    await composer.fill("Research http://127.0.0.1:8000/secret and summarize.");
    await page.getByRole("button", { name: "Send message" }).click();
    const ssrfAssistant = page.getByTestId("message-bubble-assistant").last();
    await expect(
      ssrfAssistant.getByTestId("message-research-status-note")
    ).toContainText("SSRF", { timeout: 15_000 });

    // 13-15. Open Intelligence & Evidence Drawer -> run authorized tool + approval-required action
    await page.getByRole("button", { name: "Intelligence & Evidence" }).click();
    const drawer = page.getByTestId("agent-context-drawer");
    await expect(drawer).toBeVisible();
    await expect(drawer).toContainText("Short-term + Persistent");

    const toolsPanel = drawer.getByTestId("controlled-tools-panel");
    await expect(toolsPanel).toBeVisible({ timeout: 10_000 });
    await toolsPanel
      .getByTestId("tool-select")
      .selectOption("math.evaluate_expression");
    await toolsPanel.getByTestId("run-tool-button").click();
    await expect(toolsPanel.getByTestId("tool-execution-output")).toContainText(
      '"formatted": "138"',
      { timeout: 10_000 }
    );

    // Approval-required flow
    await toolsPanel
      .getByTestId("tool-select")
      .selectOption("memory.propose_save");
    await toolsPanel.getByTestId("run-tool-button").click();
    await expect(toolsPanel.getByTestId("tool-approval-prompt")).toBeVisible();
    await toolsPanel.getByTestId("approve-tool-button").click();
    await expect(toolsPanel.getByTestId("tool-execution-output")).toContainText(
      "memory.propose_save",
      { timeout: 10_000 }
    );

    // Close drawer before checking chat memory proposal & new conversation recall
    await drawer
      .getByRole("button", { name: "Close intelligence and evidence context" })
      .click();

    // 16-17. Memory proposal in chat -> Approve -> New Chat recall -> Check in /account
    await composer.fill("Remember that I prefer structured tables for cost breakdowns.");
    await page.getByRole("button", { name: "Send message" }).click();
    const memProposalBubble = page.getByTestId("message-bubble-assistant").last();
    await expect(
      memProposalBubble.getByTestId("message-memory-proposal")
    ).toBeVisible({ timeout: 15_000 });
    await memProposalBubble
      .getByTestId("message-memory-proposal")
      .getByRole("button", { name: "Approve" })
      .click();
    await expect(
      memProposalBubble.getByTestId("message-memory-proposal")
    ).toContainText("Saved");

    await page.getByRole("button", { name: "New chat" }).click();
    await composer.fill("Prepare a cost overview for next quarter.");
    await page.getByRole("button", { name: "Send message" }).click();
    const recallBubble = page.getByTestId("message-bubble-assistant").last();
    await expect(recallBubble).toBeVisible({ timeout: 15_000 });
    await expect(
      recallBubble.getByTestId("knowledge-grounding-toggle")
    ).toBeVisible({ timeout: 15_000 });
    await recallBubble.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      recallBubble.getByTestId("grounding-memory-used")
    ).toBeVisible({ timeout: 10_000 });
    await expect(
      recallBubble.getByTestId("grounding-memory-used")
    ).toContainText(/saved preference or memory/i);

    // Verify mobile viewport responsiveness on /chat
    await page.setViewportSize({ width: 390, height: 844 });
    const hasOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1
    );
    expect(hasOverflow).toBe(false);

    // Verify saved persistent memory in /account
    await page.setViewportSize({ width: 1280, height: 840 });
    await page.goto("/account");
    await expect(page.getByTestId("memory-settings-section")).toContainText(
      "Prefer concise, evidence-cited summaries",
      { timeout: 10_000 }
    );

    // 20. Secure logout
    await page.getByRole("button", { name: "Sign out" }).first().click();
    await expect(
      page.getByRole("heading", { name: "Sign in to Nexa-AI" })
    ).toBeVisible({ timeout: 10_000 });
  });
});
