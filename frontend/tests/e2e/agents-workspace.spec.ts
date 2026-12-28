import {
  expect,
  test,
  type APIRequestContext,
  type Page,
} from "@playwright/test";

async function loginForApiToken(
  request: APIRequestContext,
  email: string,
  password: string
): Promise<string> {
  const loginResp = await request.post("/api/v1/auth/login", {
    data: { email, password },
  });
  expect(loginResp.status()).toBe(200);
  const json = (await loginResp.json()) as { access_token: string };
  return json.access_token;
}

async function cleanupUserResources(
  request: APIRequestContext,
  email: string,
  password: string
): Promise<void> {
  try {
    const token = await loginForApiToken(request, email, password);
    const headers = { Authorization: `Bearer ${token}` };

    for (const status of ["active", "archived"] as const) {
      const convResp = await request.get(
        `/api/v1/conversations?status=${status}&limit=200`,
        { headers }
      );
      if (convResp.ok()) {
        const convPage = (await convResp.json()) as {
          items: Array<{ id: string }>;
        };
        for (const conv of convPage.items) {
          await request.delete(`/api/v1/conversations/${conv.id}`, { headers });
        }
      }
    }

    const agentsResp = await request.get(
      "/api/v1/agents?scope=user&limit=200",
      { headers }
    );
    if (agentsResp.ok()) {
      const agentsPage = (await agentsResp.json()) as {
        items: Array<{ id: string }>;
      };
      for (const agent of agentsPage.items) {
        await request.delete(`/api/v1/agents/${agent.id}`, { headers });
      }
    }
  } catch {
    // Ignore cleanup errors if user registration never completed.
  }
}

function uniqueEmail(prefix: string): string {
  const suffix = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  return `${prefix}_${suffix}@example.com`;
}

async function registerWorkspaceUser(
  page: Page,
  displayName: string,
  email: string,
  password: string
): Promise<void> {
  await page.goto("/chat");
  await expect(
    page.getByRole("heading", { name: "Conversational Workspace" })
  ).toBeVisible();

  await page.getByRole("tab", { name: "Create account" }).click();
  await page.getByLabel("Display name").fill(displayName);
  await page.getByLabel("Email address").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Create account" }).click();

  await expect(
    page.getByRole("heading", {
      name: "Query your knowledge base, rules, or documents.",
    })
  ).toBeVisible({ timeout: 15_000 });
}

test.describe("Unified Assistant Workspace, Isolation, Accessibility & Mobile E2E", () => {
  test("creates unified conversations without agent selectors, routes intents automatically, and persists across reload", async ({
    page,
    request,
  }) => {
    const email = uniqueEmail("unified_conv");
    const password = "Unified-Strong-Password-2026!";

    try {
      await registerWorkspaceUser(page, "Unified Conv Tester", email, password);

      // No agent selection dropdown or manage agents button in unified /chat
      await expect(page.getByTestId("new-chat-agent-selector")).toHaveCount(0);
      await expect(
        page.getByRole("button", { name: "Manage Agents" })
      ).toHaveCount(0);
      await expect(
        page.getByTestId("header-unified-capability-pill")
      ).toBeVisible();

      const createReqPromise = page.waitForRequest(
        (req) =>
          req.url().endsWith("/api/v1/conversations") && req.method() === "POST"
      );
      const prompt = "Hello!";
      await page.getByLabel("Message Nexa-AI").fill(prompt);
      await page.getByRole("button", { name: "Send message" }).click();

      const createReq = await createReqPromise;
      const createPayload = createReq.postDataJSON() as Record<string, unknown>;
      expect(createPayload.agent_id).toBeUndefined();
      expect(
        (createPayload.metadata as Record<string, unknown> | undefined)
          ?.unified_assistant
      ).toBe(true);

      const assistantBubble = page
        .getByTestId("message-bubble-assistant")
        .last();
      await expect(assistantBubble).toBeVisible({ timeout: 15_000 });
      await expect(
        assistantBubble.getByTestId("message-intent-badge")
      ).toContainText("Direct Conversation");

      await page.reload();
      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toBeVisible({ timeout: 15_000 });
      await expect(
        page
          .getByTestId("message-bubble-assistant")
          .last()
          .getByTestId("message-intent-badge")
      ).toContainText("Direct Conversation");
    } finally {
      await cleanupUserResources(request, email, password);
    }
  });

  test("enforces two-user isolation across UI and backend APIs and clears state on same-tab account switch", async ({
    browser,
    page,
    request,
  }) => {
    const emailA = uniqueEmail("iso_unified_a");
    const emailB = uniqueEmail("iso_unified_b");
    const password = "Iso-Unified-Password-2026!";

    try {
      await registerWorkspaceUser(page, "User Alpha", emailA, password);
      await page.getByLabel("Message Nexa-AI").fill("Alpha private message");
      await page.getByRole("button", { name: "Send message" }).click();
      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toBeVisible({ timeout: 15_000 });

      const tokenA = await loginForApiToken(request, emailA, password);
      const alphaConvResp = await request.get(
        "/api/v1/conversations?status=active&limit=20",
        { headers: { Authorization: `Bearer ${tokenA}` } }
      );
      expect(alphaConvResp.status()).toBe(200);
      const alphaConvId = (
        (await alphaConvResp.json()) as { items: Array<{ id: string }> }
      ).items[0]!.id;

      // User B in separate context cannot see or fetch Alpha's conversation
      const ctxB = await browser.newContext();
      const pageB = await ctxB.newPage();
      try {
        await registerWorkspaceUser(pageB, "User Beta", emailB, password);
        await expect(
          pageB.getByRole("complementary", { name: "Conversation history" })
        ).not.toContainText("Alpha private message");

        const tokenB = await loginForApiToken(request, emailB, password);
        const crossConv = await request.get(
          `/api/v1/conversations/${alphaConvId}`,
          { headers: { Authorization: `Bearer ${tokenB}` } }
        );
        expect([403, 404]).toContain(crossConv.status());
      } finally {
        await ctxB.close();
      }

      // Same-tab logout and switch to Beta clears Alpha's sidebar immediately
      await page.getByRole("button", { name: /User Alpha/i }).click();
      await page.getByRole("menuitem", { name: "Sign out", exact: true }).click();
      await expect(page).toHaveURL(/\/login$/, { timeout: 10_000 });
      await expect(
        page.getByRole("heading", { name: "Sign in to Nexa-AI" })
      ).toBeVisible({ timeout: 10_000 });

      await page.getByLabel("Email address").fill(emailB);
      await page.getByLabel("Password").fill(password);
      await page.getByRole("button", { name: "Sign in" }).click();
      await expect(page).toHaveURL(/\/chat$/, { timeout: 15_000 });
      await expect(
        page.getByRole("heading", {
          name: "Query your knowledge base, rules, or documents.",
        })
      ).toBeVisible({ timeout: 15_000 });
      await expect(
        page.getByRole("complementary", { name: "Conversation history" })
      ).not.toContainText("Alpha private message");
    } finally {
      await cleanupUserResources(request, emailA, password);
      await cleanupUserResources(request, emailB, password);
    }
  });

  test("preserves legacy /agents page CRUD accessibility and keyboard composer controls", async ({
    page,
    request,
  }) => {
    const email = uniqueEmail("legacy_agents_a11y");
    const password = "Legacy-A11y-Password-2026!";

    try {
      await registerWorkspaceUser(page, "A11y Tester", email, password);

      // Keyboard composer Shift+Enter adds newline without sending; Enter submits
      const composer = page.getByLabel("Message Nexa-AI");
      await composer.focus();
      await composer.type("Line one");
      await composer.press("Shift+Enter");
      await composer.type("Line two");
      await expect(composer).toHaveValue("Line one\nLine two");
      await composer.press("Enter");
      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toBeVisible({ timeout: 15_000 });

      // Legacy /agents route remains directly functional when visited
      await page.goto("/agents");
      await page.getByRole("button", { name: "New Private Agent" }).click();
      await page.getByLabel("Slug").fill("kb-legacy-check");
      await page.getByLabel("Name").fill("KB Legacy Check");
      await page.getByRole("button", { name: "Create Agent" }).click();
      await expect(
        page.getByTestId("private-agent-item-kb-legacy-check")
      ).toBeVisible({ timeout: 10_000 });
    } finally {
      await cleanupUserResources(request, email, password);
    }
  });

  test("maintains layout and drawer bounds across desktop, tablet, and mobile viewports", async ({
    page,
    request,
  }) => {
    const email = uniqueEmail("resp_viewports");
    const password = "Resp-Viewports-Password-2026!";

    try {
      await registerWorkspaceUser(page, "Viewport Tester", email, password);

      for (const viewport of [
        { width: 1440, height: 900 },
        { width: 1024, height: 768 },
        { width: 768, height: 900 },
        { width: 390, height: 844 },
        { width: 320, height: 720 },
      ]) {
        await page.setViewportSize(viewport);
        const dims = await page.evaluate(() => ({
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
        }));
        expect(dims.scrollWidth).toBeLessThanOrEqual(dims.innerWidth);
      }

      // Open Intelligence & Evidence drawer at 390x844 cleanly
      await page.setViewportSize({ width: 390, height: 844 });
      await page.getByTestId("toggle-context-panel").click();
      await expect(page.getByTestId("agent-context-drawer")).toBeVisible();
      const drawerDims = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      expect(drawerDims.scrollWidth).toBeLessThanOrEqual(drawerDims.innerWidth);
    } finally {
      await cleanupUserResources(request, email, password);
    }
  });

  test("handles narrow 320x720 streaming, long unbroken URLs, fenced code blocks, and composer usability", async ({
    page,
    request,
  }) => {
    test.setTimeout(60_000);
    const email = uniqueEmail("phase30c2c_stream320");
    const password = "Phase30c2c-Strong-Password-2026!";

    let releaseStreamGate: () => void = () => {};
    const streamGate = new Promise<void>((resolve) => {
      releaseStreamGate = resolve;
    });
    let interceptNextStream = false;

    await page.route("**/api/v1/conversations/*/turns/stream", async (route) => {
      if (!interceptNextStream) {
        await route.continue();
        return;
      }
      interceptNextStream = false;
      await streamGate;
      try {
        await route.continue();
      } catch {
        // Ignore if page closed before stream gate released.
      }
    });

    try {
      await page.setViewportSize({ width: 320, height: 720 });
      await registerWorkspaceUser(page, "Stream 320 User", email, password);

      const longUrl = `https://example.com/path/${"segment".repeat(14)}`;
      const promptWithUrlAndCode = [
        `Check URL ${longUrl}`,
        "```ts",
        `const veryLongCodeLineForInternalScroll = "${"x".repeat(80)}";`,
        "```",
      ].join("\n");

      const composer = page.getByLabel("Message Nexa-AI");
      await composer.fill(promptWithUrlAndCode);

      interceptNextStream = true;
      await page.getByRole("button", { name: "Send message" }).click();

      const streamingBubble = page.getByTestId("streaming-assistant-bubble");
      await expect(streamingBubble).toBeVisible();

      const stopButton = page.getByRole("button", { name: "Stop generation" });
      await expect(stopButton).toBeVisible();
      const stopBox = await stopButton.boundingBox();
      expect(stopBox).not.toBeNull();
      expect(stopBox!.x).toBeGreaterThanOrEqual(0);
      expect(stopBox!.x + stopBox!.width).toBeLessThanOrEqual(321);
      expect(stopBox!.y + stopBox!.height).toBeLessThanOrEqual(721);

      const streamingOverflow = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      expect(streamingOverflow.scrollWidth).toBeLessThanOrEqual(
        streamingOverflow.innerWidth
      );

      releaseStreamGate();
      await expect(streamingBubble).not.toBeVisible({ timeout: 15_000 });

      const assistantBubble = page
        .getByTestId("message-bubble-assistant")
        .last();
      await expect(assistantBubble).toContainText(longUrl);
      await expect(assistantBubble.locator("pre")).toBeVisible();

      const postStreamOverflow = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      expect(postStreamOverflow.scrollWidth).toBeLessThanOrEqual(
        postStreamOverflow.innerWidth
      );

      await composer.fill("Follow-up at 320px");
      const sendButton = page.getByRole("button", { name: "Send message" });
      await expect(sendButton).toBeEnabled();
      const sendBox = await sendButton.boundingBox();
      expect(sendBox).not.toBeNull();
      expect(sendBox!.x + sendBox!.width).toBeLessThanOrEqual(321);
      await sendButton.click();

      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toContainText("Follow-up at 320px");
    } finally {
      releaseStreamGate();
      await page.unroute("**/api/v1/conversations/*/turns/stream");
      await cleanupUserResources(request, email, password);
    }
  });
});
