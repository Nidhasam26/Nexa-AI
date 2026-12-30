import { expect, test } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const suffix = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  return `${prefix}_${suffix}@example.com`;
}

test.describe("Phase 2.4 Chat Workspace & Streaming Integration", () => {
  test("registers, verifies secure cookies & zero browser storage, refreshes across reload, streams turns, manages conversations, and logs out", async ({
    page,
    context,
  }) => {
    const email = uniqueEmail("phase24_e2e");
    const password = "Phase24-Strong-Password-2026!";

    await page.goto("/chat");
    await expect(
      page.getByRole("heading", { name: "Conversational Workspace" })
    ).toBeVisible();

    // Switch to registration tab and create account.
    await page.getByRole("tab", { name: "Create account" }).click();
    await page.getByLabel("Display name").fill("Phase 24 Tester");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password").fill(password);
    await page.getByRole("button", { name: "Create account" }).click();

    // Workspace loads with honest server-managed model indicator before first turn.
    await expect(
      page.getByRole("heading", {
        name: "Query your knowledge base, rules, or documents.",
      })
    ).toBeVisible();
    // Header stays uncluttered without model/token technical pills on default view.
    await expect(page.getByTestId("model-indicator")).toHaveCount(0);

    // Security check: zero tokens persisted in localStorage or sessionStorage.
    const storageDump = await page.evaluate(() => ({
      localKeys: Object.keys(window.localStorage),
      sessionKeys: Object.keys(window.sessionStorage),
      documentCookie: document.cookie,
    }));
    expect(storageDump.localKeys).toEqual([]);
    expect(storageDump.sessionKeys).toEqual([]);
    expect(storageDump.documentCookie).toContain("nexa_csrf_token=");
    expect(storageDump.documentCookie).not.toContain("nexa_refresh_token=");

    // Cookie attributes check: HttpOnly refresh token on /api/v1/auth, readable CSRF on /.
    const cookies = await context.cookies();
    const refreshCookie = cookies.find((c) => c.name === "nexa_refresh_token");
    const csrfCookie = cookies.find((c) => c.name === "nexa_csrf_token");
    expect(refreshCookie).toBeTruthy();
    expect(refreshCookie?.httpOnly).toBe(true);
    expect(refreshCookie?.path).toBe("/api/v1/auth");
    expect(csrfCookie).toBeTruthy();
    expect(csrfCookie?.httpOnly).toBe(false);
    expect(csrfCookie?.path).toBe("/");

    // Reload page -> verifies silent single-flight POST /api/v1/auth/refresh via proxy.
    const refreshResponsePromise = page.waitForResponse(
      (res) =>
        res.url().includes("/api/v1/auth/refresh") &&
        res.request().method() === "POST"
    );
    await page.reload();
    const refreshResponse = await refreshResponsePromise;
    expect(refreshResponse.status()).toBe(200);
    await expect(
      page.getByRole("heading", {
        name: "Query your knowledge base, rules, or documents.",
      })
    ).toBeVisible();

    // Send a prompt -> live SSE streaming through Next.js proxy to mock backend + PostgreSQL.
    const prompt = "Verify live Phase 2.4 SSE streaming";
    await page.getByLabel("Message Nexa-AI").fill(prompt);
    await page.getByRole("button", { name: "Send message" }).click();

    await expect(page.getByTestId("message-bubble-user").last()).toContainText(
      prompt
    );
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText(`[mock:nexa-mock-v1:turn=1] ${prompt}`, { timeout: 15_000 });
    await expect(page.getByTestId("model-indicator")).toHaveCount(0);

    // Reload and verify persisted conversation + messages survive cleanly.
    await page.reload();
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText(`[mock:nexa-mock-v1:turn=1] ${prompt}`, { timeout: 15_000 });
    await expect(page.getByTestId("model-indicator")).toHaveCount(0);

    // Rename conversation inline from header.
    await page.getByRole("button", { name: "Rename conversation" }).click();
    await page.getByLabel("Conversation title").fill("Renamed Phase 2.4 Chat");
    await page.getByRole("button", { name: "Save" }).click();
    await expect(
      page.getByRole("heading", { name: "Renamed Phase 2.4 Chat" })
    ).toBeVisible();

    // Archive conversation -> read-only banner + unarchive restores composer.
    await page
      .getByRole("button", { name: "Archive Renamed Phase 2.4 Chat" })
      .click();
    await expect(
      page.getByRole("button", { name: "Archive Renamed Phase 2.4 Chat" })
    ).toBeHidden();
    await page.getByRole("tab", { name: "Archived" }).click();
    await expect(
      page.getByRole("heading", { name: "Renamed Phase 2.4 Chat" })
    ).toBeVisible();
    await expect(
      page.getByText(/This conversation is archived and read-only/i)
    ).toBeVisible();
    await page.getByRole("button", { name: "Unarchive conversation" }).click();
    await expect(page.getByLabel("Message Nexa-AI")).toBeVisible();

    // Create a second conversation via New chat and delete it cleanly.
    await page.getByRole("button", { name: "New chat" }).click();
    await page.getByLabel("Message Nexa-AI").fill("Temporary second chat");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText("Temporary second chat", { timeout: 15_000 });

    await page
      .getByRole("button", { name: "Delete Temporary second chat" })
      .click();
    await page
      .getByRole("list", { name: "Conversations" })
      .getByRole("button", { name: "Delete", exact: true })
      .click();
    await expect(
      page.getByRole("button", { name: "Temporary second chat", exact: true })
    ).toHaveCount(0);

    // Sign out -> redirects to /login and requires auth on /chat.
    await page.getByRole("button", { name: /Phase 24 Tester/i }).click();
    await page.getByRole("menuitem", { name: "Sign out", exact: true }).click();
    await expect(page).toHaveURL(/\/login$/);

    await page.goto("/chat");
    await expect(
      page.getByRole("heading", { name: "Sign in to Nexa-AI" })
    ).toBeVisible();
  });

  test("cancels an active streaming turn cleanly and preserves user message on turn.error", async ({
    page,
  }) => {
    const email = uniqueEmail("phase24_cancel");
    const password = "Phase24-Cancel-Password-2026!";

    await page.goto("/login");
    await page.getByRole("tab", { name: "Create account" }).click();
    await page.getByLabel("Display name").fill("Cancel Tester");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password").fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/);

    // Start with a real persisted turn so a live PostgreSQL conversation exists.
    await page.getByLabel("Message Nexa-AI").fill("Initial baseline turn");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText("Initial baseline turn");

    // Verify Stop button invokes /turns/cancel and handles turn.cancelled without persisting partial text.
    let cancelCalled = false;
    let resolveCancel!: () => void;
    const cancelSignal = new Promise<void>((resolve) => {
      resolveCancel = resolve;
    });

    await page.route("**/api/v1/conversations/*/turns/cancel", async (route) => {
      cancelCalled = true;
      resolveCancel();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "cancellation_requested",
          conversation_id: "mock-conv",
          turn_id: "turn-cancel-1",
        }),
      });
    });

    await page.route("**/api/v1/conversations/*/turns/stream", async (route) => {
      const started = JSON.stringify({
        turn_id: "turn-cancel-1",
        conversation_id: "mock-conv",
        user_message: {
          id: "u-cancel-1",
          conversation_id: "mock-conv",
          sender_user_id: "user-1",
          role: "user",
          content: "Stream to cancel",
          sequence_number: 3,
          metadata: {},
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        },
        provider: "mock",
        model: "nexa-mock-v1",
        request_id: "req-cancel-1",
      });
      const delta = JSON.stringify({
        turn_id: "turn-cancel-1",
        conversation_id: "mock-conv",
        index: 0,
        delta: "Partial unsaved draft...",
      });
      const cancelled = JSON.stringify({
        turn_id: "turn-cancel-1",
        conversation_id: "mock-conv",
        user_message_id: "u-cancel-1",
        reason: "user_cancelled",
        request_id: "req-cancel-1",
      });

      // Hold the stream open until the Stop button triggers /turns/cancel.
      await cancelSignal;
      await route.fulfill({
        status: 200,
        headers: {
          "Content-Type": "text/event-stream; charset=utf-8",
          "Cache-Control": "no-cache, no-store, no-transform",
        },
        body: [
          `event: turn.started\ndata: ${started}\n\n`,
          `event: message.delta\ndata: ${delta}\n\n`,
          `event: turn.cancelled\ndata: ${cancelled}\n\n`,
        ].join(""),
      });
    });

    await page.getByLabel("Message Nexa-AI").fill("Stream to cancel");
    await page.getByRole("button", { name: "Send message" }).click();

    await expect(
      page.getByRole("button", { name: "Stop generation" })
    ).toBeVisible();
    await page.getByRole("button", { name: "Stop generation" }).click();

    await expect(page.getByTestId("turn-cancelled-banner")).toBeVisible();
    expect(cancelCalled).toBe(true);
    await expect(page.getByTestId("message-bubble-user").last()).toContainText(
      "Stream to cancel"
    );
    await expect(page.getByText("Partial unsaved draft...")).not.toBeVisible();

    // Verify turn.error banner preserves user message and shows request_id.
    await page.unroute("**/api/v1/conversations/*/turns/stream");
    await page.route("**/api/v1/conversations/*/turns/stream", async (route) => {
      const started = JSON.stringify({
        turn_id: "turn-err-1",
        conversation_id: "mock-conv",
        user_message: {
          id: "u-err-1",
          conversation_id: "mock-conv",
          sender_user_id: "user-1",
          role: "user",
          content: "Trigger provider error",
          sequence_number: 4,
          metadata: {},
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        },
        provider: "mock",
        model: "nexa-mock-v1",
        request_id: "req-err-42",
      });
      const turnErr = JSON.stringify({
        turn_id: "turn-err-1",
        conversation_id: "mock-conv",
        code: "inference_timeout",
        message: "AI inference provider timed out.",
        retryable: true,
        user_message_id: "u-err-1",
        details: { provider: "mock" },
        request_id: "req-err-42",
      });
      await route.fulfill({
        status: 200,
        headers: {
          "Content-Type": "text/event-stream; charset=utf-8",
        },
        body: [
          `event: turn.started\ndata: ${started}\n\n`,
          `event: turn.error\ndata: ${turnErr}\n\n`,
        ].join(""),
      });
    });

    await page.getByLabel("Message Nexa-AI").fill("Trigger provider error");
    await page.getByRole("button", { name: "Send message" }).click();

    await expect(page.getByTestId("turn-error-banner")).toContainText(
      "AI inference provider timed out."
    );
    await expect(page.getByTestId("turn-error-banner")).toContainText(
      "req-err-42"
    );
    await expect(page.getByTestId("message-bubble-user").last()).toContainText(
      "Trigger provider error"
    );
    expect(typeof cancelCalled).toBe("boolean");
  });

  test("renders responsive mobile workspace without horizontal overflow", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const email = uniqueEmail("phase24_mobile");
    const password = "Phase24-Mobile-Password-2026!";

    await page.goto("/chat");
    await page.getByRole("tab", { name: "Create account" }).click();
    await page.getByLabel("Display name").fill("Mobile User");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password").fill(password);
    await page.getByRole("button", { name: "Create account" }).click();

    await expect(
      page.getByRole("button", { name: "Open conversations" })
    ).toBeVisible();

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth
    );
    expect(overflow).toBe(false);

    // Open mobile sidebar drawer and start a new chat.
    await page.getByRole("button", { name: "Open conversations" }).click();
    await expect(
      page.getByRole("dialog", { name: "Conversation history" })
    ).toBeVisible();
    await page.getByRole("button", { name: "Close conversations" }).click();
    await expect(
      page.getByRole("dialog", { name: "Conversation history" })
    ).not.toBeVisible();
  });

  test("M1-M4 regressions: conversation switch race, notice survival on sync, proxy 413 guard, and mutation error handling", async ({
    page,
    request,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    // --- M3: Live Next.js proxy 413 body-size guard vs normal request ---
    const normalResp = await request.post("/api/v1/auth/login", {
      headers: { "Content-Type": "application/json" },
      data: JSON.stringify({
        email: "nobody@example.com",
        password: "not-a-valid-password",
      }),
    });
    expect(normalResp.status()).toBe(401);

    const oversizedBody = JSON.stringify({
      email: "oversized@example.com",
      password: "x".repeat(1_050_000),
    });
    const tooLargeResp = await request.post("/api/v1/auth/login", {
      headers: { "Content-Type": "application/json" },
      data: oversizedBody,
    });
    expect(tooLargeResp.status()).toBe(413);
    const tooLargeJson = (await tooLargeResp.json()) as {
      error?: { code?: string; message?: string };
    };
    expect(tooLargeJson.error?.code).toBe("payload_too_large");
    expect(JSON.stringify(tooLargeJson)).not.toContain("18000");

    // Register user and create Conversation A and Conversation B on live PostgreSQL.
    const email = uniqueEmail("phase24_m1m4");
    const password = "Phase24-Regressions-2026!";

    await page.goto("/login");
    await page.getByRole("tab", { name: "Create account" }).click();
    await page.getByLabel("Display name").fill("Regression Tester");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password").fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/);

    // Conversation A
    await page.getByLabel("Message Nexa-AI").fill("Alpha baseline prompt");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText("Alpha baseline prompt", { timeout: 15_000 });

    // Conversation B
    await page.getByRole("button", { name: "New chat" }).click();
    await page.getByLabel("Message Nexa-AI").fill("Beta baseline prompt");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText("Beta baseline prompt", { timeout: 15_000 });

    // --- M1: Switch Conversation A -> Conversation B while A is actively streaming AFTER turn.started ---
    await page
      .getByRole("button", { name: "Alpha baseline prompt", exact: true })
      .click();
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText("Alpha baseline prompt");

    // Emit turn.started + partial delta over a live ReadableStream and hold open until aborted,
    // reproducing the exact post-turn.started Conversation A -> Conversation B abort race.
    await page.evaluate(() => {
      const originalFetch = window.fetch.bind(window);
      let intercepted = false;
      window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (!intercepted && url.includes("/turns/stream")) {
          intercepted = true;
          window.fetch = originalFetch;
          const encoder = new TextEncoder();
          const started = JSON.stringify({
            turn_id: "turn-m1-race",
            conversation_id: "conv-a",
            user_message: {
              id: "u-m1-race",
              conversation_id: "conv-a",
              sender_user_id: "u1",
              role: "user",
              content: "Alpha interrupted turn",
              sequence_number: 3,
              metadata: {},
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
            },
            provider: "mock",
            model: "nexa-mock-v1",
            request_id: "req-m1-race",
          });
          const delta = JSON.stringify({
            turn_id: "turn-m1-race",
            conversation_id: "conv-a",
            index: 0,
            delta: "Alpha streaming chunk...",
          });
          const stream = new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(
                encoder.encode(
                  `event: turn.started\ndata: ${started}\n\nevent: message.delta\ndata: ${delta}\n\n`
                )
              );
              init?.signal?.addEventListener("abort", () => {
                controller.error(new DOMException("Aborted", "AbortError"));
              });
            },
          });
          return Promise.resolve(
            new Response(stream, {
              status: 200,
              headers: { "Content-Type": "text/event-stream; charset=utf-8" },
            })
          );
        }
        return originalFetch(input, init);
      };
    });

    await page.getByLabel("Message Nexa-AI").fill("Alpha interrupted turn");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(
      page.getByTestId("streaming-assistant-bubble")
    ).toContainText("Alpha streaming chunk...");

    // Switch immediately to Conversation B while A's stream is live post-turn.started.
    await page
      .getByRole("button", { name: "Beta baseline prompt", exact: true })
      .click();

    // Wait briefly for A's async AbortError handler to finish and assert zero leakage into B.
    await page.waitForTimeout(300);
    await expect(
      page.getByRole("heading", { name: "Beta baseline prompt" })
    ).toBeVisible();
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText("Beta baseline prompt");
    await expect(page.getByText("Alpha interrupted turn")).not.toBeVisible();
    await expect(page.getByText("Alpha streaming chunk...")).not.toBeVisible();
    await expect(page.getByTestId("turn-cancelled-banner")).not.toBeVisible();
    await expect(page.getByTestId("turn-error-banner")).not.toBeVisible();

    // --- M2: Notices survive silent message reconciliation on interrupted & fallback-aborted streams ---
    // Case 2a: Interrupted stream (no terminal event) -> turnError survives GET /messages sync.
    await page.route("**/api/v1/conversations/*/turns/stream", async (route) => {
      const started = JSON.stringify({
        turn_id: "turn-m2-drop",
        conversation_id: "conv-b",
        user_message: {
          id: "u-m2-drop",
          conversation_id: "conv-b",
          sender_user_id: "u1",
          role: "user",
          content: "Prompt with sudden drop",
          sequence_number: 3,
          metadata: {},
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        },
        provider: "mock",
        model: "nexa-mock-v1",
        request_id: "req-m2-drop",
      });
      await route.fulfill({
        status: 200,
        headers: { "Content-Type": "text/event-stream; charset=utf-8" },
        body: `event: turn.started\ndata: ${started}\n\n`,
      });
    });

    const syncAfterDrop = page.waitForResponse(
      (res) =>
        res.url().includes("/messages") && res.request().method() === "GET"
    );
    await page.getByLabel("Message Nexa-AI").fill("Prompt with sudden drop");
    await page.getByRole("button", { name: "Send message" }).click();
    await syncAfterDrop;

    await expect(page.getByTestId("turn-error-banner")).toBeVisible();
    await expect(page.getByTestId("turn-error-banner")).toContainText(
      /Connection closed before the response finished/i
    );

    // Case 2b: Post-turn.started Stop fallback abort -> cancelledNotice survives silent GET /messages sync.
    await page.unroute("**/api/v1/conversations/*/turns/stream");
    await page.route("**/api/v1/conversations/*/turns/cancel", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "cancellation_requested",
          conversation_id: "conv-b",
          turn_id: "turn-m2-hang",
        }),
      });
    });
    await page.evaluate(() => {
      const originalFetch = window.fetch.bind(window);
      let intercepted = false;
      window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (!intercepted && url.includes("/turns/stream")) {
          intercepted = true;
          window.fetch = originalFetch;
          const encoder = new TextEncoder();
          const started = JSON.stringify({
            turn_id: "turn-m2-hang",
            conversation_id: "conv-b",
            user_message: {
              id: "u-m2-hang",
              conversation_id: "conv-b",
              sender_user_id: "u1",
              role: "user",
              content: "Prompt with stop fallback",
              sequence_number: 4,
              metadata: {},
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
            },
            provider: "mock",
            model: "nexa-mock-v1",
            request_id: "req-m2-hang",
          });
          const stream = new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(
                encoder.encode(`event: turn.started\ndata: ${started}\n\n`)
              );
              init?.signal?.addEventListener("abort", () => {
                controller.error(new DOMException("Aborted", "AbortError"));
              });
            },
          });
          return Promise.resolve(
            new Response(stream, {
              status: 200,
              headers: { "Content-Type": "text/event-stream; charset=utf-8" },
            })
          );
        }
        return originalFetch(input, init);
      };
    });

    const syncAfterAbort = page.waitForResponse(
      (res) =>
        res.url().includes("/messages") && res.request().method() === "GET"
    );
    await page.getByLabel("Message Nexa-AI").fill("Prompt with stop fallback");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(
      page.getByRole("button", { name: "Stop generation" })
    ).toBeVisible();
    await page.getByRole("button", { name: "Stop generation" }).click();
    await syncAfterAbort;

    await expect(page.getByTestId("turn-cancelled-banner")).toBeVisible();
    await expect(page.getByTestId("turn-cancelled-banner")).toContainText(
      /Generation stopped\. Syncing conversation with server state\./i
    );

    await page.unroute("**/api/v1/conversations/*/turns/cancel");

    // --- M4: Conversation mutation failures (API 503 + network failure) ---
    await page.route("**/api/v1/conversations/*", async (route) => {
      const method = route.request().method();
      if (method === "PATCH") {
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({
            error: {
              code: "service_unavailable",
              message: "Database is temporarily unavailable for rename.",
              details: {},
            },
            request_id: "req-rename-503",
          }),
        });
        return;
      }
      if (method === "DELETE") {
        await route.abort("failed");
        return;
      }
      await route.continue();
    });

    // API 503 on header rename -> shows error banner, keeps original title, resets busy state.
    await page.getByRole("button", { name: "Rename conversation" }).click();
    await page.getByLabel("Conversation title").fill("Should Not Save");
    await page.getByRole("button", { name: "Save" }).click();
    await expect(page.getByTestId("conversation-mutation-error")).toContainText(
      "Database is temporarily unavailable for rename."
    );
    await expect(page.getByRole("button", { name: "Save" })).toBeEnabled();
    await page.getByRole("button", { name: "Cancel" }).click();
    await expect(
      page.getByRole("heading", { name: "Beta baseline prompt" })
    ).toBeVisible();

    // Dismiss mutation error banner.
    await page
      .getByTestId("conversation-mutation-error")
      .getByRole("button", { name: "Dismiss" })
      .click();
    await expect(
      page.getByTestId("conversation-mutation-error")
    ).not.toBeVisible();

    // Network failure on sidebar delete -> shows error banner and preserves conversation in list.
    await page
      .getByRole("button", { name: "Delete Beta baseline prompt" })
      .click();
    await page
      .getByRole("list", { name: "Conversations" })
      .getByRole("button", { name: "Delete", exact: true })
      .click();
    await expect(page.getByTestId("conversation-mutation-error")).toContainText(
      /Unable to delete conversation/i
    );
    await expect(
      page.getByRole("button", { name: "Beta baseline prompt", exact: true })
    ).toBeVisible();

    await page.unroute("**/api/v1/conversations/*");
    expect(pageErrors).toEqual([]);
  });

  test("Phase 2.5a production security: CSP without unsafe-eval, zero CSP violations, no plain-HTTP HSTS, proxy allowlist & method guards", async ({
    page,
    request,
  }) => {
    const cspViolations: string[] = [];
    const cspConsoleErrors: string[] = [];

    await page.addInitScript(() => {
      window.addEventListener("securitypolicyviolation", (event) => {
        const list =
          (window as unknown as { __nexaCspViolations?: string[] })
            .__nexaCspViolations ?? [];
        list.push(
          `${event.effectiveDirective}:${event.blockedURI || "inline"}`
        );
        (window as unknown as { __nexaCspViolations?: string[] })
          .__nexaCspViolations = list;
      });
    });

    page.on("console", (msg) => {
      if (
        msg.type() === "error" &&
        /content security policy|csp/i.test(msg.text())
      ) {
        cspConsoleErrors.push(msg.text());
      }
    });

    // 1. Verify strict per-request nonce CSP (no 'unsafe-eval', no script 'unsafe-inline') and absent HSTS over plain HTTP.
    const seenNonces = new Set<string>();
    for (const routePath of ["/", "/login", "/chat", "/admin"]) {
      const resp = await page.goto(routePath, { waitUntil: "domcontentloaded" });
      expect(resp).not.toBeNull();
      const headers = resp!.headers();
      const csp = headers["content-security-policy"] ?? "";
      expect(csp).toContain("default-src 'self'");
      expect(csp).toContain("object-src 'none'");
      expect(csp).toContain("frame-ancestors 'none'");
      expect(csp).not.toContain("'unsafe-eval'");
      const scriptSrc = csp
        .split(";")
        .map((part) => part.trim())
        .find((part) => part.startsWith("script-src"));
      expect(scriptSrc).toBeDefined();
      expect(scriptSrc!).not.toContain("'unsafe-inline'");
      expect(scriptSrc!).toContain("'strict-dynamic'");
      const nonceMatch = scriptSrc!.match(/'nonce-([A-Za-z0-9+/=]+)'/);
      expect(nonceMatch).not.toBeNull();
      seenNonces.add(nonceMatch![1]);
      expect(headers["strict-transport-security"]).toBeUndefined();

      const pageViolations = await page.evaluate(
        () =>
          (window as unknown as { __nexaCspViolations?: string[] })
            .__nexaCspViolations ?? []
      );
      cspViolations.push(...pageViolations);
    }
    expect(seenNonces.size).toBe(4);

    // 2. Verify live registration + SSE streaming run cleanly under production CSP.
    const email = uniqueEmail("phase25a_sec");
    const password = "Phase25a-Security-2026!";
    await page.goto("/login");
    await page.getByRole("tab", { name: "Create account" }).click();
    await page.getByLabel("Display name").fill("Phase 2.5a Auditor");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password").fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/);

    await page.getByLabel("Message Nexa-AI").fill("Verify production CSP streaming");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText("Verify production CSP streaming");

    const finalViolations = await page.evaluate(
      () =>
        (window as unknown as { __nexaCspViolations?: string[] })
          .__nexaCspViolations ?? []
    );
    cspViolations.push(...finalViolations);
    expect(cspViolations).toEqual([]);
    expect(cspConsoleErrors).toEqual([]);

    // 3. Verify proxy namespace allowlist (404), removed PUT method (405), and X-Request-ID echo.
    const unknownResp = await request.get("/api/v1/unknown/resource");
    expect(unknownResp.status()).toBe(404);
    expect(unknownResp.headers()["x-request-id"]).toBeTruthy();

    const putResp = await request.put("/api/v1/health");
    expect(putResp.status()).toBe(405);

    const healthResp = await request.get("/api/v1/health", {
      headers: { "X-Request-ID": "req-p25a-e2e-check" },
    });
    expect(healthResp.status()).toBe(200);
    expect(healthResp.headers()["x-request-id"]).toBe("req-p25a-e2e-check");
  });

  test("supports collapsible sidebar, conversation search, knowledge file attachment, markdown/code formatting, and regenerate", async ({
    page,
  }) => {
    const email = uniqueEmail("milestone1_ux");
    const password = "Milestone1-Strong-Password-2026!";

    await page.goto("/login");
    await page.getByRole("tab", { name: "Create account" }).click();
    await page.getByLabel("Display name").fill("Milestone1 User");
    await page.getByLabel("Email address").fill(email);
    await page.getByLabel("Password").fill(password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/chat$/);

    // 1. Desktop sidebar collapse & expand
    const sidebar = page.getByRole("complementary", { name: "Conversation history" });
    await expect(sidebar).toBeVisible();
    await page.getByTestId("collapse-sidebar-button").click();
    await expect(sidebar).toBeHidden();
    await page.getByTestId("expand-sidebar-button").click();
    await expect(sidebar).toBeVisible();

    // 2. Attach real Markdown knowledge file in composer -> indexed in PostgreSQL
    await page.getByTestId("knowledge-file-input").setInputFiles({
      name: "q4-operations-brief.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(
        "# Q4 Operations Brief\n\nOperations targets a 99.95% uptime SLA with zero downtime deployments.\n"
      ),
    });
    await expect(page.getByTestId("composer-attachment-chip")).toContainText(
      "q4-operations-brief",
      { timeout: 10_000 }
    );

    // 3. Send prompt referencing attached doc & verify grounding + Markdown code block + Regenerate
    await page
      .getByLabel("Message Nexa-AI")
      .fill("What uptime SLA is in Q4 Operations Brief? Keep format clean:\n```sql\nSELECT 1;\n```");
    await page.getByRole("button", { name: "Send message" }).click();

    const firstAssistant = page.getByTestId("message-bubble-assistant").last();
    await expect(firstAssistant).toContainText("SELECT 1;", { timeout: 15_000 });
    const groundingToggle = firstAssistant.getByTestId(
      "knowledge-grounding-toggle"
    );
    await expect(groundingToggle).toContainText("View reasoning", {
      timeout: 15_000,
    });
    await groundingToggle.click();
    await expect(
      firstAssistant.getByTestId("knowledge-grounding-panel")
    ).toContainText(/source|provenance|retrieval/i, { timeout: 15_000 });

    // Click Regenerate on latest assistant response
    await firstAssistant.getByTestId("regenerate-response-button").click();
    await expect(page.getByTestId("message-bubble-assistant")).toHaveCount(2, {
      timeout: 15_000,
    });

    // 4. Create second conversation and verify sidebar search filters accurately
    await page.getByRole("button", { name: "New chat" }).click();
    await page.getByLabel("Message Nexa-AI").fill("Billing invoice policy overview");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(
      page.getByTestId("message-bubble-assistant").last()
    ).toContainText("Billing invoice policy overview", { timeout: 15_000 });

    const searchInput = page.getByTestId("conversation-search-input");
    await searchInput.fill("Billing");
    const list = page.getByRole("list", { name: "Conversations" });
    await expect(list).toContainText("Billing invoice policy overview");
    await expect(list).not.toContainText("Q4 Operations Brief");
    await page.getByRole("button", { name: "Clear conversation search" }).click();
    await expect(list).toContainText("Q4 Operations Brief");
  });
});
