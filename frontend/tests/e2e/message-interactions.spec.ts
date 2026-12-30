import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const suffix = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${suffix}@example.com`;
}

async function maybeCapture(
  page: import("@playwright/test").Page,
  fileName: string
): Promise<void> {
  const dir = process.env.NEXA_AFTER_SCREENSHOT_DIR;
  if (!dir) {
    return;
  }
  fs.mkdirSync(dir, { recursive: true });
  await page.screenshot({ path: path.join(dir, fileName), fullPage: false });
}

test.describe("NEXA-AI Complete Chat Experience & Message Interactions", () => {
  test("supports feedback persistence, reply quotes, edit/resubmit, delete, share dialog, multi-file attachments, image notice, and keyboard shortcuts", async ({
    page,
    context,
  }) => {
    test.setTimeout(120_000);
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);

    const pageErrors: string[] = [];
    const consoleErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        consoleErrors.push(msg.text());
      }
    });

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/login");

    // Register a fresh test account
    const email = uniqueEmail("ux_interactions");
    const password = "Ux-Interactions-Password-2026!";

    await page.getByRole("tab", { name: "Create account" }).click();
    await page.getByLabel("Display name").fill("UX Verifier");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 20_000 });

    // 1. Send initial prompt and wait for response
    const input = page.getByLabel("Message Nexa-AI");
    await input.fill("Explain what deterministic rule inference means in one short paragraph.");
    await page.getByRole("button", { name: "Send message" }).click();

    await expect(page.getByTestId("message-bubble-user")).toHaveCount(1);
    await expect(page.getByTestId("message-bubble-assistant")).toHaveCount(1, {
      timeout: 35_000,
    });

    // 2. Assistant Like / Dislike feedback & persistence across reload
    const firstAssistant = page.getByTestId("message-bubble-assistant").first();
    await firstAssistant.hover();
    await firstAssistant.getByTestId("assistant-copy-button").click();
    await expect(firstAssistant.getByTestId("assistant-copy-button")).toHaveText("Copied");

    await firstAssistant.getByTestId("feedback-like-button").click();
    await expect(firstAssistant.getByTestId("feedback-like-button")).toHaveAttribute(
      "aria-pressed",
      "true"
    );

    // 3. Overflow menu -> Share response dialog -> Escape closes
    await firstAssistant.getByTestId("assistant-more-actions-button").click();
    const menu = firstAssistant.getByTestId("assistant-actions-menu");
    await expect(menu).toBeVisible();
    await maybeCapture(page, "ux_assistant_actions_dark.png");

    await expect(menu.getByTestId("menu-read-aloud")).toBeVisible();
    await menu.getByTestId("menu-share-response").click();
    const shareDialog = page.getByTestId("share-dialog");
    await expect(shareDialog).toBeVisible();
    await expect(shareDialog.getByTestId("share-preview-content")).toContainText("NEXA-AI");
    await shareDialog.getByTestId("share-copy-button").click();
    await expect(shareDialog.getByTestId("share-copy-button")).toHaveText("Copied");
    await page.keyboard.press("Escape");
    await expect(shareDialog).toBeHidden();

    // 4. Reply to assistant message -> quote appears in composer -> send reply -> quote renders in user bubble
    await firstAssistant.hover();
    await firstAssistant.getByTestId("assistant-reply-button").click();
    await expect(page.getByTestId("composer-reply-banner")).toBeVisible();
    await expect(page.getByTestId("composer-reply-banner")).toContainText("Replying to NEXA-AI");

    await input.fill("Give a concrete example of that.");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(page.getByTestId("message-bubble-user")).toHaveCount(2);
    await expect(page.getByTestId("message-bubble-assistant")).toHaveCount(2, {
      timeout: 35_000,
    });

    const secondUser = page.getByTestId("message-bubble-user").nth(1);
    await expect(secondUser.getByTestId("message-reply-quote")).toBeVisible();
    await secondUser.getByTestId("message-reply-quote").click();

    // Reload and confirm Like feedback and reply quote persisted cleanly in DB
    await page.reload();
    await expect(page.getByTestId("message-bubble-assistant")).toHaveCount(2, {
      timeout: 20_000,
    });
    await expect(
      page.getByTestId("message-bubble-assistant").first().getByTestId("feedback-like-button")
    ).toHaveAttribute("aria-pressed", "true");
    await expect(
      page.getByTestId("message-bubble-user").nth(1).getByTestId("message-reply-quote")
    ).toBeVisible();

    // Switch to Dislike on second assistant bubble and share full conversation
    const secondAssistant = page.getByTestId("message-bubble-assistant").nth(1);
    await secondAssistant.getByTestId("feedback-dislike-button").click();
    await expect(secondAssistant.getByTestId("feedback-dislike-button")).toHaveAttribute(
      "aria-pressed",
      "true"
    );

    await page.getByTestId("share-conversation-button").click();
    await expect(page.getByTestId("share-dialog")).toBeVisible();
    await expect(page.getByTestId("share-preview-content")).toContainText("### You");
    await page.keyboard.press("Escape");

    // 5. User inline Edit (save in place) -> verify Edited badge persists across reload
    await secondUser.hover();
    await secondUser.getByTestId("user-edit-button").click();
    await expect(secondUser.getByTestId("user-edit-form")).toBeVisible();
    await secondUser
      .getByTestId("user-edit-textarea")
      .fill("Give a concrete university attendance example.");
    await secondUser.getByTestId("user-edit-save-button").click();
    await expect(secondUser).toContainText("Give a concrete university attendance example.");
    await expect(secondUser.getByTestId("message-edited-badge")).toHaveText("Edited");

    await page.reload();
    await expect(page.getByTestId("message-bubble-user").nth(1)).toContainText(
      "Give a concrete university attendance example.",
      { timeout: 20_000 }
    );
    await expect(
      page.getByTestId("message-bubble-user").nth(1).getByTestId("message-edited-badge")
    ).toHaveText("Edited");

    // 6. User Edit & Resubmit -> truncates old second branch & generates fresh reply
    const editedUser = page.getByTestId("message-bubble-user").nth(1);
    await editedUser.hover();
    await editedUser.getByTestId("user-edit-button").click();
    await editedUser
      .getByTestId("user-edit-textarea")
      .fill("Summarize why structured knowledge helps reliability.");
    await editedUser.getByTestId("user-edit-resubmit-button").click();

    await expect(editedUser.getByTestId("user-edit-form")).toBeHidden({ timeout: 20_000 });
    await expect(page.getByTestId("message-bubble-user")).toHaveCount(2, { timeout: 20_000 });
    await expect(page.getByTestId("message-bubble-assistant")).toHaveCount(2, {
      timeout: 35_000,
    });
    await expect(page.getByTestId("message-bubble-user").nth(1)).toContainText(
      "Summarize why structured knowledge helps reliability."
    );

    // Light mode active view capture with edited/feedback controls
    await page.getByTestId("theme-option-light").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await page.waitForTimeout(250);
    await maybeCapture(page, "ux_chat_active_light.png");

    // 7. Delete message inline confirmation (no window.confirm)
    const lastAssistant = page.getByTestId("message-bubble-assistant").nth(1);
    await lastAssistant.getByTestId("assistant-more-actions-button").click();
    await lastAssistant.getByTestId("menu-delete-message").click();
    await expect(lastAssistant.getByTestId("assistant-delete-confirm")).toBeVisible();
    await lastAssistant.getByTestId("assistant-delete-confirm-button").click();
    await expect(page.getByTestId("message-bubble-assistant")).toHaveCount(1);

    // 8. Honest image-attachment rejection & multi-file code/text tray with remove button
    const fileInput = page.getByTestId("knowledge-file-input");
    await fileInput.setInputFiles([
      {
        name: "diagram.png",
        mimeType: "image/png",
        buffer: Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
      },
    ]);
    await expect(page.getByTestId("composer-attachment-error")).toContainText(
      "Image vision/OCR is not enabled on this backend"
    );

    await fileInput.setInputFiles([
      {
        name: "helper.py",
        mimeType: "text/x-python",
        buffer: Buffer.from("def eligibility(pct: int) -> str:\n    return 'eligible' if pct >= 75 else 'ineligible'\n"),
      },
      {
        name: "notes.txt",
        mimeType: "text/plain",
        buffer: Buffer.from("University policy requires 75 percent attendance for final examinations."),
      },
    ]);
    await expect(page.getByTestId("composer-attachment-chip")).toHaveCount(2, {
      timeout: 20_000,
    });
    await maybeCapture(page, "ux_composer_attachments_light.png");

    // Remove first attachment chip cleanly before sending
    await page.getByTestId("remove-attachment-button").first().click();
    await expect(page.getByTestId("composer-attachment-chip")).toHaveCount(1);

    // 9. Keyboard shortcuts: Ctrl+Shift+O starts New Chat, Escape dismisses reply, / focuses input
    await page.getByTestId("message-bubble-assistant").first().getByTestId("assistant-reply-button").click();
    await expect(page.getByTestId("composer-reply-banner")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("composer-reply-banner")).toBeHidden();

    // Blur input then press "/" to focus composer
    await page.getByRole("heading", { level: 1 }).click();
    await page.keyboard.press("/");
    await expect(input).toBeFocused();

    // Mobile check (390x844) in Dark mode
    await page.getByTestId("theme-option-dark").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(250);
    const mobileOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > document.documentElement.clientWidth
    );
    expect(mobileOverflow).toBe(false);
    await maybeCapture(page, "ux_mobile_interactions_dark.png");

    // Desktop Ctrl+Shift+O shortcut resets cleanly to Welcome screen
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.keyboard.press("Control+Shift+O");
    await expect(page.getByTestId("chat-welcome-screen")).toBeVisible();

    expect(pageErrors).toEqual([]);
    expect(consoleErrors).toEqual([]);
  });
});
