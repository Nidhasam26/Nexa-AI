import {
  expect,
  test,
  type APIRequestContext,
  type Page,
} from "@playwright/test";

const STANDARD_CHAT_VALUE = "__standard_chat__";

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
    page.getByRole("heading", { name: "Start a conversation with Nexa-AI" })
  ).toBeVisible({ timeout: 15_000 });
}

test.describe("Phase 3.0c-2c-1 Private-Agent Management E2E", () => {
  test("manages private agents: dialog accessibility, CRUD, validation, expected_version conflict reload, enable/disable, and delete", async ({
    page,
    request,
  }) => {
    test.setTimeout(60_000);
    const email = uniqueEmail("phase30c2c_mgr");
    const password = "Phase30c2c-Strong-Password-2026!";

    await registerWorkspaceUser(page, "Agent Manager Tester", email, password);

    const manageButton = page.getByTestId("manage-agents-button");
    await expect(manageButton).toBeVisible();

    // 1. Open dialog, verify accessibility attributes, and close with Escape + focus restoration.
    await manageButton.click();
    const dialog = page.getByTestId("private-agent-manager-dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog).toHaveAttribute("role", "dialog");
    await expect(dialog).toHaveAttribute("aria-modal", "true");
    await expect(
      dialog.getByRole("heading", { name: "My Private Agents" })
    ).toBeVisible();

    await page.keyboard.press("Escape");
    await expect(dialog).not.toBeVisible();
    await expect(manageButton).toBeFocused();

    // Reopen and close via Close button, verifying focus restoration again.
    await manageButton.click();
    await expect(dialog).toBeVisible();
    await dialog
      .getByRole("button", { name: "Close private agent manager" })
      .click();
    await expect(dialog).not.toBeVisible();
    await expect(manageButton).toBeFocused();

    // Reopen to perform CRUD, validation, concurrency, and lifecycle tests.
    await manageButton.click();
    await expect(dialog).toBeVisible();

    // 2. Client-side validation for invalid numeric inputs.
    await dialog.getByRole("button", { name: "New Private Agent" }).click();
    await dialog.getByLabel("Slug").fill("code-reviewer");
    await dialog.getByLabel("Name").fill("Code Reviewer");
    await dialog.getByLabel("Temperature (0–2)").fill("not-a-number");
    await dialog.getByRole("button", { name: "Create Agent" }).click();
    await expect(dialog.getByRole("alert")).toContainText(
      "Temperature must be a finite number."
    );

    await dialog.getByLabel("Temperature (0–2)").fill("0.3");
    await dialog.getByLabel("Max Output Tokens").fill("0");
    await dialog.getByRole("button", { name: "Create Agent" }).click();
    await expect(dialog.getByRole("alert")).toContainText(
      "Max output tokens must be an integer >= 1."
    );

    // 3. Create a valid private agent and verify persistence across page reload.
    await dialog.getByLabel("Max Output Tokens").fill("512");
    await dialog.getByLabel("Top-p (0–1)").fill("0.9");
    await dialog
      .getByLabel("Description")
      .fill("Reviews code for correctness.");
    await dialog
      .getByLabel("System Instructions")
      .fill("Be concise and accurate.");
    await dialog.getByRole("button", { name: "Create Agent" }).click();

    const item = dialog.getByTestId("private-agent-item-code-reviewer");
    await expect(item).toBeVisible();
    await expect(item).toContainText("Code Reviewer");
    await expect(item).toContainText("active");

    await page.reload();
    await expect(manageButton).toBeVisible();
    await manageButton.click();
    await expect(
      dialog.getByTestId("private-agent-item-code-reviewer")
    ).toBeVisible();

    // 4. Duplicate slug conflict (409).
    await dialog.getByRole("button", { name: "New Private Agent" }).click();
    await dialog.getByLabel("Slug").fill("code-reviewer");
    await dialog.getByLabel("Name").fill("Duplicate Reviewer");
    await dialog.getByRole("button", { name: "Create Agent" }).click();
    await expect(dialog.getByRole("alert")).toContainText(
      /already exists|slug|conflict/i
    );
    await dialog.getByRole("button", { name: "Back to list" }).click();

    // 5. Edit existing private agent: verify immutable slug and expected_version submission.
    await dialog
      .getByTestId("private-agent-item-code-reviewer")
      .getByRole("button", { name: "Edit" })
      .click();
    await expect(dialog.getByLabel("Slug (immutable)")).toBeDisabled();

    let capturedPatchBody: Record<string, unknown> | null = null;
    await page.route("**/api/v1/agents/*", async (route) => {
      if (route.request().method() === "PATCH") {
        capturedPatchBody = route.request().postDataJSON() as Record<
          string,
          unknown
        >;
      }
      await route.continue();
    });

    await dialog.getByLabel("Name").fill("Code Reviewer v2");
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(
      dialog.getByTestId("private-agent-item-code-reviewer")
    ).toContainText("Code Reviewer v2");
    await expect(
      dialog.getByTestId("private-agent-item-code-reviewer")
    ).toContainText("v2");
    expect(capturedPatchBody).not.toBeNull();
    expect(capturedPatchBody!.expected_version).toBe(1);
    await page.unroute("**/api/v1/agents/*");

    // 6. Concurrent update -> 409 agent_version_conflict + Reload latest recovery.
    await dialog
      .getByTestId("private-agent-item-code-reviewer")
      .getByRole("button", { name: "Edit" })
      .click();

    // Obtain Bearer token via backend login and perform concurrent update on backend.
    const loginResp = await request.post("/api/v1/auth/login", {
      data: { email, password },
    });
    expect(loginResp.status()).toBe(200);
    const { access_token: accessToken } = (await loginResp.json()) as {
      access_token: string;
    };
    const listResp = await request.get("/api/v1/agents?scope=user", {
      headers: { Authorization: `Bearer ${accessToken}` },
    });
    expect(listResp.status()).toBe(200);
    const listJson = (await listResp.json()) as {
      items: Array<{ id: string; slug: string; version: number }>;
    };
    const targetAgent = listJson.items.find((a) => a.slug === "code-reviewer");
    expect(targetAgent).toBeTruthy();

    const concurrentPatch = await request.patch(
      `/api/v1/agents/${targetAgent!.id}`,
      {
        headers: { Authorization: `Bearer ${accessToken}` },
        data: {
          expected_version: targetAgent!.version,
          name: "Concurrent Server Name",
        },
      }
    );
    expect(concurrentPatch.status()).toBe(200);

    // Submit stale form (still holding expected_version = 2) -> 409 + Reload latest.
    await dialog.getByLabel("Name").fill("Stale Client Edit");
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(dialog.getByRole("alert")).toBeVisible();
    const reloadLatestBtn = dialog.getByRole("button", {
      name: "Reload latest",
    });
    await expect(reloadLatestBtn).toBeVisible();
    await reloadLatestBtn.click();

    await expect(dialog.getByLabel("Name")).toHaveValue("Concurrent Server Name");
    await dialog.getByLabel("Name").fill("Code Reviewer Final");
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(
      dialog.getByTestId("private-agent-item-code-reviewer")
    ).toContainText("Code Reviewer Final");

    // 7. Enable and disable agent.
    const row = dialog.getByTestId("private-agent-item-code-reviewer");
    await row.getByRole("button", { name: "Disable" }).click();
    await expect(row).toContainText("disabled");
    await row.getByRole("button", { name: "Enable" }).click();
    await expect(row).toContainText("active");

    // 8. Two-step deletion: cancel preserves agent, confirm deletes and persists across reload.
    await row.getByRole("button", { name: "Delete" }).click();
    await expect(
      row.getByRole("button", { name: "Confirm delete" })
    ).toBeVisible();
    await row.getByRole("button", { name: "Cancel" }).click();
    await expect(row).toBeVisible();

    await row.getByRole("button", { name: "Delete" }).click();
    await row.getByRole("button", { name: "Confirm delete" }).click();
    await expect(
      dialog.getByTestId("private-agent-item-code-reviewer")
    ).toHaveCount(0);

    await page.reload();
    await manageButton.click();
    await expect(
      dialog.getByTestId("private-agent-item-code-reviewer")
    ).toHaveCount(0);
  });

  test("paginates private agents with Load more private agents", async ({
    page,
  }) => {
    const email = uniqueEmail("phase30c2c_page");
    const password = "Phase30c2c-Page-Password-2026!";

    await registerWorkspaceUser(page, "Pagination Tester", email, password);

    const makeAgent = (id: string, slug: string, name: string) => ({
      id,
      slug,
      name,
      description: `${name} description`,
      scope: "user",
      owner_id: "user-1",
      is_default: false,
      is_builtin: false,
      status: "active",
      version: 1,
      system_instructions: "Help cleanly.",
      model_override: null,
      temperature: null,
      max_output_tokens: null,
      top_p: null,
      metadata: {},
      disabled_at: null,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    });

    await page.route("**/api/v1/agents?scope=user*", async (route) => {
      const url = new URL(route.request().url());
      const offset = Number(url.searchParams.get("offset") ?? "0");
      const limit = Number(url.searchParams.get("limit") ?? "0");
      expect(limit).toBe(50);
      if (offset === 0) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            items: [makeAgent("a-1", "page-agent-1", "Page Agent One")],
            total: 2,
            limit: 50,
            offset: 0,
            has_more: true,
          }),
        });
        return;
      }
      expect(offset).toBe(1);
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          items: [makeAgent("a-2", "page-agent-2", "Page Agent Two")],
          total: 2,
          limit: 50,
          offset: 1,
          has_more: false,
        }),
      });
    });

    await page.getByTestId("manage-agents-button").click();
    const dialog = page.getByTestId("private-agent-manager-dialog");
    await expect(dialog.getByTestId("private-agent-item-page-agent-1")).toBeVisible();
    await expect(dialog.getByText("Showing 1 of 2 private agents")).toBeVisible();

    const loadMoreBtn = dialog.getByRole("button", {
      name: "Load more private agents",
    });
    await expect(loadMoreBtn).toBeVisible();
    await loadMoreBtn.click();

    await expect(dialog.getByTestId("private-agent-item-page-agent-2")).toBeVisible();
    await expect(dialog.getByText("Showing 2 of 2 private agents")).toBeVisible();
    await expect(loadMoreBtn).not.toBeVisible();

    await page.unroute("**/api/v1/agents?scope=user*");
  });
});

test.describe("Phase 3.0c-2c-2 Conversation Selection, Agent Binding & Execution E2E", () => {
  test("creates conversations with default General Assistant, private agent, and Standard Chat (agent_id=null) and persists across reload", async ({
    page,
    request,
  }) => {
    test.setTimeout(60_000);
    const email = uniqueEmail("phase30c2c2_sel");
    const password = "Phase30c2c2-Select-Password-2026!";

    try {
      await registerWorkspaceUser(page, "Selection Tester", email, password);
      const token = await loginForApiToken(request, email, password);
      const authHeaders = { Authorization: `Bearer ${token}` };

      const sysResp = await request.get("/api/v1/agents?scope=system", {
        headers: authHeaders,
      });
      expect(sysResp.status()).toBe(200);
      const sysPage = (await sysResp.json()) as {
        items: Array<{ id: string; slug: string; is_default: boolean }>;
      };
      const generalAssistant = sysPage.items.find(
        (a) => a.slug === "general-assistant" && a.is_default
      );
      expect(generalAssistant).toBeTruthy();

      // Create a private agent via API, then reload so ChatWorkspace fetches it cleanly.
      const createPrivResp = await request.post("/api/v1/agents", {
        headers: authHeaders,
        data: {
          slug: "doc-writer",
          name: "Doc Writer",
          description: "Writes crisp technical docs.",
          system_instructions: "Be structured and accurate.",
        },
      });
      expect(createPrivResp.status()).toBe(201);
      const docWriter = (await createPrivResp.json()) as {
        id: string;
        slug: string;
      };

      await page.reload();
      const newSelector = page.getByTestId("new-chat-agent-selector");
      await expect(newSelector).toHaveValue(generalAssistant!.id, {
        timeout: 15_000,
      });

      // 1. Default General Assistant conversation creation + provenance + reload persistence.
      let createPayload1: Record<string, unknown> | null = null;
      const createReq1Promise = page.waitForRequest(
        (req) =>
          req.url().endsWith("/api/v1/conversations") && req.method() === "POST"
      );
      const prompt1 = "Hello default general assistant";
      await page.getByLabel("Message Nexa-AI").fill(prompt1);
      await page.getByRole("button", { name: "Send message" }).click();

      const createReq1 = await createReq1Promise;
      createPayload1 = createReq1.postDataJSON() as Record<string, unknown>;
      expect(createPayload1.agent_id).toBe(generalAssistant!.id);

      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toContainText(`[mock:nexa-mock-v1:turn=1] ${prompt1}`);
      await expect(
        page.getByTestId("message-agent-provenance").last()
      ).toContainText("agent:general-assistant v1");

      await page.reload();
      await expect(page.getByTestId("conversation-agent-selector")).toHaveValue(
        generalAssistant!.id,
        { timeout: 15_000 }
      );
      await expect(
        page.getByTestId("message-agent-provenance").last()
      ).toContainText("agent:general-assistant v1");

      // 2. Custom private agent conversation creation + provenance + reload persistence.
      await page.getByRole("button", { name: "New chat" }).click();
      await expect(newSelector).toHaveValue(generalAssistant!.id);
      await newSelector.selectOption(docWriter.id);
      await expect(newSelector).toHaveValue(docWriter.id);

      const createReq2Promise = page.waitForRequest(
        (req) =>
          req.url().endsWith("/api/v1/conversations") && req.method() === "POST"
      );
      const prompt2 = "Draft docs with private agent";
      await page.getByLabel("Message Nexa-AI").fill(prompt2);
      await page.getByRole("button", { name: "Send message" }).click();

      const createReq2 = await createReq2Promise;
      expect(
        (createReq2.postDataJSON() as Record<string, unknown>).agent_id
      ).toBe(docWriter.id);

      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toContainText(`[mock:nexa-mock-v1:turn=1] ${prompt2}`);
      await expect(
        page.getByTestId("message-agent-provenance").last()
      ).toContainText("agent:doc-writer v1");

      await page.reload();
      await expect(page.getByTestId("conversation-agent-selector")).toHaveValue(
        docWriter.id,
        { timeout: 15_000 }
      );
      await expect(
        page.getByTestId("message-agent-provenance").last()
      ).toContainText("agent:doc-writer v1");

      // 3. Standard Chat (agent_id: null) creation + zero provenance chip + reload persistence.
      await page.getByRole("button", { name: "New chat" }).click();
      await newSelector.selectOption(STANDARD_CHAT_VALUE);
      await expect(newSelector).toHaveValue(STANDARD_CHAT_VALUE);

      const createReq3Promise = page.waitForRequest(
        (req) =>
          req.url().endsWith("/api/v1/conversations") && req.method() === "POST"
      );
      const prompt3 = "Plain standard chat prompt";
      await page.getByLabel("Message Nexa-AI").fill(prompt3);
      await page.getByRole("button", { name: "Send message" }).click();

      const createReq3 = await createReq3Promise;
      expect(
        (createReq3.postDataJSON() as Record<string, unknown>).agent_id
      ).toBeNull();

      const stdBubble = page.getByTestId("message-bubble-assistant").last();
      await expect(stdBubble).toContainText(
        `[mock:nexa-mock-v1:turn=1] ${prompt3}`
      );
      await expect(
        stdBubble.getByTestId("message-agent-provenance")
      ).toHaveCount(0);

      await page.reload();
      await expect(page.getByTestId("conversation-agent-selector")).toHaveValue(
        STANDARD_CHAT_VALUE,
        { timeout: 15_000 }
      );
      await expect(
        page
          .getByTestId("message-bubble-assistant")
          .last()
          .getByTestId("message-agent-provenance")
      ).toHaveCount(0);
    } finally {
      await cleanupUserResources(request, email, password);
    }
  });

  test("switches existing conversation agent, persists across reload, and preserves selection on 404/409 PATCH failures", async ({
    page,
    request,
  }) => {
    test.setTimeout(60_000);
    const email = uniqueEmail("phase30c2c2_bind");
    const password = "Phase30c2c2-Bind-Password-2026!";

    try {
      await registerWorkspaceUser(page, "Binding Tester", email, password);
      const token = await loginForApiToken(request, email, password);
      const authHeaders = { Authorization: `Bearer ${token}` };

      const createPrivResp = await request.post("/api/v1/agents", {
        headers: authHeaders,
        data: {
          slug: "refactor-helper",
          name: "Refactor Helper",
          system_instructions: "Suggest clean refactors.",
        },
      });
      expect(createPrivResp.status()).toBe(201);
      const refactorHelper = (await createPrivResp.json()) as { id: string };

      await page.reload();
      await expect(page.getByTestId("new-chat-agent-selector")).toBeVisible({
        timeout: 15_000,
      });

      // Create an initial conversation (starts on default General Assistant).
      const prompt = "Initial conversation for binding";
      const convCreatedPromise = page.waitForResponse(
        (res) =>
          res.url().endsWith("/api/v1/conversations") &&
          res.request().method() === "POST"
      );
      await page.getByLabel("Message Nexa-AI").fill(prompt);
      await page.getByRole("button", { name: "Send message" }).click();
      const convCreatedRes = await convCreatedPromise;
      expect(convCreatedRes.status()).toBe(201);
      const createdConv = (await convCreatedRes.json()) as { id: string };
      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toContainText(prompt);

      const headerSelector = page.getByTestId("conversation-agent-selector");

      // Switch to private agent via real PATCH /api/v1/conversations/{id}/agent.
      const patchToPrivPromise = page.waitForResponse(
        (res) =>
          res.url().endsWith(`/api/v1/conversations/${createdConv.id}/agent`) &&
          res.request().method() === "PATCH"
      );
      await headerSelector.selectOption(refactorHelper.id);
      const patchToPrivRes = await patchToPrivPromise;
      expect(patchToPrivRes.status()).toBe(200);
      expect(
        (patchToPrivRes.request().postDataJSON() as Record<string, unknown>)
          .agent_id
      ).toBe(refactorHelper.id);
      await expect(headerSelector).toHaveValue(refactorHelper.id);

      await page.reload();
      await expect(headerSelector).toHaveValue(refactorHelper.id, {
        timeout: 15_000,
      });

      // Switch to Standard Chat (agent_id: null) via real PATCH.
      const patchToStdPromise = page.waitForResponse(
        (res) =>
          res.url().endsWith(`/api/v1/conversations/${createdConv.id}/agent`) &&
          res.request().method() === "PATCH"
      );
      await headerSelector.selectOption(STANDARD_CHAT_VALUE);
      const patchToStdRes = await patchToStdPromise;
      expect(patchToStdRes.status()).toBe(200);
      expect(
        (patchToStdRes.request().postDataJSON() as Record<string, unknown>)
          .agent_id
      ).toBeNull();
      await expect(headerSelector).toHaveValue(STANDARD_CHAT_VALUE);

      await page.reload();
      await expect(headerSelector).toHaveValue(STANDARD_CHAT_VALUE, {
        timeout: 15_000,
      });

      // Simulate 404 and 409 PATCH failures -> verify selection & backend binding stay null.
      for (const errCase of [
        {
          status: 404,
          code: "not_found",
          message: "Agent was not found.",
        },
        {
          status: 409,
          code: "active_turn_in_progress",
          message: "Cannot change agent while a turn is active.",
        },
      ]) {
        await page.route(
          `**/api/v1/conversations/${createdConv.id}/agent`,
          async (route) => {
            if (route.request().method() === "PATCH") {
              await route.fulfill({
                status: errCase.status,
                contentType: "application/json",
                body: JSON.stringify({
                  error: {
                    code: errCase.code,
                    message: errCase.message,
                    details: {},
                  },
                  request_id: `req-bind-${errCase.status}`,
                }),
              });
              return;
            }
            await route.continue();
          }
        );

        await headerSelector.selectOption(refactorHelper.id);
        await expect(
          page.getByTestId("conversation-mutation-error")
        ).toContainText(errCase.message);
        await expect(headerSelector).toHaveValue(STANDARD_CHAT_VALUE);

        const backendConv = await request.get(
          `/api/v1/conversations/${createdConv.id}`,
          { headers: authHeaders }
        );
        expect(backendConv.status()).toBe(200);
        expect(
          ((await backendConv.json()) as { agent_id: string | null }).agent_id
        ).toBeNull();

        await page.unroute(`**/api/v1/conversations/${createdConv.id}/agent`);
      }
    } finally {
      await cleanupUserResources(request, email, password);
    }
  });

  test("disables agent switching during active streaming and archived state, and restores on cancel/unarchive", async ({
    page,
    request,
  }) => {
    test.setTimeout(60_000);
    const email = uniqueEmail("phase30c2c2_lock");
    const password = "Phase30c2c2-Lock-Password-2026!";

    try {
      await registerWorkspaceUser(page, "Lock Tester", email, password);

      const initialPrompt = "Baseline turn before streaming lock";
      await page.getByLabel("Message Nexa-AI").fill(initialPrompt);
      await page.getByRole("button", { name: "Send message" }).click();
      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toContainText(initialPrompt);

      const headerSelector = page.getByTestId("conversation-agent-selector");
      await expect(headerSelector).toBeEnabled();

      // Hold a streaming turn open genuinely until Stop generation triggers /turns/cancel.
      let resolveCancel!: () => void;
      const cancelSignal = new Promise<void>((resolve) => {
        resolveCancel = resolve;
      });

      await page.route(
        "**/api/v1/conversations/*/turns/cancel",
        async (route) => {
          resolveCancel();
          await route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              status: "cancellation_requested",
              conversation_id: "conv-stream",
              turn_id: "turn-stream",
            }),
          });
        }
      );

      await page.route(
        "**/api/v1/conversations/*/turns/stream",
        async (route) => {
          const started = JSON.stringify({
            turn_id: "turn-stream",
            conversation_id: "conv-stream",
            user_message: {
              id: "u-stream-lock",
              conversation_id: "conv-stream",
              sender_user_id: "u1",
              role: "user",
              content: "Hold stream open",
              sequence_number: 3,
              metadata: {},
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
            },
            provider: "mock",
            model: "nexa-mock-v1",
            request_id: "req-stream-lock",
          });
          const cancelled = JSON.stringify({
            turn_id: "turn-stream",
            conversation_id: "conv-stream",
            user_message_id: "u-stream-lock",
            reason: "user_cancelled",
            request_id: "req-stream-lock",
          });
          await cancelSignal;
          await route.fulfill({
            status: 200,
            headers: {
              "Content-Type": "text/event-stream; charset=utf-8",
              "Cache-Control": "no-cache, no-store, no-transform",
            },
            body: `event: turn.started\ndata: ${started}\n\nevent: turn.cancelled\ndata: ${cancelled}\n\n`,
          });
        }
      );

      await page.getByLabel("Message Nexa-AI").fill("Hold stream open");
      await page.getByRole("button", { name: "Send message" }).click();

      await expect(
        page.getByRole("button", { name: "Stop generation" })
      ).toBeVisible();
      await expect(headerSelector).toBeDisabled();

      await page.getByRole("button", { name: "Stop generation" }).click();
      await expect(page.getByTestId("turn-cancelled-banner")).toBeVisible();
      await expect(headerSelector).toBeEnabled();

      await page.unroute("**/api/v1/conversations/*/turns/stream");
      await page.unroute("**/api/v1/conversations/*/turns/cancel");

      // Archive conversation -> selector disabled; unarchive -> selector enabled.
      await page
        .getByRole("button", { name: `Archive ${initialPrompt}` })
        .click();
      await page.getByRole("tab", { name: "Archived" }).click();
      await expect(
        page.getByRole("heading", { name: initialPrompt })
      ).toBeVisible();
      await expect(headerSelector).toBeDisabled();

      await page
        .getByRole("button", { name: "Unarchive conversation" })
        .click();
      await expect(headerSelector).toBeEnabled();
    } finally {
      await cleanupUserResources(request, email, password);
    }
  });

  test("handles 409 agent_unavailable without persisting rejected message and recovers via General Assistant and Standard Chat", async ({
    page,
    request,
  }) => {
    test.setTimeout(60_000);
    const email = uniqueEmail("phase30c2c2_rec");
    const password = "Phase30c2c2-Recover-Password-2026!";

    try {
      await registerWorkspaceUser(page, "Recovery Tester", email, password);
      const token = await loginForApiToken(request, email, password);
      const authHeaders = { Authorization: `Bearer ${token}` };

      const createDisResp = await request.post("/api/v1/agents", {
        headers: authHeaders,
        data: {
          slug: "temp-disabled",
          name: "Temp Disabled",
          system_instructions: "Temporary disabled agent.",
        },
      });
      expect(createDisResp.status()).toBe(201);
      const tempDisabled = (await createDisResp.json()) as {
        id: string;
        version: number;
      };

      const createDelResp = await request.post("/api/v1/agents", {
        headers: authHeaders,
        data: {
          slug: "temp-deleted",
          name: "Temp Deleted",
          system_instructions: "Temporary deleted agent.",
        },
      });
      expect(createDelResp.status()).toBe(201);
      const tempDeleted = (await createDelResp.json()) as { id: string };

      await page.reload();
      const newSelector = page.getByTestId("new-chat-agent-selector");
      await expect(newSelector).toBeVisible({ timeout: 15_000 });

      // Conversation A bound to Temp Disabled.
      await newSelector.selectOption(tempDisabled.id);
      const convAPromise = page.waitForResponse(
        (res) =>
          res.url().endsWith("/api/v1/conversations") &&
          res.request().method() === "POST"
      );
      await page.getByLabel("Message Nexa-AI").fill("Conv A initial");
      await page.getByRole("button", { name: "Send message" }).click();
      const convA = (await (await convAPromise).json()) as { id: string };
      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toContainText("Conv A initial");

      // Disable Temp Disabled on backend -> turn attempt gets real 409 agent_unavailable.
      const disableResp = await request.patch(
        `/api/v1/agents/${tempDisabled.id}`,
        {
          headers: authHeaders,
          data: { expected_version: tempDisabled.version, status: "disabled" },
        }
      );
      expect(disableResp.status()).toBe(200);

      const failStreamPromise = page.waitForResponse(
        (res) =>
          res.url().endsWith(`/api/v1/conversations/${convA.id}/turns/stream`) &&
          res.request().method() === "POST"
      );
      const rejectedPrompt = "Should fail while disabled";
      await page.getByLabel("Message Nexa-AI").fill(rejectedPrompt);
      await page.getByRole("button", { name: "Send message" }).click();

      const failStreamRes = await failStreamPromise;
      expect(failStreamRes.status()).toBe(409);
      const failBody = (await failStreamRes.json()) as {
        error: { code: string };
      };
      expect(failBody.error.code).toBe("agent_unavailable");

      await expect(page.getByTestId("turn-error-banner")).toBeVisible();
      const banner = page.getByTestId("unavailable-agent-banner");
      await expect(banner).toBeVisible();
      await expect(banner).toContainText("disabled");

      // Confirm rejected user message was NOT persisted in PostgreSQL.
      const msgsResp = await request.get(
        `/api/v1/conversations/${convA.id}/messages`,
        { headers: authHeaders }
      );
      expect(msgsResp.status()).toBe(200);
      const msgsJson = (await msgsResp.json()) as {
        items: Array<{ content: string }>;
      };
      expect(msgsJson.items.every((m) => m.content !== rejectedPrompt)).toBe(
        true
      );

      // Recover via "Use Default Agent" -> banner clears & turn succeeds.
      await banner.getByRole("button", { name: "Use Default Agent" }).click();
      await expect(banner).not.toBeVisible();
      await page.getByLabel("Message Nexa-AI").fill("Recovered with default");
      await page.getByRole("button", { name: "Send message" }).click();
      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toContainText("Recovered with default");
      await expect(
        page.getByTestId("message-agent-provenance").last()
      ).toContainText("agent:general-assistant");

      // Conversation B bound to Temp Deleted -> soft-delete agent -> recover via Standard Chat.
      await page.getByRole("button", { name: "New chat" }).click();
      await newSelector.selectOption(tempDeleted.id);
      const convBPromise = page.waitForResponse(
        (res) =>
          res.url().endsWith("/api/v1/conversations") &&
          res.request().method() === "POST"
      );
      await page.getByLabel("Message Nexa-AI").fill("Conv B initial");
      await page.getByRole("button", { name: "Send message" }).click();
      const convB = (await (await convBPromise).json()) as { id: string };
      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toContainText("Conv B initial");

      const deleteAgentResp = await request.delete(
        `/api/v1/agents/${tempDeleted.id}`,
        { headers: authHeaders }
      );
      expect(deleteAgentResp.status()).toBe(204);

      await page.reload();
      await page
        .getByRole("button", { name: "Conv B initial", exact: true })
        .click();
      await expect(banner).toBeVisible({ timeout: 15_000 });
      await expect(banner).toContainText("deleted");

      await banner
        .getByRole("button", { name: "Switch to Standard Chat" })
        .click();
      await expect(banner).not.toBeVisible();
      await expect(page.getByTestId("conversation-agent-selector")).toHaveValue(
        STANDARD_CHAT_VALUE
      );

      const convBCheck = await request.get(`/api/v1/conversations/${convB.id}`, {
        headers: authHeaders,
      });
      expect(
        ((await convBCheck.json()) as { agent_id: string | null }).agent_id
      ).toBeNull();

      await page.getByLabel("Message Nexa-AI").fill("Recovered standard chat");
      await page.getByRole("button", { name: "Send message" }).click();
      const recoveredBubble = page
        .getByTestId("message-bubble-assistant")
        .last();
      await expect(recoveredBubble).toContainText("Recovered standard chat");
      await expect(
        recoveredBubble.getByTestId("message-agent-provenance")
      ).toHaveCount(0);
    } finally {
      await cleanupUserResources(request, email, password);
    }
  });
});

test.describe("Phase 3.0c-2c-3a Multi-User Isolation, Account Switching & Stale Request Race E2E", () => {
  test("enforces two-user isolation and anti-enumeration across UI and API", async ({
    browser,
    request,
  }) => {
    const emailA = uniqueEmail("isolation_a");
    const emailB = uniqueEmail("isolation_b");
    const password = "TestPassword123!";

    const contextA = await browser.newContext();
    const contextB = await browser.newContext();

    try {
      const pageA = await contextA.newPage();
      await registerWorkspaceUser(pageA, "Isolation User A", emailA, password);

      const tokenA = await loginForApiToken(request, emailA, password);
      const headersA = { Authorization: `Bearer ${tokenA}` };

      // User A creates a private agent and a bound conversation.
      const createAgentResp = await request.post("/api/v1/agents", {
        headers: headersA,
        data: {
          slug: "secret-agent-a",
          name: "Secret Agent A",
          description: "Private to User A",
          system_instructions: "Secret instructions for User A.",
          temperature: 0.3,
          max_output_tokens: 512,
          top_p: 0.9,
        },
      });
      expect(createAgentResp.status()).toBe(201);
      const agentA = (await createAgentResp.json()) as {
        id: string;
        name: string;
        slug: string;
      };

      const createConvResp = await request.post("/api/v1/conversations", {
        headers: headersA,
        data: {
          title: "User A Secret Conversation",
          agent_id: agentA.id,
        },
      });
      expect(createConvResp.status()).toBe(201);
      const convA = (await createConvResp.json()) as {
        id: string;
        agent_id: string | null;
      };
      expect(convA.agent_id).toBe(agentA.id);

      // User B registers in a separate independent browser context.
      const pageB = await contextB.newPage();
      await registerWorkspaceUser(pageB, "Isolation User B", emailB, password);

      const selectorB = pageB.getByTestId("new-chat-agent-selector");
      await expect(selectorB).toBeVisible();
      await expect(selectorB).toContainText("General Assistant");
      await expect(selectorB).not.toContainText("Secret Agent A");

      await pageB.getByRole("button", { name: "Manage Agents" }).click();
      const dialogB = pageB.getByRole("dialog");
      await expect(dialogB).toBeVisible();
      await expect(dialogB).not.toContainText("Secret Agent A");
      await expect(
        dialogB.getByTestId("private-agent-item-secret-agent-a")
      ).toHaveCount(0);
      await dialogB
        .getByRole("button", { name: "Close private agent manager" })
        .click();

      // User B attempts cross-user API access -> strict 404 anti-enumeration.
      const tokenB = await loginForApiToken(request, emailB, password);
      const headersB = { Authorization: `Bearer ${tokenB}` };

      const getAgentB = await request.get(`/api/v1/agents/${agentA.id}`, {
        headers: headersB,
      });
      expect(getAgentB.status()).toBe(404);

      const patchAgentB = await request.patch(`/api/v1/agents/${agentA.id}`, {
        headers: headersB,
        data: { name: "Hijacked Agent", expected_version: 1 },
      });
      expect(patchAgentB.status()).toBe(404);

      const deleteAgentB = await request.delete(`/api/v1/agents/${agentA.id}`, {
        headers: headersB,
      });
      expect(deleteAgentB.status()).toBe(404);

      const createConvWithAgentA = await request.post("/api/v1/conversations", {
        headers: headersB,
        data: { title: "Cross-user bind attempt", agent_id: agentA.id },
      });
      expect(createConvWithAgentA.status()).toBe(404);

      const createConvBResp = await request.post("/api/v1/conversations", {
        headers: headersB,
        data: { title: "User B Conversation", agent_id: null },
      });
      expect(createConvBResp.status()).toBe(201);
      const convB = (await createConvBResp.json()) as { id: string };

      const patchConvBAgent = await request.patch(
        `/api/v1/conversations/${convB.id}/agent`,
        {
          headers: headersB,
          data: { agent_id: agentA.id },
        }
      );
      expect(patchConvBAgent.status()).toBe(404);

      const getConvA = await request.get(`/api/v1/conversations/${convA.id}`, {
        headers: headersB,
      });
      expect(getConvA.status()).toBe(404);

      const getConvAMessages = await request.get(
        `/api/v1/conversations/${convA.id}/messages`,
        { headers: headersB }
      );
      expect(getConvAMessages.status()).toBe(404);

      const postTurnConvA = await request.post(
        `/api/v1/conversations/${convA.id}/turns`,
        {
          headers: headersB,
          data: { content: "Unauthorized turn" },
        }
      );
      expect(postTurnConvA.status()).toBe(404);

      // Non-admin system options -> 403; unauthenticated agents list -> 401.
      const systemOptionsB = await request.get("/api/v1/agents/system/options", {
        headers: headersB,
      });
      expect(systemOptionsB.status()).toBe(403);

      const unauthAgents = await request.get("/api/v1/agents");
      expect(unauthAgents.status()).toBe(401);

      // User A's agent and conversation remain intact and unmodified.
      const verifyAgentA = await request.get(`/api/v1/agents/${agentA.id}`, {
        headers: headersA,
      });
      expect(verifyAgentA.status()).toBe(200);
      expect(
        ((await verifyAgentA.json()) as { name: string }).name
      ).toBe("Secret Agent A");

      const verifyConvA = await request.get(
        `/api/v1/conversations/${convA.id}`,
        { headers: headersA }
      );
      expect(verifyConvA.status()).toBe(200);
      expect(
        ((await verifyConvA.json()) as { agent_id: string | null }).agent_id
      ).toBe(agentA.id);
    } finally {
      await contextA.close();
      await contextB.close();
      await cleanupUserResources(request, emailA, password);
      await cleanupUserResources(request, emailB, password);
    }
  });

  test("clears prior user agents and conversations on same-tab logout and account switch", async ({
    page,
    request,
  }) => {
    const emailA = uniqueEmail("switch_a");
    const emailB = uniqueEmail("switch_b");
    const password = "TestPassword123!";

    try {
      await registerWorkspaceUser(page, "Switch User A", emailA, password);

      const tokenA = await loginForApiToken(request, emailA, password);
      const createAgentResp = await request.post("/api/v1/agents", {
        headers: { Authorization: `Bearer ${tokenA}` },
        data: {
          slug: "switch-agent-a",
          name: "Switch Agent A",
          description: "Private agent for Switch User A",
          system_instructions: "Respond as Switch Agent A.",
        },
      });
      expect(createAgentResp.status()).toBe(201);

      await page.reload();
      await expect(page.getByTestId("new-chat-agent-selector")).toContainText(
        "Switch Agent A"
      );

      await page
        .getByLabel("Message Nexa-AI")
        .fill("Hello from Switch User A");
      await page.getByRole("button", { name: "Send message" }).click();
      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toContainText("Hello from Switch User A");
      await expect(page.getByRole("complementary")).toContainText(
        "Hello from Switch User A"
      );

      // Sign out via UI.
      await page
        .locator('button[aria-haspopup="menu"]', { hasText: "Switch User A" })
        .click();
      await page.getByRole("menuitem", { name: "Sign out", exact: true }).click();
      await expect(page).toHaveURL(/\/login$/);

      // Register and sign in as User B in the same tab.
      await registerWorkspaceUser(page, "Switch User B", emailB, password);

      await expect(page.getByTestId("new-chat-agent-selector")).toContainText(
        "General Assistant"
      );
      await expect(page.getByTestId("new-chat-agent-selector")).not.toContainText(
        "Switch Agent A"
      );
      await expect(page.getByRole("complementary")).not.toContainText(
        "Hello from Switch User A"
      );

      await page
        .getByLabel("Message Nexa-AI")
        .fill("Hello from Switch User B");
      await page.getByRole("button", { name: "Send message" }).click();
      await expect(
        page.getByTestId("message-bubble-assistant").last()
      ).toContainText("Hello from Switch User B");
      await expect(page.getByRole("complementary")).toContainText(
        "Hello from Switch User B"
      );
    } finally {
      await cleanupUserResources(request, emailA, password);
      await cleanupUserResources(request, emailB, password);
    }
  });

  test("ignores stale in-flight active-agent response after logout and account switch", async ({
    page,
    request,
  }) => {
    const emailA = uniqueEmail("race_a");
    const emailB = uniqueEmail("race_b");
    const password = "TestPassword123!";

    let interceptNextActiveAgents = false;
    let resolveIntercepted!: () => void;
    const interceptedPromise = new Promise<void>((resolve) => {
      resolveIntercepted = resolve;
    });
    let releaseDelayedResponse!: () => void;
    const delayedResponseGate = new Promise<void>((resolve) => {
      releaseDelayedResponse = resolve;
    });

    await page.route("**/api/v1/agents?status=active*", async (route) => {
      if (!interceptNextActiveAgents) {
        await route.continue();
        return;
      }
      interceptNextActiveAgents = false;
      resolveIntercepted();
      await delayedResponseGate;

      try {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            items: [
              {
                id: "00000000-0000-0000-0000-000000009999",
                scope: "user",
                owner_user_id: "00000000-0000-0000-0000-000000000001",
                slug: "stale-leak-agent",
                name: "Stale Leak Agent",
                description: "Should never leak into User B",
                status: "active",
                is_default: false,
                is_builtin: false,
                model: null,
                system_instructions: "Stale instructions",
                temperature: null,
                max_output_tokens: null,
                top_p: null,
                metadata: {},
                version: 1,
                created_at: "2026-01-01T00:00:00Z",
                updated_at: "2026-01-01T00:00:00Z",
              },
            ],
            total: 1,
            limit: 200,
            offset: 0,
          }),
        });
      } catch {
        // Expected when ChatWorkspace's AbortController already aborted the stale request on unmount/logout.
      }
    });

    try {
      await registerWorkspaceUser(page, "Race User A", emailA, password);

      // Arm interception and reload to trigger an in-flight active-agent fetch for User A.
      interceptNextActiveAgents = true;
      await page.reload();
      await interceptedPromise;

      // Before User A's delayed response resolves, sign out and authenticate as User B.
      await page
        .locator('button[aria-haspopup="menu"]', { hasText: "Race User A" })
        .click();
      await page.getByRole("menuitem", { name: "Sign out", exact: true }).click();
      await expect(page).toHaveURL(/\/login$/);

      await registerWorkspaceUser(page, "Race User B", emailB, password);
      await expect(page.getByTestId("new-chat-agent-selector")).toContainText(
        "General Assistant"
      );

      // Release User A's stale delayed response and verify it does not overwrite User B's selector.
      releaseDelayedResponse();
      await page.waitForTimeout(250);

      const selectorB = page.getByTestId("new-chat-agent-selector");
      await expect(selectorB).toContainText("General Assistant");
      await expect(selectorB).not.toContainText("Stale Leak Agent");
    } finally {
      releaseDelayedResponse();
      await page.unroute("**/api/v1/agents?status=active*");
      await cleanupUserResources(request, emailA, password);
      await cleanupUserResources(request, emailB, password);
    }
  });
});

async function tabUntilFocused(
  page: Page,
  target: ReturnType<Page["locator"]>,
  maxTabs = 25
): Promise<void> {
  for (let i = 0; i < maxTabs; i++) {
    const isFocused = await target.evaluate(
      (el) => el === document.activeElement
    );
    if (isFocused) {
      return;
    }
    await page.keyboard.press("Tab");
  }
  await expect(target).toBeFocused();
}

test.describe("Phase 3.0c-2c-3b Accessibility E2E", () => {
  test("supports keyboard-only PrivateAgentManager dialog focus containment and Escape restoration", async ({
    page,
    request,
  }) => {
    const email = uniqueEmail("a11y_dialog");
    const password = "TestPassword123!";

    try {
      await registerWorkspaceUser(page, "A11y Dialog User", email, password);
      await expect(page.getByTestId("new-chat-agent-selector")).toContainText(
        "General Assistant"
      );

      const manageButton = page.getByRole("button", { name: "Manage Agents" });
      await manageButton.focus();
      await expect(manageButton).toBeFocused();
      await page.keyboard.press("Enter");

      const dialog = page.getByRole("dialog", { name: "My Private Agents" });
      await expect(dialog).toBeVisible();
      await expect(dialog).toHaveAttribute("aria-modal", "true");
      await expect(dialog).toHaveAttribute(
        "aria-labelledby",
        "private-agent-manager-title"
      );

      const closeButton = dialog.getByRole("button", {
        name: "Close private agent manager",
      });
      await expect(closeButton).toBeFocused();

      // Wait for initial agent list load to settle so focusable controls are stable.
      const createEmptyButton = dialog.getByRole("button", {
        name: "Create private agent",
      });
      await expect(createEmptyButton).toBeVisible();

      const newAgentHeaderButton = dialog.getByRole("button", {
        name: "New Private Agent",
      });

      // Forward Tab from Close -> Create private agent -> wraps to New Private Agent.
      await page.keyboard.press("Tab");
      await expect(createEmptyButton).toBeFocused();

      await page.keyboard.press("Tab");
      await expect(newAgentHeaderButton).toBeFocused();

      // Backward Shift+Tab from first focusable control -> wraps to last focusable control inside dialog.
      await page.keyboard.press("Shift+Tab");
      await expect(createEmptyButton).toBeFocused();

      // Verify focus stayed inside the dialog container.
      const focusInsideDialog = await dialog.evaluate((el) =>
        el.contains(document.activeElement)
      );
      expect(focusInsideDialog).toBe(true);

      // Escape closes the dialog and restores focus to Manage Agents.
      await page.keyboard.press("Escape");
      await expect(dialog).not.toBeVisible();
      await expect(manageButton).toBeFocused();
    } finally {
      await cleanupUserResources(request, email, password);
    }
  });

  test("supports keyboard-only private-agent CRUD, accessible labels, disabled states, and announcements", async ({
    page,
    request,
  }) => {
    const email = uniqueEmail("a11y_crud");
    const password = "TestPassword123!";

    try {
      await registerWorkspaceUser(page, "A11y CRUD User", email, password);

      const manageButton = page.getByRole("button", { name: "Manage Agents" });
      await manageButton.focus();
      await page.keyboard.press("Enter");

      const dialog = page.getByRole("dialog", { name: "My Private Agents" });
      await expect(dialog).toBeVisible();
      await expect(
        dialog.getByRole("button", { name: "Create private agent" })
      ).toBeVisible();

      // Navigate with Tab to New Private Agent and activate with Enter.
      const newAgentHeaderButton = dialog.getByRole("button", {
        name: "New Private Agent",
      });
      await tabUntilFocused(page, newAgentHeaderButton);
      await page.keyboard.press("Enter");

      const slugInput = dialog.getByLabel("Slug");
      const nameInput = dialog.getByLabel("Name");
      const tempInput = dialog.getByLabel("Temperature (0–2)");
      const createSubmit = dialog.getByRole("button", { name: "Create Agent" });

      await expect(slugInput).toBeVisible();
      await expect(createSubmit).toBeDisabled();

      // Tab through form controls and trigger accessible validation alert.
      await tabUntilFocused(page, slugInput);
      await page.keyboard.type("a11y-helper");

      await tabUntilFocused(page, nameInput);
      await page.keyboard.type("A11y Helper");

      await tabUntilFocused(page, tempInput);
      await page.keyboard.type("not-a-number");

      await tabUntilFocused(page, createSubmit);
      await expect(createSubmit).toBeEnabled();
      await page.keyboard.press("Enter");

      await expect(dialog.getByRole("alert")).toContainText(
        "Temperature must be a finite number."
      );

      // Fix temperature via keyboard and submit creation.
      await tempInput.fill("0.4");
      await tabUntilFocused(page, createSubmit);
      await page.keyboard.press("Enter");

      await expect(dialog.getByRole("status")).toContainText(
        'Created private agent "A11y Helper".'
      );
      const item = dialog.getByTestId("private-agent-item-a11y-helper");
      await expect(item).toBeVisible();

      // Keyboard-only Edit: verify disabled immutable Slug and status announcement.
      const editButton = item.getByRole("button", { name: "Edit" });
      await tabUntilFocused(page, editButton);
      await page.keyboard.press("Enter");

      await expect(dialog.getByLabel("Slug (immutable)")).toBeDisabled();
      const editNameInput = dialog.getByLabel("Name");
      await tabUntilFocused(page, editNameInput);
      await editNameInput.fill("A11y Helper Updated");

      const saveChangesButton = dialog.getByRole("button", {
        name: "Save Changes",
      });
      await tabUntilFocused(page, saveChangesButton);
      await page.keyboard.press("Enter");

      await expect(dialog.getByRole("status")).toContainText(
        'Updated "A11y Helper Updated" (v2).'
      );

      // Keyboard-only status toggle (Disable) and Delete confirmation.
      const disableButton = item.getByRole("button", { name: "Disable" });
      await tabUntilFocused(page, disableButton);
      await page.keyboard.press("Enter");
      await expect(dialog.getByRole("status")).toContainText(
        "A11y Helper Updated is now disabled (v3)."
      );

      const deleteButton = item.getByRole("button", { name: "Delete" });
      await tabUntilFocused(page, deleteButton);
      await page.keyboard.press("Enter");

      const confirmDeleteButton = item.getByRole("button", {
        name: "Confirm delete",
      });
      await tabUntilFocused(page, confirmDeleteButton);
      await page.keyboard.press("Enter");

      await expect(dialog.getByRole("status")).toContainText(
        'Deleted private agent "A11y Helper Updated".'
      );
      await expect(item).toHaveCount(0);
    } finally {
      await cleanupUserResources(request, email, password);
    }
  });

  test("supports keyboard agent selection, composer Shift+Enter/Enter, live-region streaming, and disabled selector states", async ({
    page,
    request,
  }) => {
    const email = uniqueEmail("a11y_chat");
    const password = "TestPassword123!";

    let releaseStreamGate!: () => void;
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
      await registerWorkspaceUser(page, "A11y Chat User", email, password);

      const newSelector = page.getByTestId("new-chat-agent-selector");
      await expect(newSelector).toContainText("General Assistant");
      const defaultAgentId = await newSelector.inputValue();
      expect(defaultAgentId).not.toBe(STANDARD_CHAT_VALUE);

      // Native keyboard selection on <select>: ArrowUp switches to Standard Chat, ArrowDown restores default.
      await newSelector.focus();
      await expect(newSelector).toBeFocused();
      await page.keyboard.press("ArrowUp");
      await expect(newSelector).toHaveValue(STANDARD_CHAT_VALUE);
      await page.keyboard.press("ArrowDown");
      await expect(newSelector).toHaveValue(defaultAgentId);

      // Composer Shift+Enter inserts newline without submitting; Enter submits.
      const composer = page.getByLabel("Message Nexa-AI");
      await composer.focus();
      await expect(composer).toBeFocused();
      await page.keyboard.type("First line");
      await page.keyboard.press("Shift+Enter");
      await page.keyboard.type("Second line");
      await expect(composer).toHaveValue("First line\nSecond line");
      await expect(page.getByTestId("message-bubble-user")).toHaveCount(0);

      interceptNextStream = true;
      await page.keyboard.press("Enter");

      // While streaming is active, verify aria-live="polite" and disabled conversation-agent-selector.
      const streamingBubble = page.getByTestId("streaming-assistant-bubble");
      await expect(streamingBubble).toBeVisible();
      await expect(streamingBubble).toHaveAttribute("aria-live", "polite");

      const convSelector = page.getByTestId("conversation-agent-selector");
      await expect(convSelector).toBeVisible();
      await expect(convSelector).toBeDisabled();

      releaseStreamGate();
      await expect(streamingBubble).not.toBeVisible({ timeout: 15_000 });
      await expect(convSelector).toBeEnabled();

      // Archive conversation and verify selector remains disabled in archived view.
      await page
        .getByRole("button", { name: /^Archive First line/i })
        .click();
      const archivedTab = page.getByRole("tab", { name: "Archived" });
      await archivedTab.click();
      await expect(archivedTab).toHaveAttribute("aria-selected", "true");
      await page.getByRole("button", { name: /^First line/i }).click();

      await expect(
        page.getByRole("button", { name: "Unarchive conversation" })
      ).toBeVisible();
      await expect(convSelector).toBeDisabled();
    } finally {
      releaseStreamGate();
      await page.unroute("**/api/v1/conversations/*/turns/stream");
      await cleanupUserResources(request, email, password);
    }
  });
});

test.describe("Phase 3.0c-2c-3c Mobile Responsiveness E2E", () => {
  test("maintains layout, drawer, agent selector, and PrivateAgentManager bounds across target viewports", async ({
    page,
    request,
  }) => {
    const email = uniqueEmail("responsive_matrix");
    const password = "TestPassword123!";
    const longAgentName =
      "Very Long Specialist Agent Name For Responsive Overflow Verification";

    const viewports = [
      { width: 320, height: 720, mobileDrawer: true },
      { width: 360, height: 800, mobileDrawer: true },
      { width: 390, height: 844, mobileDrawer: true },
      { width: 768, height: 1024, mobileDrawer: true },
      { width: 1280, height: 900, mobileDrawer: false },
    ] as const;

    try {
      await registerWorkspaceUser(page, "Responsive User", email, password);

      const token = await loginForApiToken(request, email, password);
      const createResp = await request.post("/api/v1/agents", {
        headers: { Authorization: `Bearer ${token}` },
        data: {
          slug: "long-named-responsive-agent",
          name: longAgentName,
          description:
            "Long agent description verifying safe wrapping inside narrow viewports without clipping or horizontal overflow.",
          system_instructions:
            "Provide structured, accurate answers. ".repeat(12),
        },
      });
      expect(createResp.status()).toBe(201);
      const createdAgent = (await createResp.json()) as { id: string };

      await page.reload();
      const newSelector = page.getByTestId("new-chat-agent-selector");
      await expect(newSelector).toContainText(longAgentName);

      for (const vp of viewports) {
        await page.setViewportSize({ width: vp.width, height: vp.height });

        // 1. Page-level horizontal overflow check.
        const pageDims = await page.evaluate(() => ({
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
        }));
        expect
          .soft(
            pageDims.scrollWidth,
            `horizontal overflow at ${vp.width}x${vp.height}`
          )
          .toBeLessThanOrEqual(pageDims.innerWidth);

        // 2. Sidebar drawer (< lg) vs persistent desktop sidebar (>= lg).
        const openDrawerBtn = page.getByRole("button", {
          name: "Open conversations",
        });
        const desktopSidebar = page.getByRole("complementary", {
          name: "Conversation history",
        });

        if (vp.mobileDrawer) {
          await expect(openDrawerBtn).toBeVisible();
          await expect(desktopSidebar).not.toBeVisible();

          await openDrawerBtn.click();
          const drawerDialog = page.getByRole("dialog", {
            name: "Conversation history",
          });
          await expect(drawerDialog).toBeVisible();
          const drawerBox = await drawerDialog.boundingBox();
          expect(drawerBox).not.toBeNull();
          expect(drawerBox!.width).toBeLessThanOrEqual(vp.width + 1);

          await expect(
            drawerDialog.getByRole("button", { name: "Manage Agents" })
          ).toBeVisible();
          await drawerDialog
            .getByRole("button", { name: "Close conversations" })
            .click();
          await expect(drawerDialog).not.toBeVisible();
        } else {
          await expect(openDrawerBtn).not.toBeVisible();
          await expect(desktopSidebar).toBeVisible();
        }

        // 3. Agent selector handles long agent name without horizontal overflow.
        await newSelector.selectOption(createdAgent.id);
        await expect(newSelector).toHaveValue(createdAgent.id);
        const selectorBox = await newSelector.boundingBox();
        expect(selectorBox).not.toBeNull();
        expect(selectorBox!.x).toBeGreaterThanOrEqual(0);
        expect(selectorBox!.x + selectorBox!.width).toBeLessThanOrEqual(
          vp.width + 1
        );

        const afterSelectDims = await page.evaluate(() => ({
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
        }));
        expect
          .soft(
            afterSelectDims.scrollWidth,
            `horizontal overflow after agent select at ${vp.width}x${vp.height}`
          )
          .toBeLessThanOrEqual(afterSelectDims.innerWidth);

        // 4. PrivateAgentManager dialog fits within viewport and scrolls internally.
        if (vp.mobileDrawer) {
          await openDrawerBtn.click();
          await page
            .getByRole("dialog", { name: "Conversation history" })
            .getByRole("button", { name: "Manage Agents" })
            .click();
        } else {
          await page.getByRole("button", { name: "Manage Agents" }).click();
        }

        const managerDialog = page.getByTestId("private-agent-manager-dialog");
        await expect(managerDialog).toBeVisible();
        const card = managerDialog.locator("div.max-h-\\[90vh\\]");
        const cardBox = await card.boundingBox();
        expect(cardBox).not.toBeNull();
        expect(cardBox!.x).toBeGreaterThanOrEqual(0);
        expect(cardBox!.y).toBeGreaterThanOrEqual(0);
        expect(cardBox!.x + cardBox!.width).toBeLessThanOrEqual(vp.width + 1);
        expect(cardBox!.y + cardBox!.height).toBeLessThanOrEqual(vp.height + 1);

        const closeBtn = managerDialog.getByRole("button", {
          name: "Close private agent manager",
        });
        await expect(closeBtn).toBeVisible();

        const agentItem = managerDialog.getByTestId(
          "private-agent-item-long-named-responsive-agent"
        );
        await expect(agentItem).toBeVisible();
        await agentItem.getByRole("button", { name: "Edit" }).click();

        const saveBtn = managerDialog.getByRole("button", {
          name: "Save Changes",
        });
        await saveBtn.scrollIntoViewIfNeeded();
        await expect(saveBtn).toBeVisible();
        const saveBox = await saveBtn.boundingBox();
        expect(saveBox).not.toBeNull();
        expect(saveBox!.x + saveBox!.width).toBeLessThanOrEqual(vp.width + 1);
        expect(saveBox!.y + saveBox!.height).toBeLessThanOrEqual(
          vp.height + 1
        );

        await page.keyboard.press("Escape");
        await expect(managerDialog).not.toBeVisible();
      }
    } finally {
      await cleanupUserResources(request, email, password);
    }
  });

  test("handles narrow 320x720 streaming, long unbroken URLs, fenced code blocks, and composer usability", async ({
    page,
    request,
  }) => {
    const email = uniqueEmail("responsive_stream");
    const password = "TestPassword123!";

    let releaseStreamGate!: () => void;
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

      // During active streaming at 320x720: Stop generation button must remain visible inside viewport, with no page overflow.
      const streamingBubble = page.getByTestId("streaming-assistant-bubble");
      await expect(streamingBubble).toBeVisible();

      const stopButton = page.getByRole("button", { name: "Stop generation" });
      await expect(stopButton).toBeVisible();
      const stopBox = await stopButton.boundingBox();
      expect(stopBox).not.toBeNull();
      expect(stopBox!.x).toBeGreaterThanOrEqual(0);
      expect(stopBox!.x + stopBox!.width).toBeLessThanOrEqual(321);
      expect
        .soft(stopBox!.y + stopBox!.height, "Stop generation within 720px height")
        .toBeLessThanOrEqual(721);

      const streamingOverflow = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      expect
        .soft(streamingOverflow.scrollWidth, "streaming scrollWidth <= 320")
        .toBeLessThanOrEqual(streamingOverflow.innerWidth);

      // Release stream and verify final persisted message renders long URL and code block without page overflow.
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
      expect
        .soft(postStreamOverflow.scrollWidth, "post-stream scrollWidth <= 320")
        .toBeLessThanOrEqual(postStreamOverflow.innerWidth);

      // Composer remains usable at 320x720 for follow-up turns.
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
