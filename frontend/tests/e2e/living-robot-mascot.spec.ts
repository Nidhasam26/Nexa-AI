import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const nonce = `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  return `${prefix}_${nonce}@example.com`;
}

async function maybeCapture(
  page: import("@playwright/test").Page,
  fileName: string
): Promise<void> {
  const dir = process.env.NEXA_ROBOT_SCREENSHOT_DIR;
  if (!dir) {
    return;
  }
  fs.mkdirSync(dir, { recursive: true });
  await page.screenshot({ path: path.join(dir, fileName), fullPage: false });
}

test.describe("NEXA-AI Living Robot — Interactive Mascot Experience", () => {
  test("drives all 10 mascot states from real chat & tool states, respects reduced motion, and works on desktop and mobile", async ({
    page,
  }) => {
    test.setTimeout(60_000);
    const pageErrors: string[] = [];
    const unexpectedConsoleErrors: string[] = [];
    let allowFaultInjectedConsole = false;
    page.on("pageerror", (err) => pageErrors.push(err.message));
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        if (allowFaultInjectedConsole && msg.text().includes("502")) {
          return;
        }
        unexpectedConsoleErrors.push(msg.text());
      }
    });

    // Optional test-only SSE delta delay hook so real backend `generating` frames stay observable
    await page.addInitScript(() => {
      const origFetch = window.fetch.bind(window);
      const w = window as unknown as {
        __delayTurnCompletedMs?: number;
      };
      window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const res = await origFetch(input, init);
        const url =
          typeof input === "string"
            ? input
            : input instanceof URL
              ? input.toString()
              : input.url;
        const holdMs = w.__delayTurnCompletedMs ?? 0;
        if (holdMs > 0 && url.includes("/turns/stream") && res.body) {
          w.__delayTurnCompletedMs = 0;
          const reader = res.body.getReader();
          const decoder = new TextDecoder();
          const encoder = new TextEncoder();
          const stream = new ReadableStream<Uint8Array>({
            async start(controller) {
              try {
                while (true) {
                  const { value, done } = await reader.read();
                  if (done) {
                    break;
                  }
                  const text = decoder.decode(value, { stream: true });
                  const idx = text.indexOf("event: turn.completed");
                  if (idx !== -1) {
                    const before = text.slice(0, idx);
                    const after = text.slice(idx);
                    if (before) {
                      controller.enqueue(encoder.encode(before));
                    }
                    await new Promise((r) => setTimeout(r, holdMs));
                    controller.enqueue(encoder.encode(after));
                  } else {
                    controller.enqueue(value);
                  }
                }
                controller.close();
              } catch (err) {
                controller.error(err);
              }
            },
          });
          return new Response(stream, {
            status: res.status,
            statusText: res.statusText,
            headers: res.headers,
          });
        }
        return res;
      };
    });

    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/chat");

    // 1. Register a real user and land on /chat welcome screen
    const email = uniqueEmail("living_robot");
    const password = "LivingRobot-Password-2026!";
    await page.getByRole("tab", { name: "Create account" }).click();
    await page.getByLabel("Display name").fill("Companion Tester");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });

    const welcomeScreen = page.getByTestId("chat-welcome-screen");
    await expect(welcomeScreen).toBeVisible({ timeout: 15_000 });

    // Welcome -> brief greeting state, then settles to idle
    const welcomeMascot = welcomeScreen.getByTestId("nexa-mascot-compact");
    await expect(welcomeMascot).toBeVisible();
    await expect(welcomeMascot).toHaveAttribute("data-mood", /^(welcome|idle)$/);
    await maybeCapture(page, "robot_desktop_idle_welcome.png");

    await expect(welcomeMascot).toHaveAttribute("data-mood", "idle", {
      timeout: 6_000,
    });

    // 2. Typing state -> eyes subtly follow typing activity
    const composer = page.getByLabel("Message Nexa-AI");
    await composer.click();
    await composer.type("What knowledge facts exist in my workspace?", {
      delay: 15,
    });
    await expect(welcomeMascot).toHaveAttribute("data-mood", "typing");
    await composer.blur();
    await expect(welcomeMascot).toHaveAttribute("data-mood", "idle", {
      timeout: 4_000,
    });
    await composer.fill("");

    // 3. Thinking -> Idle on starter prompt turn
    let releaseStream!: () => void;
    const streamGate = new Promise<void>((resolve) => {
      releaseStream = resolve;
    });
    await page.route("**/turns/stream", async (route) => {
      await streamGate;
      await route.continue().catch(() => {});
    });

    await page.getByTestId("starter-prompt-0").click();

    const companionDock = page.getByTestId("nexa-companion-dock");
    const companionMascot = companionDock.getByTestId("nexa-mascot-companion");
    await expect(companionDock).toBeVisible({ timeout: 10_000 });
    await expect(companionMascot).toHaveAttribute("data-mood", "thinking");
    await expect(companionMascot).toHaveAttribute("data-thinking", "true");
    await expect(
      companionDock.getByTestId("nexa-companion-status")
    ).toContainText("Thinking");
    await maybeCapture(page, "robot_desktop_thinking.png");

    releaseStream();
    await page.unroute("**/turns/stream");

    await expect(
      page.getByTestId("message-bubble-assistant").first()
    ).toContainText("What do you know about my knowledge base?", {
      timeout: 15_000,
    });
    await expect(companionMascot).toHaveAttribute("data-mood", "idle", {
      timeout: 6_000,
    });
    await expect(companionMascot).toHaveAttribute("data-floating", "true");

    // 4. Generating -> Success -> Idle using real backend SSE stream with held turn.completed
    await page.evaluate(() => {
      (
        window as unknown as { __delayTurnCompletedMs?: number }
      ).__delayTurnCompletedMs = 900;
    });
    await composer.fill("Verify generating and success mascot transitions");
    await page.getByRole("button", { name: "Send message" }).click();

    await expect(companionMascot).toHaveAttribute("data-mood", "generating", {
      timeout: 10_000,
    });
    await expect(
      companionDock.getByTestId("nexa-companion-status")
    ).toContainText("Generating response");

    await expect(companionMascot).toHaveAttribute("data-mood", "success", {
      timeout: 10_000,
    });
    await expect(
      companionDock.getByTestId("nexa-companion-status")
    ).toContainText("Response complete");

    await expect(companionMascot).toHaveAttribute("data-mood", "idle", {
      timeout: 6_000,
    });

    // 5. Knowledge Retrieval ("retrieving") & Deterministic Reasoning ("reasoning") via real Intelligence & Evidence drawer tools
    await page.getByTestId("toggle-context-panel").click();
    const drawer = page.getByTestId("agent-context-drawer");
    await expect(drawer).toBeVisible();

    const toolSelect = drawer.getByTestId("tool-select");
    await expect(toolSelect).toBeVisible({ timeout: 10_000 });

    // 5a. Knowledge retrieval -> knowledge.retrieve_documents
    let releaseRetrieval!: () => void;
    const retrievalGate = new Promise<void>((resolve) => {
      releaseRetrieval = resolve;
    });
    await page.route("**/api/v1/tools/execute", async (route) => {
      await retrievalGate;
      await route.continue().catch(() => {});
    });

    await toolSelect.selectOption("knowledge.retrieve_documents");
    await drawer.getByTestId("run-tool-button").click();

    await expect(companionMascot).toHaveAttribute("data-mood", "retrieving", {
      timeout: 5_000,
    });
    await expect(
      companionMascot.getByTestId("nexa-mascot-scan-beam")
    ).toBeVisible();
    await expect(
      companionDock.getByTestId("nexa-companion-status")
    ).toContainText("Retrieving knowledge");
    await maybeCapture(page, "robot_desktop_retrieving.png");

    releaseRetrieval();
    await page.unroute("**/api/v1/tools/execute");
    await expect(drawer.getByTestId("tool-execution-output")).toBeVisible({
      timeout: 10_000,
    });
    await expect(companionMascot).toHaveAttribute("data-mood", "idle", {
      timeout: 6_000,
    });

    // 5b. Deterministic reasoning -> knowledge.run_inference
    let releaseReasoning!: () => void;
    const reasoningGate = new Promise<void>((resolve) => {
      releaseReasoning = resolve;
    });
    await page.route("**/api/v1/tools/execute", async (route) => {
      await reasoningGate;
      await route.continue().catch(() => {});
    });

    await toolSelect.selectOption("knowledge.run_inference");
    await drawer.getByTestId("run-tool-button").click();

    await expect(companionMascot).toHaveAttribute("data-mood", "reasoning", {
      timeout: 5_000,
    });
    await expect(
      companionMascot.getByTestId("nexa-mascot-reasoning-circuit")
    ).toBeVisible();
    await expect(
      companionDock.getByTestId("nexa-companion-status")
    ).toContainText("Deterministic inference");
    await maybeCapture(page, "robot_desktop_reasoning.png");

    releaseReasoning();
    await page.unroute("**/api/v1/tools/execute");
    await expect(drawer.getByTestId("tool-execution-output")).toContainText(
      "knowledge.run_inference",
      { timeout: 10_000 }
    );
    await expect(companionMascot).toHaveAttribute("data-mood", "idle", {
      timeout: 6_000,
    });

    // Close drawer before cancellation / error / mobile tests
    await drawer
      .getByRole("button", { name: "Close intelligence and evidence context" })
      .click();

    // 6. Cancellation ("cancelled" -> "idle")
    let releaseCancelledStream!: () => void;
    const cancelGate = new Promise<void>((resolve) => {
      releaseCancelledStream = resolve;
    });
    await page.route("**/turns/cancel", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "cancellation_requested",
          conversation_id: "mock-cancel-conv",
          turn_id: "mock-cancel-turn",
        }),
      });
      setTimeout(() => releaseCancelledStream(), 120);
    });
    await page.route("**/turns/stream", async (route) => {
      const url = route.request().url();
      const convIdMatch = url.match(/conversations\/([^/]+)\/turns\/stream/);
      const convId = convIdMatch ? convIdMatch[1] : "mock-cancel-conv";
      await cancelGate;
      await route.fulfill({
        status: 200,
        headers: {
          "Content-Type": "text/event-stream; charset=utf-8",
          "Cache-Control": "no-cache",
        },
        body:
          `event: turn.cancelled\ndata: ${JSON.stringify({
            turn_id: "mock-cancel-turn",
            conversation_id: convId,
            user_message_id: "mock-user-msg",
            reason: "user_cancelled",
            request_id: "req-cancel-1",
          })}\n\n`,
      });
    });

    await composer.fill("Cancel this generation mid-flight");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(companionMascot).toHaveAttribute("data-mood", "thinking");
    await page.getByRole("button", { name: "Stop generation" }).click();
    await expect(companionMascot).toHaveAttribute("data-mood", "cancelled", {
      timeout: 5_000,
    });
    await expect(page.getByTestId("turn-cancelled-banner")).toBeVisible({
      timeout: 5_000,
    });
    await page.unroute("**/turns/stream");
    await page.unroute("**/turns/cancel");
    await page
      .getByTestId("turn-cancelled-banner")
      .getByRole("button", { name: "Dismiss" })
      .click();
    await expect(companionMascot).toHaveAttribute("data-mood", "idle", {
      timeout: 6_000,
    });

    // 7. Error state ("error" -> dismiss -> "idle")
    allowFaultInjectedConsole = true;
    await page.route("**/turns/stream", async (route) => {
      await route.fulfill({
        status: 502,
        contentType: "application/json",
        body: JSON.stringify({
          error: {
            code: "provider_unavailable",
            message: "Simulated inference provider error for mascot check.",
          },
        }),
      });
    });
    await composer.fill("Trigger error state check");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(page.getByTestId("turn-error-banner")).toBeVisible({
      timeout: 5_000,
    });
    await expect(companionMascot).toHaveAttribute("data-mood", "error");
    allowFaultInjectedConsole = false;
    await page.unroute("**/turns/stream");
    await page
      .getByTestId("turn-error-banner")
      .getByRole("button", { name: "Dismiss" })
      .click();
    await expect(companionMascot).toHaveAttribute("data-mood", "idle");

    // 8. Mobile responsiveness check (390x844 and 320x720)
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(companionDock).toBeVisible();
    await expect(companionMascot).toBeVisible();
    await expect(composer).toBeVisible();
    const mobile390Metrics = await page.evaluate(() => {
      const dock = document.querySelector('[data-testid="nexa-companion-dock"]');
      const input = document.getElementById("nexa-message-input");
      const dockRect = dock?.getBoundingClientRect();
      const inputRect = input?.getBoundingClientRect();
      return {
        overflow: document.documentElement.scrollWidth > window.innerWidth,
        dockVisible: Boolean(dockRect && dockRect.width > 0 && dockRect.height > 0),
        inputVisible: Boolean(
          inputRect &&
            inputRect.bottom <= window.innerHeight &&
            inputRect.right <= window.innerWidth
        ),
      };
    });
    expect(mobile390Metrics.overflow).toBe(false);
    expect(mobile390Metrics.dockVisible).toBe(true);
    expect(mobile390Metrics.inputVisible).toBe(true);
    await maybeCapture(page, "robot_mobile_chat.png");

    await page.setViewportSize({ width: 320, height: 720 });
    const mobile320Overflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth
    );
    expect(mobile320Overflow).toBe(false);

    // 9. Reduced-motion mode verification on desktop (including during typing pose)
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    await composer.click();
    await composer.type("Check reduced motion suppresses pose transforms", {
      delay: 10,
    });
    await expect(companionMascot).toHaveAttribute("data-mood", "typing");
    const reducedStyle = await companionMascot.evaluate((el) => {
      const s = window.getComputedStyle(el);
      const innerGroups = Array.from(el.querySelectorAll("g")).map(
        (g) => window.getComputedStyle(g).transform
      );
      return {
        animationName: s.animationName,
        transitionDuration: s.transitionDuration,
        innerTransforms: innerGroups,
      };
    });
    expect(reducedStyle.animationName).toBe("none");
    expect(reducedStyle.transitionDuration).toBe("0s");
    expect(
      reducedStyle.innerTransforms.every((t) => t === "none" || t === "")
    ).toBe(true);
    await composer.blur();
    await composer.fill("");
    await maybeCapture(page, "robot_reduced_motion.png");
    await page.emulateMedia({ reducedMotion: "no-preference" });

    expect(pageErrors).toEqual([]);
    expect(unexpectedConsoleErrors).toEqual([]);
  });
});
