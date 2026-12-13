import { expect, test, type Page } from "@playwright/test";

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
