import { expect, test } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

test.describe("Autonomous Knowledge Acquisition & Automatic Building", () => {
  test("extracts policy & rules from uploaded file, reasons deterministically across 68% -> 80% update, and surfaces contradictory policy conflicts without overwriting", async ({
    page,
  }) => {
    test.setTimeout(60_000);
    const email = uniqueEmail("auto_kb_e2e");
    const password = "AutoKbE2E-Password!2026";

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/register");
    await page.getByLabel("Display name").fill("Autonomous User");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });

    // 1-4. Upload policy document directly inside Chat composer
    const policyText =
      "# College Attendance Policy\n\n" +
      "Students must maintain at least 75% attendance to qualify for examinations.\n";

    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "college-attendance-policy.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(policyText),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      "college-attendance-policy",
      { timeout: 12_000 }
    );
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      "rules",
      { timeout: 5_000 }
    );

    const composer = page.getByLabel("Message Nexa-AI");
    await composer.fill("Understand this attendance policy.");
    await page.getByRole("button", { name: "Send message" }).click();

    const policyReply = page.getByTestId("message-bubble-assistant").last();
    await expect(
      policyReply.getByTestId("message-autonomous-acquisition")
    ).toBeVisible({ timeout: 15_000 });
    await expect(
      policyReply.getByTestId("autonomous-lifecycle-badge")
    ).toContainText("persisted");

    // Duplicate upload shows deduplicated notice cleanly
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "college-attendance-policy.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(policyText),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      "already indexed",
      { timeout: 10_000 }
    );
    await page
      .getByRole("button", { name: "Dismiss indexed knowledge notice" })
      .click();

    // Teach student attendance = 68% in conversation -> reason deterministically -> ineligible
    await composer.fill("Remember that Zorvan's attendance is 68%.");
    await page.getByRole("button", { name: "Send message" }).click();
    const learnReply = page.getByTestId("message-bubble-assistant").last();
    await expect(
      learnReply.getByTestId("message-autonomous-acquisition")
    ).toContainText("attendance", { timeout: 15_000 });

    await composer.fill("What is Zorvan's examination eligibility?");
    await page.getByRole("button", { name: "Send message" }).click();
    const reason68 = page.getByTestId("message-bubble-assistant").last();
    await expect(reason68.getByTestId("knowledge-grounding-toggle")).toBeVisible({
      timeout: 15_000,
    });
    await reason68.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      reason68.getByTestId("knowledge-grounding-panel")
    ).toContainText("ineligible");

    // Update Zorvan's attendance 68% -> 80% -> confirm conclusion flips to eligible
    await composer.fill("Change Zorvan's attendance from 68% to 80%.");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(
      page
        .getByTestId("message-bubble-assistant")
        .last()
        .getByTestId("message-autonomous-acquisition")
    ).toContainText("80", { timeout: 15_000 });

    await composer.fill("What is Zorvan's examination eligibility now?");
    await page.getByRole("button", { name: "Send message" }).click();
    const reason80 = page.getByTestId("message-bubble-assistant").last();
    await expect(reason80.getByTestId("knowledge-grounding-toggle")).toBeVisible({
      timeout: 15_000,
    });
    await reason80.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      reason80.getByTestId("knowledge-grounding-panel")
    ).toContainText("eligible");

    // Upload contradictory policy (85%) -> conflict detected without silent overwrite
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "revised-attendance-policy.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(
        "# Revised Policy\n\nStudents must maintain at least 85% attendance to qualify for examinations.\n"
      ),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      "conflict",
      { timeout: 10_000 }
    );

    await composer.fill("Understand this updated policy document.");
    await page.getByRole("button", { name: "Send message" }).click();
    const conflictReply = page.getByTestId("message-bubble-assistant").last();
    await expect(
      conflictReply.getByTestId("autonomous-conflict-list")
    ).toBeVisible({ timeout: 15_000 });
    await conflictReply.getByTestId("autonomous-keep-existing-btn").click();
    await expect(
      conflictReply.getByTestId("autonomous-resolution-note")
    ).toContainText("Kept existing", { timeout: 10_000 });

    // Reload persistence verification
    await page.reload();
    await expect(page.getByTestId("message-bubble-assistant").last()).toBeVisible({
      timeout: 15_000,
    });
  });

  test("distinguishes casual statements from explicit Remember/Update/Forget instructions across conversations", async ({
    page,
  }) => {
    test.setTimeout(60_000);
    const email = uniqueEmail("conv_acq_e2e");
    const password = "ConvAcqE2E-Password!2026";

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/register");
    await page.getByLabel("Display name").fill("Conversational KB User");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });

    const composer = page.getByLabel("Message Nexa-AI");
    const sendBtn = page.getByRole("button", { name: "Send message" });

    // 1. Casual statement must not trigger autonomous KB persistence
    await composer.fill("Zorvan has 68% attendance.");
    await sendBtn.click();
    await expect(page.getByTestId("message-bubble-assistant")).toHaveCount(1, {
      timeout: 15_000,
    });
    const casualBubble = page.getByTestId("message-bubble-assistant").last();
    await expect(
      casualBubble.getByTestId("message-autonomous-acquisition")
    ).toHaveCount(0);

    // 2. Explicit instruction persists as user-provided unverified fact
    await composer.fill("Remember that Zorvan has 68% attendance.");
    await sendBtn.click();
    await expect(page.getByTestId("message-bubble-assistant")).toHaveCount(2, {
      timeout: 15_000,
    });
    const rememberBubble = page.getByTestId("message-bubble-assistant").last();
    await expect(
      rememberBubble.getByTestId("message-autonomous-acquisition")
    ).toContainText("persisted", { timeout: 15_000 });
    await expect(rememberBubble).not.toContainText(/cannot save/i);

    // 3. New conversation retrieves 68% cleanly while preserving unverified status
    await page.getByRole("button", { name: /New chat/i }).first().click();
    await composer.fill("What is Zorvan's attendance?");
    await sendBtn.click();
    const retrieveBubble = page.getByTestId("message-bubble-assistant").last();
    await expect(retrieveBubble).toBeVisible({ timeout: 15_000 });
    await retrieveBubble.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      retrieveBubble.getByTestId("knowledge-grounding-panel")
    ).toContainText(/unverified/i);

    // 4. Update Zorvan's attendance to 80%
    await composer.fill("Update Zorvan's attendance to 80%.");
    await sendBtn.click();
    await expect(
      page
        .getByTestId("message-bubble-assistant")
        .last()
        .getByTestId("message-autonomous-acquisition")
    ).toContainText("80", { timeout: 15_000 });

    // 5. Forget Zorvan's attendance archives fact cleanly
    await composer.fill("Forget Zorvan's attendance.");
    await sendBtn.click();
    await expect(
      page
        .getByTestId("message-bubble-assistant")
        .last()
        .getByTestId("message-autonomous-acquisition")
    ).toContainText(/archived/i, { timeout: 15_000 });
  });
});
