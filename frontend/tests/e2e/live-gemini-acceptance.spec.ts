import { expect, test } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

test.describe("Live Gemini + PostgreSQL + Qdrant Production Acceptance Journey", () => {
  test.skip(
    process.env.PLAYWRIGHT_LIVE_GEMINI !== "1",
    "Set PLAYWRIGHT_LIVE_GEMINI=1 to run the live Gemini + Qdrant browser acceptance suite."
  );

  test("executes complete 20-step user journey: auth, acquisition, indexing, factual, semantic, graph, rule inference, conflict, insufficient knowledge, evidence, follow-up, persistence, archive cleanup, and logout", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    const suffix = Date.now().toString(36);
    const email = uniqueEmail("release_accept");
    const password = `ReleaseAccept!Pass_${suffix}_99`;

    // 1-2. Open production-configured app and register a new user
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/register");
    await page.getByLabel("Display name").fill("Release Acceptance Tester");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 20_000 });
    await expect(page.getByTestId("chat-welcome-screen")).toBeVisible();

    // 3-4. Logout and re-login cleanly -> Unified NEXA-AI Chat
    await page.getByTestId("profile-menu-button").click();
    await page.getByRole("menuitem", { name: "Sign out", exact: true }).click();
    await expect(page).toHaveURL(/\/login$/, { timeout: 15_000 });

    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 20_000 });

    // 5-6. Acquire structured knowledge, graph chain, and conflicting facts in /knowledge UI
    await page.getByTestId("profile-menu-button").click();
    await page.getByTestId("menu-account-settings").click();
    await expect(page).toHaveURL(/\/account$/, { timeout: 10_000 });
    await page.getByTestId("settings-knowledge-link").click();
    await expect(page).toHaveURL(/\/knowledge$/, { timeout: 10_000 });

    const bundleTitle = `Production Topology Bundle ${suffix}`;
    const bundleJson = JSON.stringify({
      entities: [
        { slug: "platform-team", name: "Platform Team", entity_type: "team" },
        { slug: "gateway-core", name: "Gateway Core", entity_type: "service" },
        { slug: "region-west", name: "Region West", entity_type: "region" },
        { slug: "engineering", name: "Engineering", entity_type: "department" },
        { slug: "finance", name: "Finance", entity_type: "department" },
        { slug: "large", name: "Large", entity_type: "classification" },
      ],
      relations: [
        { slug: "owns-service", name: "Owns Service" },
        { slug: "deployed-in", name: "Deployed In" },
        { slug: "employee-count", name: "Employee Count" },
        { slug: "classified-as", name: "Classified As" },
        { slug: "primary-region", name: "Primary Region", is_functional: true },
      ],
      facts: [
        {
          subject_slug: "platform-team",
          relation_slug: "owns-service",
          object_slug: "gateway-core",
          verification_status: "verified",
          excerpt: "Platform Team owns Gateway Core.",
          locator: "graph-1",
        },
        {
          subject_slug: "gateway-core",
          relation_slug: "deployed-in",
          object_slug: "region-west",
          verification_status: "verified",
          excerpt: "Gateway Core is deployed in Region West.",
          locator: "graph-2",
        },
        {
          subject_slug: "engineering",
          relation_slug: "employee-count",
          object_value: "25",
          object_datatype: "number",
          verification_status: "verified",
          excerpt: "Engineering employs 25 engineers.",
          locator: "dept-1",
        },
        {
          subject_slug: "finance",
          relation_slug: "employee-count",
          object_value: "10",
          object_datatype: "number",
          verification_status: "verified",
          excerpt: "Finance employs 10 analysts.",
          locator: "dept-2",
        },
        {
          subject_slug: "gateway-core",
          relation_slug: "primary-region",
          object_value: "us-west-2",
          object_datatype: "string",
          verification_status: "verified",
          excerpt: "Operations runbook lists Gateway Core primary region as us-west-2.",
          locator: "conflict-1",
        },
        {
          subject_slug: "gateway-core",
          relation_slug: "primary-region",
          object_value: "eu-central-1",
          object_datatype: "string",
          verification_status: "verified",
          excerpt: "Legacy architecture sheet lists Gateway Core primary region as eu-central-1.",
          locator: "conflict-2",
        },
      ],
    });

    await page.getByLabel("Source Title").fill(bundleTitle);
    await page.getByLabel("Structured JSON Bundle").fill(bundleJson);
    await page.getByTestId("acquire-submit-button").click();
    await expect(page.getByTestId("knowledge-status-banner")).toContainText(
      bundleTitle,
      { timeout: 15_000 }
    );

    // Confirm PostgreSQL persistence on Facts tab
    await page.getByTestId("knowledge-tab-facts").click();
    await expect(page.getByTestId("knowledge-facts-list")).toContainText(
      "Engineering (engineering)",
      { timeout: 10_000 }
    );

    // Create deterministic rule via /rules UI and verify PostgreSQL forward preview
    await page.getByTestId("profile-menu-button").click();
    await page.getByTestId("menu-account-settings").click();
    await page.getByTestId("settings-rules-link").click();
    await expect(page).toHaveURL(/\/rules$/, { timeout: 10_000 });

    await page.getByTestId("new-rule-button").click();
    await page.getByLabel(/^Slug/).fill(`large-dept-rel-${suffix}`);
    await page.getByLabel("Name").fill("Large Department Classification");
    await page.getByLabel("Relation Slug").first().fill("employee-count");
    await page.getByLabel("Threshold / Value").fill("20");
    await page.getByLabel("Emit Reasoning Flag").check();
    await page.getByLabel("Flag Code").fill("large-department");
    await page.getByLabel("Message Template").fill("?d exceeds 20 employees");
    await page.getByTestId("rule-submit-button").click();

    await expect(
      page.getByTestId(`knowledge-rule-item-large-dept-rel-${suffix}`)
    ).toBeVisible({ timeout: 10_000 });

    await page.getByTestId("rules-preview-button").click();
    await expect(page.getByTestId("rules-preview-result")).toContainText(
      "Engineering (engineering) --[classified-as]-> Large (large)",
      { timeout: 10_000 }
    );

    // 7-8. Return to Chat, acquire markdown policy document, wait for Gemini 768d embedding + Qdrant indexing
    await page.getByRole("link", { name: "Chat", exact: true }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 10_000 });

    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: `dr-policy-${suffix}.md`,
      mimeType: "text/markdown",
      buffer: Buffer.from(
        "# Disaster Recovery Policy\n\n" +
          "All production databases require encrypted snapshots every 6 hours stored in immutable off-host vaults.\n"
      ),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      `dr-policy-${suffix}`,
      { timeout: 15_000 }
    );

    const semanticWaitMs = Number.parseInt(
      process.env.PLAYWRIGHT_SEMANTIC_WAIT_MS || "6500",
      10
    );
    await page.waitForTimeout(semanticWaitMs);

    const composer = page.getByLabel("Message Nexa-AI");
    const sendMessageAndAwaitBubble = async (prompt: string) => {
      const expectedIndex = await page
        .getByTestId("message-bubble-assistant")
        .count();
      await composer.fill(prompt);
      await page.getByRole("button", { name: "Send message" }).click();
      const bubble = page.getByTestId("message-bubble-assistant").nth(expectedIndex);
      await expect(bubble).toBeVisible({ timeout: 45_000 });
      return bubble;
    };

    // 9. Direct factual question
    const factualBubble = await sendMessageAndAwaitBubble(
      "How many employees work in Finance?"
    );
    await expect(factualBubble).toContainText(/10/, { timeout: 10_000 });

    // 10. Semantic / paraphrased question (no literal "encrypted snapshots" or "immutable") + evidence check
    const semanticBubble = await sendMessageAndAwaitBubble(
      "How frequently must disaster recovery copies be stored in tamper-proof off-site vaults?"
    );
    await expect(semanticBubble).toContainText(/6\s*hours/i, { timeout: 10_000 });
    await semanticBubble.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      semanticBubble.getByTestId("grounding-semantic-status")
    ).toContainText(/Available|matched/i);
    await expect(
      semanticBubble.getByTestId("knowledge-grounding-panel")
    ).toContainText(`dr-policy-${suffix}`);

    // 11. Graph relationship question
    const graphBubble = await sendMessageAndAwaitBubble(
      "How is Platform Team connected to Region West in our knowledge graph?"
    );
    await expect(graphBubble).toContainText(/Gateway Core/i, { timeout: 10_000 });

    // 12 & 15. Deterministic rule inference + evidence inspection
    const ruleBubble = await sendMessageAndAwaitBubble(
      "Using our knowledge base and rules, which department is classified as Large?"
    );
    await expect(ruleBubble).toContainText(/Engineering/i, { timeout: 10_000 });
    await ruleBubble.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      ruleBubble.getByTestId("grounding-derived-summaries-list")
    ).toContainText("Engineering (engineering) --[classified-as]--> Large (large)");

    // 13 & 15. Conflicting facts question + conflict provenance inspection
    const conflictBubble = await sendMessageAndAwaitBubble(
      "What is the primary region for Gateway Core? Are there conflicting facts?"
    );
    await expect(conflictBubble).toContainText(/us-west-2/i, { timeout: 10_000 });
    await expect(conflictBubble).toContainText(/eu-central-1/i, { timeout: 10_000 });
    await conflictBubble.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      conflictBubble.getByTestId("grounding-conflicts-alert")
    ).toBeVisible();

    // 14. Insufficient knowledge question (must answer honestly without fabricating)
    const gapBubble = await sendMessageAndAwaitBubble(
      "What is the Mars Colony cafeteria's Thursday lunch menu in our internal knowledge base?"
    );
    await expect(gapBubble).toContainText(
      /not|no\s+(?:information|knowledge|facts|records|data|mention)|don't\s+have|do\s+not\s+have|cannot\s+find|insufficient/i,
      { timeout: 10_000 }
    );

    // 16. Contextual follow-up
    const followUpBubble = await sendMessageAndAwaitBubble(
      "Going back to the departments we stored, how does Engineering's headcount compare to Finance's?"
    );
    await expect(followUpBubble).toContainText(/25/, { timeout: 10_000 });
    await expect(followUpBubble).toContainText(/10/, { timeout: 10_000 });

    // 17. Verify conversation persistence across full reload
    await page.reload();
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText(/25/, { timeout: 15_000 });

    // 18-19. Archive document source via /knowledge UI and allow worker delete cleanup
    await page.getByTestId("profile-menu-button").click();
    await page.getByTestId("menu-account-settings").click();
    await page.getByTestId("settings-knowledge-link").click();
    await expect(page).toHaveURL(/\/knowledge$/, { timeout: 10_000 });

    const docRow = page
      .getByTestId("knowledge-sources-list")
      .locator("li")
      .filter({ hasText: `dr-policy-${suffix}` });
    await expect(docRow).toBeVisible({ timeout: 10_000 });
    await docRow.getByRole("button", { name: "Archive" }).click();
    await expect(page.getByTestId("knowledge-status-banner")).toContainText(
      "Archived source",
      { timeout: 10_000 }
    );
    await page.waitForTimeout(semanticWaitMs);

    // 20. Secure logout
    await page.getByTestId("profile-menu-button").click();
    await page.getByRole("menuitem", { name: "Sign out", exact: true }).click();
    await expect(page).toHaveURL(/\/login$/, { timeout: 15_000 });
  });
});
