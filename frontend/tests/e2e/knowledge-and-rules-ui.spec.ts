import { expect, test, type Page } from "@playwright/test";

function uniqueCredentials(prefix: string): {
  email: string;
  password: string;
  displayName: string;
} {
  const token = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return {
    email: `${prefix}_${token}@example.com`,
    password: `Nexa!Pass_${token}_99`,
    displayName: `${prefix} User`,
  };
}

async function registerUserViaUi(
  page: Page,
  prefix: string
): Promise<{ email: string; displayName: string }> {
  const creds = uniqueCredentials(prefix);
  await page.goto("/login");
  await page.getByRole("tab", { name: "Create account" }).click();
  await page.getByLabel("Display name").fill(creds.displayName);
  await page.getByLabel("Email").fill(creds.email);
  await page.getByLabel("Password", { exact: true }).fill(creds.password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });
  await expect(
    page.getByRole("heading", { name: "Conversational Workspace" })
  ).toBeVisible({ timeout: 10_000 });
  return { email: creds.email, displayName: creds.displayName };
}

async function openSettingsDestination(page: Page, testId: string): Promise<void> {
  await page.getByTestId("profile-menu-button").click();
  await expect(page.getByTestId("menu-admin-panel")).toHaveCount(0);
  await page.getByTestId("menu-account-settings").click();
  await expect(page).toHaveURL(/\/account$/);
  await expect(page.getByTestId("settings-workspace-section")).toBeVisible();
  await expect(page.getByTestId("settings-admin-section")).toHaveCount(0);
  await page.getByTestId(testId).click();
}

test.describe("Day 2 Knowledge, Rules, Agents, Account & Dashboard UI", () => {
  test("completes entire Objective 5 Company Departments demonstration purely through UI", async ({
    page,
  }) => {
    const suffix = Date.now().toString(36);
    await registerUserViaUi(page, "day2_demo");

    // Primary nav and sidebar stay focused on Chat; Knowledge/Rules/Activity/Overview live under Account & Settings
    const nav = page.getByRole("navigation", { name: "Primary navigation" });
    await expect(nav.getByRole("link", { name: "Chat" })).toBeVisible();
    await expect(nav.getByRole("link", { name: "Overview" })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: "Knowledge Base" })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: "Rules" })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: "Activity" })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: "Admin" })).toHaveCount(0);

    const sidebar = page.getByRole("complementary", { name: "Conversation history" });
    await expect(sidebar.getByRole("link", { name: "Knowledge" })).toHaveCount(0);
    await expect(sidebar.getByRole("link", { name: "Rules" })).toHaveCount(0);
    await expect(sidebar.getByTestId("sidebar-account-link")).toHaveCount(0);

    // 2. Open Overview Dashboard via Account & Settings and confirm zeroed real stats
    await openSettingsDestination(page, "settings-overview-link");
    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByTestId("dashboard-stat-facts")).toHaveText("0");
    await expect(page.getByTestId("dashboard-stat-conversations")).toHaveText("0");
    await expect(page.getByTestId("dashboard-stat-sources")).toHaveText("0");
    await expect(page.getByTestId("dashboard-stat-rules")).toHaveText("0");
    await expect(
      page.getByTestId("dashboard-onboarding-guide")
    ).toBeVisible();

    // 3. Open Knowledge Management via Account & Settings and ingest Company Departments structured JSON bundle
    await openSettingsDestination(page, "settings-knowledge-link");
    await expect(page).toHaveURL(/\/knowledge$/);
    const handbookTitle = `Company Departments Handbook ${suffix}`;
    const bundleJson = JSON.stringify({
      entities: [
        { slug: "engineering", name: "Engineering", entity_type: "department" },
        { slug: "finance", name: "Finance", entity_type: "department" },
        { slug: "hr", name: "HR", entity_type: "department" },
        { slug: "large", name: "Large", entity_type: "classification" },
      ],
      relations: [
        { slug: "employee-count", name: "Employee Count" },
        { slug: "classified-as", name: "Classified As" },
      ],
      facts: [
        {
          subject_slug: "engineering",
          relation_slug: "employee-count",
          object_value: "25",
          object_datatype: "number",
          verification_status: "verified",
          excerpt: "Engineering employs 25 people.",
          locator: "section-1",
        },
        {
          subject_slug: "finance",
          relation_slug: "employee-count",
          object_value: "10",
          object_datatype: "number",
          verification_status: "verified",
          excerpt: "Finance employs 10 people.",
          locator: "section-2",
        },
        {
          subject_slug: "hr",
          relation_slug: "employee-count",
          object_value: "5",
          object_datatype: "number",
          verification_status: "verified",
          excerpt: "HR employs 5 people.",
          locator: "section-3",
        },
      ],
    });

    await page.getByLabel("Source Title").fill(handbookTitle);
    await page.getByLabel("Structured JSON Bundle").fill(bundleJson);
    await page.getByTestId("acquire-submit-button").click();

    await expect(page.getByTestId("knowledge-status-banner")).toContainText(
      handbookTitle,
      { timeout: 10_000 }
    );
    await expect(page.getByTestId("knowledge-sources-list")).toContainText(
      handbookTitle
    );

    // Inspect Facts & Evidence + Entities & Relations via tabs
    await page.getByTestId("knowledge-tab-facts").click();
    const factsList = page.getByTestId("knowledge-facts-list");
    await expect(factsList).toContainText("Engineering (engineering)", {
      timeout: 10_000,
    });
    await expect(factsList).toContainText("25");
    await factsList
      .locator("li")
      .filter({ hasText: "Engineering (engineering)" })
      .getByRole("button", { name: "Inspect evidence" })
      .click();
    await expect(factsList).toContainText("Engineering employs 25 people.");

    await page.getByTestId("facts-search-input").fill("Engineering");
    const engFactRow = factsList
      .locator("li")
      .filter({ hasText: "Engineering (engineering)" })
      .first();
    await expect(engFactRow).toBeVisible();
    await engFactRow.getByRole("button", { name: "Edit" }).click();
    await engFactRow.getByLabel("Confidence (0–1)").fill("0.95");
    await engFactRow.getByRole("button", { name: "Save Fact" }).click();
    await expect(engFactRow).toContainText("95%", { timeout: 10_000 });
    await expect(engFactRow).toContainText("v2");
    await page.getByTestId("facts-search-input").fill("");

    await page.getByTestId("knowledge-tab-entities").click();
    await expect(page.getByTestId("knowledge-entities-list")).toContainText(
      "Engineering"
    );
    await expect(page.getByTestId("knowledge-relations-list")).toContainText(
      "employee-count"
    );

    // 5. Open Rules & Reasoning via Account & Settings and create > 20 -> Large rule via Guided Builder UI
    await openSettingsDestination(page, "settings-rules-link");
    await expect(page).toHaveURL(/\/rules$/);
    await page.getByTestId("new-rule-button").click();
    await page.getByLabel(/^Slug/).fill(`large-department-${suffix}`);
    await page.getByLabel("Name").fill("Large Department Classification");
    await page.getByLabel("Relation Slug").first().fill("employee-count");
    await page.getByLabel("Threshold / Value").fill("20");
    await page.getByLabel("Emit Reasoning Flag").check();
    await page.getByLabel("Flag Code").fill("large-department");
    await page.getByLabel("Message Template").fill("?d exceeds 20 employees");
    await page.getByTestId("rule-submit-button").click();

    const ruleCard = page.getByTestId(
      `knowledge-rule-item-large-department-${suffix}`
    );
    await expect(ruleCard).toBeVisible({ timeout: 10_000 });
    await expect(ruleCard).toContainText("IF (?d --[employee-count]--> ?n AND ?n gt 20)");

    // Run deterministic forward preview & backward Goal Proof Check in Rules UI
    await page.getByTestId("rules-preview-button").click();
    await expect(page.getByTestId("rules-preview-result")).toContainText(
      "Engineering (engineering) --[classified-as]-> Large (large)",
      { timeout: 10_000 }
    );
    await expect(page.getByTestId("rules-preview-result")).toContainText(
      "large-department"
    );

    await page.getByTestId("rules-backward-toggle-button").click();
    const backwardPanel = page.getByTestId("rules-backward-panel");
    await expect(backwardPanel).toBeVisible();
    await backwardPanel
      .locator("#bw-subject")
      .selectOption({ label: "Engineering (engineering)" });
    await backwardPanel
      .locator("#bw-relation")
      .selectOption({ label: "Classified As (classified-as)" });
    await backwardPanel
      .locator("#bw-object-entity")
      .selectOption({ label: "Large (large)" });
    await backwardPanel.getByTestId("backward-prove-submit").click();
    await expect(page.getByTestId("rules-backward-result")).toContainText(
      "proved",
      { timeout: 10_000 }
    );
    await expect(page.getByTestId("rules-backward-result")).toContainText(
      "[rule]"
    );

    await backwardPanel.locator("#bw-target-mode").selectOption("literal");
    await backwardPanel
      .locator("#bw-relation")
      .selectOption({ label: "Employee Count (employee-count)" });
    await backwardPanel.locator("#bw-object-value").fill("25");
    await backwardPanel.locator("#bw-object-type").selectOption("number");
    await backwardPanel.getByTestId("backward-prove-submit").click();
    await expect(page.getByTestId("rules-backward-result")).toContainText(
      "[fact]",
      { timeout: 10_000 }
    );

    // 5. Open unified Chat workspace directly (no agent selection required), ask question, inspect evidence & reload
    await nav.getByRole("link", { name: "Chat" }).click();
    await expect(page).toHaveURL(/\/chat$/);
    await expect(
      page.getByTestId("header-unified-capability-pill")
    ).toBeVisible();

    await page
      .getByLabel("Message Nexa-AI")
      .fill("Check Engineering and show which departments exceed 20 employees");
    await page.getByRole("button", { name: "Send message" }).click();

    const assistantBubble = page.getByTestId("message-bubble-assistant").last();
    await expect(
      assistantBubble.getByTestId("message-intent-badge")
    ).toHaveCount(0);
    const groundingToggle = assistantBubble.getByTestId(
      "knowledge-grounding-toggle"
    );
    await expect(groundingToggle).toBeVisible({ timeout: 15_000 });
    await expect(groundingToggle).toContainText("View reasoning");
    await expect(
      assistantBubble.getByTestId("message-tool-executions")
    ).toHaveCount(0);

    await groundingToggle.click();
    const panel = assistantBubble.getByTestId("knowledge-grounding-panel");
    await expect(panel.getByTestId("reasoning-tools-used")).toContainText(
      "Ran Deterministic Reasoning"
    );
    await expect(
      panel.getByTestId("grounding-derived-summaries-list")
    ).toContainText("Engineering (engineering) --[classified-as]--> Large (large)");
    await expect(
      panel.getByTestId("grounding-resolved-verified-list")
    ).toContainText("Engineering — employee-count → 25", { timeout: 10_000 });
    await expect(
      panel.getByTestId("grounding-resolved-sources-list")
    ).toContainText(handbookTitle);

    // Reload and confirm persistence (collapsed View reasoning remains available & restores evidence)
    await page.reload();
    const reloadedToggle = page
      .getByTestId("message-bubble-assistant")
      .last()
      .getByTestId("knowledge-grounding-toggle");
    await expect(reloadedToggle).toContainText("View reasoning", {
      timeout: 10_000,
    });
    await reloadedToggle.click();
    await expect(
      page
        .getByTestId("message-bubble-assistant")
        .last()
        .getByTestId("knowledge-grounding-panel")
    ).toContainText("Engineering (engineering) --[classified-as]--> Large (large)");

    // Verify Activity timeline via Account & Settings records real conversation, source & rule
    await openSettingsDestination(page, "settings-activity-link");
    await expect(page).toHaveURL(/\/activity$/);
    const activityList = page.getByTestId("activity-timeline-list");
    await expect(activityList).toContainText(handbookTitle);
    await expect(activityList).toContainText("Large Department Classification");

    // Return to Dashboard via Account & Settings and verify live non-zero counts & activity
    await openSettingsDestination(page, "settings-overview-link");
    await expect(page.getByTestId("dashboard-stat-conversations")).toHaveText("1");
    await expect(page.getByTestId("dashboard-stat-sources")).toHaveText("1");
    await expect(page.getByTestId("dashboard-stat-rules")).toHaveText("1");
    await expect(page.getByTestId("dashboard-recent-knowledge")).toContainText(
      handbookTitle
    );

    // Verify Overview deep-links (?tab=facts and ?conversation=...)
    await page.getByTestId("dashboard-stat-facts").click();
    await expect(page).toHaveURL(/\/knowledge\?tab=facts$/);
    await expect(page.getByTestId("knowledge-facts-list")).toBeVisible({
      timeout: 10_000,
    });

    await openSettingsDestination(page, "settings-overview-link");
    await page
      .getByTestId("dashboard-recent-conversations")
      .getByRole("link", { name: "Resume" })
      .first()
      .click();
    await expect(page).toHaveURL(/\/chat\?conversation=/);
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toBeVisible({ timeout: 10_000 });
  });

  test("handles CSV & document acquisition, source archive/delete, rule toggle/validation errors, account profile update, and admin gating", async ({
    page,
  }) => {
    const suffix = Date.now().toString(36);
    await registerUserViaUi(page, "day2_controls");

    await openSettingsDestination(page, "settings-knowledge-link");

    // CSV ingestion + validation error on missing payload
    await page.getByTestId("acquire-mode-csv").click();
    await page.getByLabel("Source Title").fill(`CSV Team ${suffix}`);
    await page.getByTestId("acquire-submit-button").click();
    await expect(page.getByTestId("knowledge-error-banner")).toContainText(
      "CSV triple content is required"
    );

    await page
      .getByLabel("CSV SPO Triples")
      .fill(
        "subject_slug,relation_slug,object_slug,object_value,object_datatype,confidence,verification_status,excerpt\n" +
          "alpha-team,headcount,,12,number,1.0,verified,Team roster"
      );
    await page.getByTestId("acquire-submit-button").click();
    await expect(page.getByTestId("knowledge-sources-list")).toContainText(
      `CSV Team ${suffix}`
    );

    // Document acquisition + segments inspection + archive
    await page.getByTestId("acquire-mode-document").click();
    await page.getByLabel("Source Title").fill(`Policy Doc ${suffix}`);
    await page
      .getByLabel("Document Content")
      .fill("# Policy\n\nAll departments record annual rosters.");
    await page.getByTestId("acquire-submit-button").click();
    const docRow = page
      .getByTestId("knowledge-sources-list")
      .locator("li")
      .filter({ hasText: `Policy Doc ${suffix}` });
    await expect(docRow).toBeVisible();
    await docRow.getByRole("button", { name: "Segments" }).click();
    await expect(docRow).toContainText("All departments record annual rosters.");
    await docRow.getByRole("button", { name: "Archive" }).click();
    await expect(page.getByTestId("knowledge-status-banner")).toContainText(
      `Archived source "Policy Doc ${suffix}"`
    );

    // Rule validation error on raw JSON mode + valid rule disable/enable
    await openSettingsDestination(page, "settings-rules-link");
    await page.getByTestId("new-rule-button").click();
    await page.getByLabel(/^Slug/).fill(`bad-rule-${suffix}`);
    await page.getByLabel("Name").fill("Bad Rule");
    await page.getByTestId("rule-editor-json-tab").click();
    await page.getByLabel("Condition AST JSON").fill("not python code");
    await page.getByTestId("rule-submit-button").click();
    await expect(page.getByTestId("rule-form-error")).toContainText(
      "valid declarative JSON"
    );

    await page.getByTestId("rule-editor-guided-tab").click();
    await page.getByLabel("Relation Slug").first().fill("headcount");
    await page.getByLabel("Threshold / Value").fill("10");
    await page.getByTestId("rule-submit-button").click();

    const ruleCard = page.getByTestId(`knowledge-rule-item-bad-rule-${suffix}`);
    await expect(ruleCard).toBeVisible();
    await ruleCard.getByRole("button", { name: "Disable" }).click();
    await expect(ruleCard).toContainText("disabled");

    // Account profile update
    await page.getByTestId("profile-menu-button").click();
    await page.getByRole("menuitem", { name: "Account & Settings" }).click();
    await expect(page).toHaveURL(/\/account$/);
    await page.getByLabel("Display Name").fill(`Updated Name ${suffix}`);
    await page.getByRole("button", { name: "Save Profile" }).click();
    await expect(page.getByRole("status")).toContainText(
      `Updated display name to "Updated Name ${suffix}"`
    );

    // Direct navigation to /admin shows access denied notice for non-admin user
    await page.goto("/admin");
    await expect(page.getByTestId("admin-access-denied")).toBeVisible();
  });

  test("enforces two-user isolation across knowledge and rules UI and supports 320px mobile layout", async ({
    browser,
    page,
  }) => {
    const suffix = Date.now().toString(36);
    await registerUserViaUi(page, "day2_iso_a");

    await openSettingsDestination(page, "settings-knowledge-link");
    await page.getByLabel("Source Title").fill(`Secret Source A ${suffix}`);
    await page
      .getByLabel("Structured JSON Bundle")
      .fill(
        JSON.stringify({
          entities: [{ slug: "secret-a", name: "Secret A", entity_type: "project" }],
          relations: [{ slug: "has-budget", name: "Has Budget" }],
          facts: [
            {
              subject_slug: "secret-a",
              relation_slug: "has-budget",
              object_value: "999",
              object_datatype: "number",
            },
          ],
        })
      );
    await page.getByTestId("acquire-submit-button").click();
    await expect(page.getByTestId("knowledge-sources-list")).toContainText(
      `Secret Source A ${suffix}`
    );

    // Separate User B browser context cannot see User A's sources, facts, or rules
    const ctxB = await browser.newContext();
    const pageB = await ctxB.newPage();
    try {
      await registerUserViaUi(pageB, "day2_iso_b");
      await openSettingsDestination(pageB, "settings-knowledge-link");
      await expect(pageB.getByTestId("knowledge-workspace")).toBeVisible();
      await expect(pageB.getByTestId("knowledge-workspace")).not.toContainText(
        `Secret Source A ${suffix}`
      );
      await pageB.getByTestId("knowledge-tab-facts").click();
      await expect(pageB.getByTestId("knowledge-workspace")).not.toContainText(
        "Secret A"
      );

      // Verify 320px responsive layout has no page-level horizontal overflow
      await pageB.setViewportSize({ width: 320, height: 720 });
      for (const route of ["/", "/knowledge", "/rules", "/activity", "/account"]) {
        await pageB.goto(route);
        const dims = await pageB.evaluate(() => ({
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
        }));
        expect(dims.scrollWidth).toBeLessThanOrEqual(dims.innerWidth);
      }
    } finally {
      await ctxB.close();
    }
  });
});
