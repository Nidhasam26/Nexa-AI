import { expect, test, type Page } from "@playwright/test";

function uniqueEmail(prefix: string): string {
  const suffix = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  return `${prefix}_${suffix}@example.com`;
}

async function registerUser(page: Page, prefix: string): Promise<void> {
  const email = uniqueEmail(prefix);
  await page.goto("/chat");
  await expect(
    page.getByRole("heading", { name: "Conversational Workspace" })
  ).toBeVisible();
  await page.getByRole("tab", { name: "Create account" }).click();
  await page.getByLabel("Display name").fill("Grounding Tester");
  await page.getByLabel("Email address").fill(email);
  await page.getByLabel("Password").fill("Phase42a-Strong-Password-2026!");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(
    page.getByRole("heading", {
      name: "Query your knowledge base, rules, or documents.",
    })
  ).toBeVisible({ timeout: 15_000 });
}

function buildSseFrame(event: string, data: Record<string, unknown>): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

test.describe("Knowledge-Grounding Evidence Panel UI", () => {
  test("renders collapsed/expanded evidence, keyboard navigation, conflicts, truncation, semantic degradation, non-grounded parity, and streaming transition", async ({
    page,
  }) => {
    await registerUser(page, "grounding_ui");

    // Create a real conversation first, then use isolated Playwright route fixtures
    // to verify every grounding state deterministically without fabricating backend data.
    const convId = "11111111-1111-4111-8111-111111111111";
    const baseCreatedAt = "2026-12-14T12:00:00Z";

    const fixtureMessages = [
      // 1. Plain non-grounded assistant message -> must render ZERO grounding controls.
      {
        id: "22222222-2222-4222-8222-222222222201",
        conversation_id: convId,
        sender_user_id: "33333333-3333-4333-8333-333333333333",
        role: "user",
        content: "Plain message without grounding",
        sequence_number: 1,
        metadata: {},
        created_at: baseCreatedAt,
        updated_at: baseCreatedAt,
      },
      {
        id: "22222222-2222-4222-8222-222222222202",
        conversation_id: convId,
        sender_user_id: null,
        role: "assistant",
        content: "Plain assistant reply with no grounding metadata.",
        sequence_number: 2,
        metadata: {
          provider: "mock",
          model: "nexa-mock-v1",
          latency_ms: 42,
        },
        created_at: baseCreatedAt,
        updated_at: baseCreatedAt,
      },
      // 2. Grounded assistant message with verified, unverified, derived, flags, conflicts,
      //    truncation, and degraded semantic retrieval.
      {
        id: "22222222-2222-4222-8222-222222222203",
        conversation_id: convId,
        sender_user_id: "33333333-3333-4333-8333-333333333333",
        role: "user",
        content: "Evaluate billing-svc deployment readiness",
        sequence_number: 3,
        metadata: {},
        created_at: baseCreatedAt,
        updated_at: baseCreatedAt,
      },
      {
        id: "22222222-2222-4222-8222-222222222204",
        conversation_id: convId,
        sender_user_id: null,
        role: "assistant",
        content: "Grounded assessment for billing-svc.",
        sequence_number: 4,
        metadata: {
          provider: "mock",
          model: "nexa-mock-v1",
          latency_ms: 118,
          usage: { total_tokens: 96 },
          agent_slug: "ops-grounded",
          agent_version: 2,
          agent_scope: "user",
          knowledge_grounding: {
            enabled: true,
            status: "grounded",
            reasoning_complete: false,
            reasoning_truncated: true,
            termination_reason: "max_rule_evaluations",
            graph_truncated: true,
            semantic_available: false,
            semantic_degraded_reason: "unavailable",
            counts: {
              verified_facts: 2,
              unverified_facts: 1,
              derived_facts: 2,
              emitted_flags: 1,
              conflicts: 1,
              semantic_hits: 0,
            },
            fact_ids: [
              "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
              "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2",
            ],
            source_ids: ["bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"],
            rule_refs: ["critical-audit-rule@v1", "deploy-guard@v2"],
            flag_codes: ["deploy-hold"],
          },
        },
        created_at: baseCreatedAt,
        updated_at: baseCreatedAt,
      },
      // 3. Empty KB match state.
      {
        id: "22222222-2222-4222-8222-222222222207",
        conversation_id: convId,
        sender_user_id: null,
        role: "assistant",
        content: "No matching knowledge found.",
        sequence_number: 5,
        metadata: {
          provider: "mock",
          model: "nexa-mock-v1",
          knowledge_grounding: {
            enabled: true,
            status: "empty",
            reasoning_complete: true,
            reasoning_truncated: false,
            termination_reason: "fixpoint",
            graph_truncated: false,
            semantic_available: false,
            semantic_degraded_reason: "not_configured",
            counts: {
              verified_facts: 0,
              unverified_facts: 0,
              derived_facts: 0,
              emitted_flags: 0,
              conflicts: 0,
              semantic_hits: 0,
            },
            fact_ids: [],
            source_ids: [],
            rule_refs: [],
            flag_codes: [],
          },
        },
        created_at: baseCreatedAt,
        updated_at: baseCreatedAt,
      },
      // 4. Degraded grounding state.
      {
        id: "22222222-2222-4222-8222-222222222208",
        conversation_id: convId,
        sender_user_id: null,
        role: "assistant",
        content: "Degraded grounding fallback reply.",
        sequence_number: 6,
        metadata: {
          provider: "mock",
          model: "nexa-mock-v1",
          knowledge_grounding: {
            enabled: true,
            status: "degraded",
            reasoning_complete: false,
            reasoning_truncated: true,
            termination_reason: "error",
            graph_truncated: false,
            semantic_available: false,
            semantic_degraded_reason: "unavailable",
            counts: {
              verified_facts: 0,
              unverified_facts: 0,
              derived_facts: 0,
              emitted_flags: 0,
              conflicts: 0,
              semantic_hits: 0,
            },
            fact_ids: [],
            source_ids: [],
            rule_refs: [],
            flag_codes: [],
          },
        },
        created_at: baseCreatedAt,
        updated_at: baseCreatedAt,
      },
    ];

    await page.route("**/api/v1/conversations?*", async (route) => {
      if (route.request().method() === "GET") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            items: [
              {
                id: convId,
                owner_id: "33333333-3333-4333-8333-333333333333",
                title: "Knowledge Grounded Fixture",
                status: "active",
                last_message_at: baseCreatedAt,
                metadata: {},
                archived_at: null,
                deleted_at: null,
                created_at: baseCreatedAt,
                updated_at: baseCreatedAt,
              },
            ],
            total: 1,
            limit: 30,
            offset: 0,
          }),
        });
        return;
      }
      await route.continue();
    });

    await page.route(
      `**/api/v1/conversations/${convId}/messages?*`,
      async (route) => {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            items: fixtureMessages,
            total: fixtureMessages.length,
            limit: 100,
            offset: 0,
          }),
        });
      }
    );

    // Intercept authorized knowledge GET endpoints for lazy evidence resolution.
    let knowledgeFetchCount = 0;
    await page.route("**/api/v1/knowledge/**", async (route) => {
      knowledgeFetchCount += 1;
      const url = route.request().url();
      if (url.endsWith("/facts/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
            scope: "user",
            subject_entity_id: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee1",
            relation_id: "ffffffff-ffff-4fff-8fff-fffffffffff1",
            object_entity_id: null,
            object_value: "high",
            object_datatype: "string",
            polarity: "affirmed",
            confidence: 0.95,
            verification_status: "verified",
            status: "active",
            evidence: [{ source_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1" }],
          }),
        });
        return;
      }
      if (url.endsWith("/facts/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2")) {
        // Simulate deleted or inaccessible cross-user reference (404 anti-enumeration).
        await route.fulfill({
          status: 404,
          contentType: "application/json",
          body: JSON.stringify({ error: { code: "not_found", message: "Not found" } }),
        });
        return;
      }
      if (url.endsWith("/entities/eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee1")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            id: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee1",
            slug: "billing-svc",
            name: "Billing Service",
            status: "active",
          }),
        });
        return;
      }
      if (url.endsWith("/relations/ffffffff-ffff-4fff-8fff-fffffffffff1")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            id: "ffffffff-ffff-4fff-8fff-fffffffffff1",
            slug: "has-risk",
            name: "Has Risk",
            status: "active",
          }),
        });
        return;
      }
      if (url.endsWith("/sources/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1",
            scope: "user",
            source_type: "manual",
            title: "Production Risk Runbook",
            uri: "https://docs.example.com/risk-runbook",
            status: "archived",
          }),
        });
        return;
      }
      await route.fulfill({ status: 404, contentType: "application/json", body: "{}" });
    });

    // Reload to load the fixture conversation and select it.
    await page.reload();
    await page
      .getByRole("button", { name: "Knowledge Grounded Fixture", exact: true })
      .click();

    const assistantBubbles = page.getByTestId("message-bubble-assistant");
    await expect(assistantBubbles).toHaveCount(4);

    // First assistant message (no grounding metadata) has zero grounding controls.
    await expect(
      assistantBubbles.nth(0).getByTestId("knowledge-grounding-toggle")
    ).toHaveCount(0);

    // Empty KB match and degraded states keep default view clean (no epistemic/intent badges)
    // and surface honest empty/limitation sections only inside View reasoning.
    await expect(
      assistantBubbles.nth(2).getByTestId("epistemic-badge-insufficient")
    ).toHaveCount(0);
    await expect(
      assistantBubbles.nth(2).getByTestId("message-verification-badge")
    ).toHaveCount(0);

    const emptyToggle = assistantBubbles
      .nth(2)
      .getByTestId("knowledge-grounding-toggle");
    await expect(emptyToggle).toContainText("View reasoning");
    await emptyToggle.click();
    const emptyPanel = assistantBubbles.nth(2).getByTestId("knowledge-grounding-panel");
    await expect(emptyPanel.getByTestId("grounding-empty-notice")).toBeVisible();
    // Genuinely empty sections (Knowledge Used, Supporting Evidence, Unverified Info) stay hidden.
    await expect(emptyPanel.getByTestId("evidence-section-knowledge-used")).toHaveCount(0);
    await expect(emptyPanel.getByTestId("evidence-section-supporting-evidence")).toHaveCount(0);
    await expect(emptyPanel.getByTestId("evidence-section-unverified-information")).toHaveCount(0);
    await emptyToggle.click();

    const degradedToggle = assistantBubbles
      .nth(3)
      .getByTestId("knowledge-grounding-toggle");
    await expect(degradedToggle).toContainText("View reasoning");

    // Default view hides all noisy technical badges, epistemic chips, model/token/latency pills, and tool logs.
    await expect(
      assistantBubbles.nth(1).getByTestId("epistemic-badge-stored-fact")
    ).toHaveCount(0);
    await expect(
      assistantBubbles.nth(1).getByTestId("epistemic-badge-inferred")
    ).toHaveCount(0);
    await expect(
      assistantBubbles.nth(1).getByTestId("message-verification-badge")
    ).toHaveCount(0);
    await expect(
      assistantBubbles.nth(1).getByTestId("message-tool-executions")
    ).toHaveCount(0);

    // Second assistant message starts collapsed with aria-expanded="false" and subtle "View reasoning".
    const toggle = assistantBubbles
      .nth(1)
      .getByTestId("knowledge-grounding-toggle");
    await expect(toggle).toBeVisible();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    const controlsId = await toggle.getAttribute("aria-controls");
    expect(controlsId).toBeTruthy();
    await expect(
      assistantBubbles.nth(1).getByTestId("knowledge-grounding-panel")
    ).toHaveCount(0);
    await expect(toggle).toContainText("View reasoning");
    await expect(toggle).not.toContainText("Partial grounding");
    await expect(toggle).not.toContainText("2 verified");
    await expect(toggle).not.toContainText("1 unverified");
    await expect(toggle).not.toContainText("1 source");

    // Zero knowledge resolution fetches occur while evidence panels are collapsed.
    expect(knowledgeFetchCount).toBe(0);

    // Keyboard accessibility: focus toggle and expand with Enter.
    await toggle.focus();
    await page.keyboard.press("Enter");
    await expect(toggle).toHaveAttribute("aria-expanded", "true");

    const panel = assistantBubbles
      .nth(1)
      .getByTestId("knowledge-grounding-panel");
    await expect(panel).toBeVisible();
    await expect(panel).toHaveAttribute("id", controlsId!);

    // Verify lazy-resolved human-readable verified fact, archived source, and honest 404 reference.
    await expect(
      panel.getByTestId("grounding-resolved-verified-list")
    ).toContainText("Billing Service (billing-svc) — has-risk → high");
    await expect(
      panel.getByTestId("grounding-resolved-sources-list")
    ).toContainText("Production Risk Runbook");
    await expect(
      panel.getByTestId("grounding-resolved-sources-list")
    ).toContainText("Archived");
    await expect(
      panel.getByTestId("grounding-unresolved-references")
    ).toContainText("Deleted or inaccessible");

    // Verify conflicts alert, incomplete/truncated warning, semantic degradation, and categories.
    await expect(panel.getByTestId("grounding-conflicts-alert")).toContainText(
      "Unresolved knowledge conflicts detected"
    );
    await expect(panel.getByTestId("grounding-incomplete-warning")).toContainText(
      "Incomplete or bounded reasoning"
    );
    await expect(panel.getByTestId("grounding-incomplete-warning")).toContainText(
      "Stopped at rule evaluation limit"
    );
    await expect(panel.getByTestId("grounding-semantic-status")).toContainText(
      "Unavailable (degraded)"
    );
    await expect(panel.getByTestId("grounding-section-verified")).toContainText(
      "Verified stored knowledge"
    );
    await expect(
      panel.getByTestId("grounding-section-unverified")
    ).toContainText("Unverified stored records");
    await expect(panel.getByTestId("grounding-section-derived")).toContainText(
      "Rule-inferred · Provisional"
    );
    await expect(panel.getByTestId("grounding-section-flags")).toContainText(
      "deploy-hold"
    );
    await expect(panel.getByTestId("grounding-provenance-refs")).toContainText(
      "critical-audit-rule@v1"
    );
    await expect(panel.getByTestId("grounding-provenance-refs")).toContainText(
      "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"
    );
    await expect(panel.getByTestId("grounding-provenance-refs")).toContainText(
      "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
    );

    // Verify 5 structured collapsible sections (A–E) and activated rules.
    await expect(
      panel.getByTestId("evidence-section-knowledge-used")
    ).toContainText("A. Knowledge Used");
    await expect(
      panel.getByTestId("evidence-section-reasoning-process")
    ).toContainText("B. Reasoning Process");
    await expect(
      panel.getByTestId("evidence-activated-rules")
    ).toContainText("critical-audit-rule");
    await expect(
      panel.getByTestId("evidence-section-supporting-evidence")
    ).toContainText("C. Supporting Evidence");
    await expect(
      panel.getByTestId("evidence-section-unverified-information")
    ).toContainText("D. Unverified Information");
    await expect(
      panel.getByTestId("evidence-section-conflicts-limitations")
    ).toContainText("E. Conflicts & Limitations");

    // Verify section collapse/expand works cleanly via keyboard/click.
    const sectionATrigger = panel
      .getByTestId("evidence-section-knowledge-used")
      .locator("button")
      .first();
    await sectionATrigger.click();
    await expect(sectionATrigger).toHaveAttribute("aria-expanded", "false");
    await sectionATrigger.click();
    await expect(sectionATrigger).toHaveAttribute("aria-expanded", "true");

    // Copy button remains reachable while evidence panel is expanded.
    await expect(
      assistantBubbles.nth(1).getByRole("button", { name: "Copy" })
    ).toBeVisible();

    // Keyboard collapse with Space.
    await toggle.focus();
    await page.keyboard.press("Space");
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(panel).toHaveCount(0);

    // Streaming-to-completed transition: verify SSE stream delivers grounding on turn.completed.
    await page.route(
      `**/api/v1/conversations/${convId}/turns/stream`,
      async (route) => {
        const turnId = "44444444-4444-4444-8444-444444444444";
        const userMsg = {
          id: "22222222-2222-4222-8222-222222222205",
          conversation_id: convId,
          sender_user_id: "33333333-3333-4333-8333-333333333333",
          role: "user",
          content: "Stream grounded response",
          sequence_number: 5,
          metadata: {},
          created_at: baseCreatedAt,
          updated_at: baseCreatedAt,
        };
        const assistantMsg = {
          id: "22222222-2222-4222-8222-222222222206",
          conversation_id: convId,
          sender_user_id: null,
          role: "assistant",
          content: "Streamed grounded reply.",
          sequence_number: 6,
          metadata: {
            provider: "mock",
            model: "nexa-mock-v1",
            streamed: true,
            knowledge_grounding: {
              enabled: true,
              status: "grounded",
              reasoning_complete: true,
              reasoning_truncated: false,
              termination_reason: "fixpoint",
              graph_truncated: false,
              semantic_available: true,
              counts: {
                verified_facts: 1,
                unverified_facts: 0,
                derived_facts: 1,
                emitted_flags: 0,
                conflicts: 0,
                semantic_hits: 1,
              },
              fact_ids: ["cccccccc-cccc-4ccc-8ccc-ccccccccccc1"],
              source_ids: ["dddddddd-dddd-4ddd-8ddd-ddddddddddd1"],
              rule_refs: ["stream-rule@v1"],
              flag_codes: [],
            },
          },
          created_at: baseCreatedAt,
          updated_at: baseCreatedAt,
        };

        const body =
          buildSseFrame("turn.started", {
            turn_id: turnId,
            conversation_id: convId,
            user_message: userMsg,
            provider: "mock",
            model: "nexa-mock-v1",
            request_id: "req-stream-grounding",
          }) +
          buildSseFrame("message.delta", {
            turn_id: turnId,
            conversation_id: convId,
            index: 0,
            delta: "Streamed grounded reply.",
          }) +
          buildSseFrame("turn.completed", {
            turn_id: turnId,
            conversation_id: convId,
            user_message: userMsg,
            assistant_message: assistantMsg,
            provider: "mock",
            model: "nexa-mock-v1",
            finish_reason: "stop",
            usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 },
            latency_ms: 55,
            request_id: "req-stream-grounding",
          });

        await route.fulfill({
          status: 200,
          headers: {
            "Content-Type": "text/event-stream; charset=utf-8",
            "Cache-Control": "no-cache",
          },
          body,
        });
      }
    );

    await page.getByLabel("Message Nexa-AI").fill("Stream grounded response");
    await page.getByRole("button", { name: "Send message" }).click();

    await expect(assistantBubbles).toHaveCount(5);
    const streamedToggle = assistantBubbles
      .nth(4)
      .getByTestId("knowledge-grounding-toggle");
    await expect(streamedToggle).toBeVisible();
    await expect(streamedToggle).toHaveAttribute("aria-expanded", "false");
    await expect(streamedToggle).toContainText("View reasoning");
    await expect(streamedToggle).not.toContainText("Knowledge grounded");

    // Independent per-message state & responsive check: expanding message 1 leaves message 4 collapsed;
    // then expanding BOTH panels checks 320, 390, 768, 1280px with zero horizontal overflow.
    await toggle.click();
    await expect(toggle).toContainText("Hide reasoning");
    await expect(streamedToggle).toHaveAttribute("aria-expanded", "false");
    await expect(
      assistantBubbles.nth(1).getByTestId("knowledge-grounding-panel")
    ).toBeVisible();
    await streamedToggle.click();
    await expect(
      assistantBubbles.nth(4).getByTestId("knowledge-grounding-panel")
    ).toBeVisible();

    for (const [width, height] of [
      [320, 720],
      [390, 844],
      [768, 1024],
      [1280, 900],
    ] as const) {
      await page.setViewportSize({ width, height });
      const overflow = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.innerWidth);
      await expect(page.getByLabel("Message Nexa-AI")).toBeVisible();
    }
  });

  test("executes real unified grounded turn with live evidence resolution, preserves /agents configuration compatibility, and enforces cross-user isolation", async ({
    page,
    browser,
  }) => {
    await registerUser(page, "grounding_live_a");

    // 1. Verify legacy /agents page preserves PrivateAgentManager grounding configuration if visited directly.
    await page.goto("/agents");
    await page.getByRole("button", { name: "New Private Agent" }).click();

    const groundingCheckbox = page.getByTestId(
      "agent-knowledge-grounding-checkbox"
    );
    await expect(groundingCheckbox).not.toBeChecked();

    await page.getByLabel("Name").fill("Live Grounded Ops");
    await page.getByLabel("Slug").fill("live-grounded-ops");
    await page.getByLabel("System Instructions").fill("Use verified facts.");
    await groundingCheckbox.check();
    await expect(groundingCheckbox).toBeChecked();
    await page.getByRole("button", { name: "Create Agent" }).click();

    await expect(
      page.getByTestId("private-agent-grounded-badge-live-grounded-ops")
    ).toBeVisible();

    // Reopen Edit -> verify persisted checked state
    await page
      .getByTestId("private-agent-item-live-grounded-ops")
      .getByRole("button", { name: "Edit" })
      .click();
    await expect(groundingCheckbox).toBeChecked();
    await page.getByRole("button", { name: "Cancel" }).click();

    // 2. Return to unified /chat (no agent selection required) and seed real knowledge.
    await page.goto("/chat");
    await expect(
      page.getByTestId("header-unified-capability-pill")
    ).toBeVisible();
    // Acquire User A's in-memory session via silent refresh in page context.
    const seeded = await page.evaluate(async () => {
      const csrf = document.cookie
        .split(";")
        .map((c) => c.trim())
        .find((c) => c.startsWith("nexa_csrf_token="))
        ?.slice("nexa_csrf_token=".length);
      const refreshRes = await fetch("/api/v1/auth/refresh", {
        method: "POST",
        headers: { "X-CSRF-Token": csrf ? decodeURIComponent(csrf) : "" },
        credentials: "include",
      });
      const auth = (await refreshRes.json()) as { access_token: string };
      const headers = {
        Authorization: `Bearer ${auth.access_token}`,
        "Content-Type": "application/json",
      };
      const tag = Date.now().toString(36);
      const src = await (
        await fetch("/api/v1/knowledge/sources", {
          method: "POST",
          headers,
          body: JSON.stringify({
            source_type: "manual",
            title: `Live Runbook ${tag}`,
          }),
        })
      ).json();
      const ent = await (
        await fetch("/api/v1/knowledge/entities", {
          method: "POST",
          headers,
          body: JSON.stringify({
            slug: `live-checkout-${tag}`,
            name: "Live Checkout Service",
            entity_type: "service",
          }),
        })
      ).json();
      const rel = await (
        await fetch("/api/v1/knowledge/relations", {
          method: "POST",
          headers,
          body: JSON.stringify({
            slug: `live-tier-${tag}`,
            name: "Live Tier",
          }),
        })
      ).json();
      const fact = await (
        await fetch("/api/v1/knowledge/facts", {
          method: "POST",
          headers,
          body: JSON.stringify({
            subject_entity_id: ent.id,
            relation_id: rel.id,
            object_value: "tier-1",
            object_datatype: "string",
            verification_status: "verified",
            evidence: [{ source_id: src.id, locator: "sec-1" }],
          }),
        })
      ).json();
      return { tag, srcId: src.id as string, factId: fact.id as string };
    });

    // 4. Send a real turn in unified /chat mentioning the entity slug (auto-routed to knowledge).
    await page
      .getByLabel("Message Nexa-AI")
      .fill(`Check status of live-checkout-${seeded.tag}`);
    await page.getByRole("button", { name: "Send message" }).click();

    const assistantBubble = page.getByTestId("message-bubble-assistant").last();
    const toggle = assistantBubble.getByTestId("knowledge-grounding-toggle");
    await expect(toggle).toBeVisible({ timeout: 15_000 });
    await expect(toggle).toContainText("View reasoning");
    await expect(
      assistantBubble.getByTestId("knowledge-grounding-status")
    ).toHaveCount(0);

    // Expand -> real backend /api/v1/knowledge/* resolution populates human-readable fact & source,
    // while empty sections (Unverified Info, Conflicts & Limitations) stay hidden cleanly!
    await toggle.click();
    const panel = assistantBubble.getByTestId("knowledge-grounding-panel");
    await expect(
      panel.getByTestId("grounding-resolved-verified-list")
    ).toContainText(`Live Checkout Service (live-checkout-${seeded.tag})`, {
      timeout: 10_000,
    });
    await expect(
      panel.getByTestId("grounding-resolved-sources-list")
    ).toContainText(`Live Runbook ${seeded.tag}`);
    await expect(
      panel.getByTestId("evidence-section-unverified-information")
    ).toHaveCount(0);
    await expect(panel.getByTestId("grounding-conflicts-alert")).toHaveCount(0);
    await expect(panel.getByTestId("grounding-incomplete-warning")).toHaveCount(0);
    await expect(panel.getByTestId("grounding-empty-notice")).toHaveCount(0);
    if ((await panel.getByTestId("evidence-section-conflicts-limitations").count()) > 0) {
      await expect(panel.getByTestId("grounding-semantic-unavailable")).toBeVisible();
    }

    // 5. Cross-user isolation: User B gets 404 anti-enumeration on User A's fact & source.
    const ctxB = await browser.newContext();
    const pageB = await ctxB.newPage();
    try {
      await registerUser(pageB, "grounding_live_b");
      const crossUserStatuses = await pageB.evaluate(
        async ({ factId, srcId }) => {
          const csrf = document.cookie
            .split(";")
            .map((c) => c.trim())
            .find((c) => c.startsWith("nexa_csrf_token="))
            ?.slice("nexa_csrf_token=".length);
          const refreshRes = await fetch("/api/v1/auth/refresh", {
            method: "POST",
            headers: { "X-CSRF-Token": csrf ? decodeURIComponent(csrf) : "" },
            credentials: "include",
          });
          const auth = (await refreshRes.json()) as { access_token: string };
          const headers = { Authorization: `Bearer ${auth.access_token}` };
          const fRes = await fetch(`/api/v1/knowledge/facts/${factId}`, {
            headers,
          });
          const sRes = await fetch(`/api/v1/knowledge/sources/${srcId}`, {
            headers,
          });
          return { factStatus: fRes.status, sourceStatus: sRes.status };
        },
        { factId: seeded.factId, srcId: seeded.srcId }
      );
      expect(crossUserStatuses.factStatus).toBe(404);
      expect(crossUserStatuses.sourceStatus).toBe(404);
    } finally {
      await ctxB.close();
    }
  });

  test("executes complete Company Departments demo scenario through real backend, rules, tools, and persistent evidence UI", async ({
    page,
  }) => {
    await registerUser(page, "demo_departments");

    const demoData = await page.evaluate(async () => {
      const csrf = document.cookie
        .split(";")
        .map((c) => c.trim())
        .find((c) => c.startsWith("nexa_csrf_token="))
        ?.slice("nexa_csrf_token=".length);
      const refreshRes = await fetch("/api/v1/auth/refresh", {
        method: "POST",
        headers: { "X-CSRF-Token": csrf ? decodeURIComponent(csrf) : "" },
        credentials: "include",
      });
      const auth = (await refreshRes.json()) as { access_token: string };
      const headers = {
        Authorization: `Bearer ${auth.access_token}`,
        "Content-Type": "application/json",
      };
      const tag = Date.now().toString(36);

      // 1. Acquire Company Departments structured knowledge bundle
      const bundle = {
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
          },
          {
            subject_slug: "finance",
            relation_slug: "employee-count",
            object_value: "10",
            object_datatype: "number",
            verification_status: "verified",
          },
          {
            subject_slug: "hr",
            relation_slug: "employee-count",
            object_value: "5",
            object_datatype: "number",
            verification_status: "verified",
          },
        ],
      };
      const acqRes = await fetch("/api/v1/knowledge/acquire/json-bundle", {
        method: "POST",
        headers,
        body: JSON.stringify({
          title: `Company Organization Handbook ${tag}`,
          raw_json: JSON.stringify(bundle),
        }),
      });
      if (!acqRes.ok) {
        throw new Error(`acquire failed: ${acqRes.status}`);
      }
      const acq = (await acqRes.json()) as { source: { id: string } };
      const sourceId = acq.source.id;

      // 2. Create deterministic Large-department rule (> 20 employees)
      const ruleRes = await fetch("/api/v1/knowledge/rules", {
        method: "POST",
        headers,
        body: JSON.stringify({
          slug: `large-dept-${tag}`,
          name: "Large Department Classification",
          condition: {
            node_type: "and",
            children: [
              {
                node_type: "fact_pattern",
                subject: { kind: "var", name: "?d" },
                relation_slug: "employee-count",
                object: { kind: "var", name: "?n" },
              },
              {
                node_type: "comparison",
                left: { kind: "var", name: "?n" },
                operator: "gt",
                right: { kind: "literal", value: "20", datatype: "number" },
              },
            ],
          },
          conclusions: [
            {
              conclusion_type: "assert_fact",
              subject: { kind: "var", name: "?d" },
              relation_slug: "classified-as",
              object: { kind: "entity_ref", entity_slug: "large" },
            },
            {
              conclusion_type: "emit_flag",
              flag_code: "large-department",
              target: { kind: "var", name: "?d" },
              severity: "info",
              message_template: "?d exceeds 20 employees",
            },
          ],
          source_id: sourceId,
        }),
      });
      if (!ruleRes.ok) {
        throw new Error(`rule create failed: ${ruleRes.status}`);
      }

      return { tag };
    });

    await page.reload();

    await page
      .getByLabel("Message Nexa-AI")
      .fill("Check Engineering and see which departments exceed 20 employees");
    await page.getByRole("button", { name: "Send message" }).click();

    const assistantBubble = page.getByTestId("message-bubble-assistant").last();
    const toggle = assistantBubble.getByTestId("knowledge-grounding-toggle");
    await expect(toggle).toBeVisible({ timeout: 15_000 });
    await expect(toggle).toContainText("View reasoning");

    // Conversation header shows unified capability pill without model/token clutter
    await expect(
      page.getByTestId("header-unified-capability-pill")
    ).toBeVisible();
    await expect(
      assistantBubble.getByTestId("message-tool-executions")
    ).toHaveCount(0);

    // Expand reasoning -> activated rules, tools executed, derived/flag/verified/source items!
    await toggle.click();
    const panel = assistantBubble.getByTestId("knowledge-grounding-panel");
    await expect(panel.getByTestId("reasoning-tools-used")).toContainText(
      "Searched Knowledge Entities"
    );
    await expect(panel.getByTestId("reasoning-tools-used")).toContainText(
      "Ran Deterministic Reasoning"
    );
    const activitySteps = panel.getByTestId("grounding-activity-steps");
    await expect(activitySteps).toContainText("Searched relevant knowledge");
    await expect(activitySteps).toContainText(
      "Applied rules & deterministic inference"
    );
    await expect(activitySteps).toContainText("Used authorized read-only tools");
    await expect(activitySteps).toContainText("Ran Deterministic Reasoning");
    await expect(
      panel.getByTestId("grounding-derived-summaries-list")
    ).toContainText("Engineering (engineering) --[classified-as]--> Large (large)");
    await expect(
      panel.getByTestId("grounding-flag-summaries-list")
    ).toContainText("large-department");
    await expect(
      panel.getByTestId("grounding-resolved-verified-list")
    ).toContainText("Engineering — employee-count → 25", { timeout: 10_000 });
    await expect(
      panel.getByTestId("grounding-resolved-sources-list")
    ).toContainText(`Company Organization Handbook ${demoData.tag}`);

    // Open Agent & Knowledge Context inspector drawer and verify live agent capabilities & evidence
    const toggleContextBtn = page.getByTestId("toggle-context-panel");
    await toggleContextBtn.click();
    const contextDrawer = page.getByTestId("agent-context-drawer");
    await expect(contextDrawer).toBeVisible();
    await expect(contextDrawer).toContainText("Nexa-AI Intelligent Assistant");
    await expect(contextDrawer).toContainText("Knowledge Grounding");
    await expect(contextDrawer).toContainText("Active");
    await expect(contextDrawer).toContainText("Ran Deterministic Reasoning");
    await contextDrawer
      .getByRole("button", { name: "Close intelligence and evidence context" })
      .click();
    await expect(contextDrawer).toBeHidden();

    // Reload page -> persisted conversation retains collapsed View reasoning and evidence after expanding!
    await page.reload();
    const reloadedBubble = page.getByTestId("message-bubble-assistant").last();
    await expect(
      reloadedBubble.getByTestId("knowledge-grounding-toggle")
    ).toContainText("View reasoning", { timeout: 15_000 });
    await reloadedBubble.getByTestId("knowledge-grounding-toggle").click();
    await expect(
      reloadedBubble.getByTestId("knowledge-grounding-panel")
    ).toContainText("Engineering (engineering) --[classified-as]--> Large (large)");
  });
});
