import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { describe, it } from "node:test";
import ts from "typescript";
import {
  MAX_PROXY_BODY_BYTES,
  PayloadTooLargeError,
  readBoundedRequestBody,
} from "../../src/lib/proxyBody.ts";
import {
  buildContentSecurityPolicy,
  buildFrontendHstsHeader,
  classifyProxyRoute,
  computeProxyDeadlines,
  computeRemainingDeadlineMs,
  createProxyPassThroughStream,
  generateCspNonce,
  isAllowedApiNamespace,
  resolveProxyForwardedFor,
  resolveProxyRequestId,
  shouldEmitFrontendHsts,
} from "../../src/lib/proxyHelpers.ts";
import {
  createSingleFlightRunner,
  readCookieValue,
  readCsrfToken,
} from "../../src/lib/sessionHelpers.ts";
import {
  consumeSseReader,
  createSseBufferParser,
  parseSseFrame,
} from "../../src/lib/sseParser.ts";
import type { AgentExecutionProvenance, AgentResponse } from "../../src/types/agent";
import type { Conversation, Message, TurnStreamEvent } from "../../src/types/chat";

function loadTsxModule<T extends Record<string, unknown>>(relativePath: string): T {
  const fullPath = resolve(process.cwd(), relativePath);
  const source = readFileSync(fullPath, "utf-8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} as T };
  const nodeRequire = createRequire(fullPath);
  const fn = new Function("exports", "module", "require", outputText);
  fn(mod.exports, mod, nodeRequire);
  return mod.exports;
}

function loadAliasTsModule<T extends Record<string, unknown>>(
  relativePath: string,
  moduleCache: Map<string, Record<string, unknown>>
): T {
  const fullPath = resolve(process.cwd(), relativePath);
  const cached = moduleCache.get(fullPath);
  if (cached) {
    return cached as T;
  }

  const source = readFileSync(fullPath, "utf-8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
  });

  const mod = { exports: {} as Record<string, unknown> };
  moduleCache.set(fullPath, mod.exports);

  const nodeRequire = createRequire(fullPath);
  const customRequire = (specifier: string): unknown => {
    if (specifier.startsWith("@/")) {
      const baseTarget = resolve(process.cwd(), "src", specifier.slice(2));
      const candidate =
        existsSync(baseTarget)
          ? baseTarget
          : existsSync(`${baseTarget}.ts`)
            ? `${baseTarget}.ts`
            : `${baseTarget}.tsx`;
      return loadAliasTsModule(candidate, moduleCache);
    }
    return nodeRequire(specifier);
  };

  const fn = new Function("exports", "module", "require", outputText);
  fn(mod.exports, mod, customRequire);
  return mod.exports as T;
}

function makeStreamReader(chunks: Uint8Array[]): ReadableStreamDefaultReader<Uint8Array> {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk);
      }
      controller.close();
    },
  });
  return stream.getReader();
}

describe("SSE frame & stream parser", () => {
  it("parses complete turn.started -> delta -> heartbeat -> turn.completed sequence", async () => {
    const encoder = new TextEncoder();
    const ssePayload = [
      'event: turn.started\ndata: {"turn_id":"t1","conversation_id":"c1","user_message":{"id":"u1","conversation_id":"c1","sender_user_id":"s1","role":"user","content":"Hi","sequence_number":1,"metadata":{},"created_at":"2026-01-01T00:00:00Z","updated_at":"2026-01-01T00:00:00Z"},"provider":"mock","model":"nexa-mock-v1","request_id":"req-1"}\n\n',
      'event: message.delta\ndata: {"turn_id":"t1","conversation_id":"c1","index":0,"delta":"Hello "}\n\n',
      ": heartbeat\n\n",
      'event: message.delta\ndata: {"turn_id":"t1","conversation_id":"c1","index":1,"delta":"world!"}\n\n',
      'event: turn.completed\ndata: {"turn_id":"t1","conversation_id":"c1","user_message":{"id":"u1","conversation_id":"c1","sender_user_id":"s1","role":"user","content":"Hi","sequence_number":1,"metadata":{},"created_at":"2026-01-01T00:00:00Z","updated_at":"2026-01-01T00:00:00Z"},"assistant_message":{"id":"a1","conversation_id":"c1","sender_user_id":null,"role":"assistant","content":"Hello world!","sequence_number":2,"metadata":{"provider":"mock","model":"nexa-mock-v1"},"created_at":"2026-01-01T00:00:01Z","updated_at":"2026-01-01T00:00:01Z"},"provider":"mock","model":"nexa-mock-v1","finish_reason":"stop","usage":{"prompt_tokens":5,"completion_tokens":3,"total_tokens":8},"latency_ms":12.5,"request_id":"req-1"}\n\n',
    ].join("");

    const bytes = encoder.encode(ssePayload);
    // Slice into arbitrary small chunks to stress boundary reassembly.
    const chunks: Uint8Array[] = [];
    for (let offset = 0; offset < bytes.length; offset += 17) {
      chunks.push(bytes.subarray(offset, offset + 17));
    }

    const events: TurnStreamEvent[] = [];
    const result = await consumeSseReader(makeStreamReader(chunks), (ev) =>
      events.push(ev)
    );

    assert.equal(result.terminalEvent, "completed");
    assert.deepEqual(
      events.map((e) => e.event),
      [
        "turn.started",
        "message.delta",
        "heartbeat",
        "message.delta",
        "turn.completed",
      ]
    );
    const deltas = events
      .filter((e) => e.event === "message.delta")
      .map((e) => e.delta)
      .join("");
    assert.equal(deltas, "Hello world!");
  });

  it("reassembles multi-byte UTF-8 characters split across chunks and CRLF boundaries", async () => {
    const encoder = new TextEncoder();
    const frame =
      'event: message.delta\r\ndata: {"turn_id":"t1","conversation_id":"c1","index":0,"delta":"Rocket 🚀 & café"}\r\n\r\n';
    const raw = encoder.encode(frame);
    // Split directly inside the 4-byte rocket emoji and between \r and \n.
    const rocketIdx = raw.indexOf(0xf0);
    const crlfIdx = raw.indexOf(0x0d);
    const chunks = [
      raw.subarray(0, crlfIdx + 1),
      raw.subarray(crlfIdx + 1, rocketIdx + 2),
      raw.subarray(rocketIdx + 2),
    ];

    const events: TurnStreamEvent[] = [];
    const result = await consumeSseReader(makeStreamReader(chunks), (ev) =>
      events.push(ev)
    );

    assert.equal(result.terminalEvent, null);
    assert.equal(events.length, 1);
    assert.equal(events[0].event, "message.delta");
    if (events[0].event === "message.delta") {
      assert.equal(events[0].delta, "Rocket 🚀 & café");
    }
  });

  it("handles turn.cancelled, turn.error, and safely ignores malformed JSON or unknown events", () => {
    const events: TurnStreamEvent[] = [];
    const parser = createSseBufferParser((ev) => events.push(ev));

    parser.push("event: message.delta\ndata: {not-valid-json}\n\n");
    parser.push('event: unknown.event\ndata: {"foo":"bar"}\n\n');
    parser.push(
      'event: turn.cancelled\ndata: {"turn_id":"t2","conversation_id":"c1","user_message_id":"u2","reason":"user_cancelled","request_id":"req-2"}\n\n'
    );
    parser.push(
      'event: turn.error\ndata: {"turn_id":"t3","conversation_id":"c1","code":"inference_timeout","message":"Timed out","retryable":true,"user_message_id":"u3","details":{"provider":"gemini"},"request_id":"req-3"}\n\n'
    );
    parser.flush();

    assert.equal(events.length, 2);
    assert.equal(events[0].event, "turn.cancelled");
    assert.equal(events[1].event, "turn.error");
    if (events[1].event === "turn.error") {
      assert.equal(events[1].retryable, true);
      assert.equal(events[1].code, "inference_timeout");
      assert.equal(events[1].request_id, "req-3");
    }
  });

  it("parses multi-line data frames cleanly", () => {
    const parsed = parseSseFrame(
      'event: turn.cancelled\ndata: {"turn_id":"t9",\ndata: "conversation_id":"c9","user_message_id":"u9","reason":"server_shutdown","request_id":null}'
    );
    assert.ok(parsed);
    assert.equal(parsed.event, "turn.cancelled");
    if (parsed.event === "turn.cancelled") {
      assert.equal(parsed.reason, "server_shutdown");
    }
  });
});

describe("CSRF cookie reader & single-flight refresh runner", () => {
  it("extracts nexa_csrf_token cleanly from document cookie strings", () => {
    assert.equal(
      readCsrfToken("theme=dark; nexa_csrf_token=abc%2B123_xyz; foo=bar"),
      "abc+123_xyz"
    );
    assert.equal(readCsrfToken("other=value"), null);
    assert.equal(readCookieValue("empty", "empty="), null);
  });

  it("coalesces concurrent refresh invocations into a single in-flight promise", async () => {
    let callCount = 0;
    const singleFlight = createSingleFlightRunner(async () => {
      callCount += 1;
      await new Promise((resolve) => setTimeout(resolve, 25));
      return `token-${callCount}`;
    });

    const results = await Promise.all([
      singleFlight(),
      singleFlight(),
      singleFlight(),
      singleFlight(),
      singleFlight(),
    ]);

    assert.equal(callCount, 1);
    assert.deepEqual(results, [
      "token-1",
      "token-1",
      "token-1",
      "token-1",
      "token-1",
    ]);

    // Subsequent call after completion triggers a fresh execution.
    const nextToken = await singleFlight();
    assert.equal(callCount, 2);
    assert.equal(nextToken, "token-2");
  });

  it("resets cleanly if an in-flight refresh rejects", async () => {
    let attempt = 0;
    const singleFlight = createSingleFlightRunner(async () => {
      attempt += 1;
      if (attempt === 1) {
        throw new Error("transient failure");
      }
      return "recovered";
    });

    await assert.rejects(
      () => Promise.all([singleFlight(), singleFlight()]),
      /transient failure/
    );
    assert.equal(attempt, 1);
    assert.equal(await singleFlight(), "recovered");
    assert.equal(attempt, 2);
  });
});

describe("Next.js proxy bounded request body reader (M3)", () => {
  it("reads normal multi-chunk request bodies within the 1 MiB limit", async () => {
    const encoder = new TextEncoder();
    const part1 = encoder.encode('{"content":"hello ');
    const part2 = encoder.encode('world"}');
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(part1);
        controller.enqueue(part2);
        controller.close();
      },
    });

    const bytes = await readBoundedRequestBody(
      {
        headers: new Headers({
          "content-length": String(part1.byteLength + part2.byteLength),
        }),
        body: stream,
      },
      MAX_PROXY_BODY_BYTES
    );

    assert.ok(bytes);
    assert.equal(new TextDecoder().decode(bytes), '{"content":"hello world"}');
  });

  it("rejects oversized Content-Length immediately without reading body chunks", async () => {
    let chunksPulled = 0;
    let cancelled = false;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        chunksPulled += 1;
        controller.enqueue(new Uint8Array(64));
      },
      cancel() {
        cancelled = true;
      },
    });

    await assert.rejects(
      () =>
        readBoundedRequestBody(
          {
            headers: new Headers({
              "content-length": String(MAX_PROXY_BODY_BYTES + 1),
            }),
            body: stream,
          },
          MAX_PROXY_BODY_BYTES
        ),
      (err: unknown) =>
        err instanceof PayloadTooLargeError &&
        err.maxBytes === MAX_PROXY_BODY_BYTES
    );
    assert.equal(chunksPulled, 0);
    assert.equal(cancelled, true);
  });

  it("rejects oversized chunked/streamed bodies without Content-Length and stops reading early", async () => {
    const maxBytes = 1024;
    let chunksPulled = 0;
    let cancelled = false;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        chunksPulled += 1;
        // Stream 10 chunks of 512 bytes (5 KiB total) if not aborted early.
        if (chunksPulled <= 10) {
          controller.enqueue(new Uint8Array(512));
        } else {
          controller.close();
        }
      },
      cancel() {
        cancelled = true;
      },
    });

    await assert.rejects(
      () =>
        readBoundedRequestBody(
          {
            headers: new Headers(),
            body: stream,
          },
          maxBytes
        ),
      (err: unknown) =>
        err instanceof PayloadTooLargeError && err.maxBytes === maxBytes
    );
    // Must stop on the 3rd chunk (1536 > 1024) rather than buffering all 10 chunks.
    assert.ok(chunksPulled <= 4, `expected early abort, got ${chunksPulled} pulls`);
    assert.equal(cancelled, true);
  });
});

describe("Phase 2.5a proxy hardening, HSTS policy & absolute deadlines", () => {
  it("enforces /api/v1 namespace allowlist, safe X-Request-ID, and opt-in X-Forwarded-For", () => {
    for (const allowed of ["auth", "users", "agents", "conversations", "health", "system"]) {
      assert.equal(isAllowedApiNamespace(allowed), true);
    }
    for (const blocked of ["unknown", "internal", "docs", "admin", "", undefined]) {
      assert.equal(isAllowedApiNamespace(blocked), false);
    }

    assert.equal(resolveProxyRequestId("req-valid_123.abc"), "req-valid_123.abc");
    const generated = resolveProxyRequestId("bad header\r\nInjected: 1");
    assert.match(generated, /^[0-9a-f-]{36}$/i);
    assert.match(resolveProxyRequestId(null), /^[0-9a-f-]{36}$/i);

    assert.equal(resolveProxyForwardedFor("203.0.113.10", false), null);
    assert.equal(resolveProxyForwardedFor("203.0.113.10, 10.0.0.1", true), "203.0.113.10, 10.0.0.1");
    assert.equal(resolveProxyForwardedFor("   ", true), null);
  });

  it("evaluates runtime HTTPS-conditional HSTS strictly", () => {
    assert.equal(
      shouldEmitFrontendHsts({
        enabled: false,
        protocol: "https:",
        trustProxyProto: true,
        forwardedProto: "https",
      }),
      false
    );
    assert.equal(
      shouldEmitFrontendHsts({
        enabled: true,
        protocol: "http:",
        trustProxyProto: false,
        forwardedProto: "https",
      }),
      false
    );
    assert.equal(
      shouldEmitFrontendHsts({
        enabled: true,
        protocol: "https:",
        trustProxyProto: false,
        forwardedProto: null,
      }),
      true
    );
    assert.equal(
      shouldEmitFrontendHsts({
        enabled: true,
        protocol: "http:",
        trustProxyProto: true,
        forwardedProto: "https, http",
      }),
      true
    );
    assert.equal(
      shouldEmitFrontendHsts({
        enabled: true,
        protocol: "http:",
        trustProxyProto: true,
        forwardedProto: "http",
      }),
      false
    );
    assert.equal(
      buildFrontendHstsHeader(31_536_000),
      "max-age=31536000; includeSubDomains"
    );

    const n1 = generateCspNonce();
    const n2 = generateCspNonce();
    assert.notEqual(n1, n2);
    assert.match(n1, /^[A-Za-z0-9+/=]{20,}$/);

    const prodCsp = buildContentSecurityPolicy({ isProduction: true, nonce: n1 });
    assert.ok(prodCsp.includes(`script-src 'self' 'nonce-${n1}' 'strict-dynamic'`));
    assert.ok(!prodCsp.includes("'unsafe-eval'"));
    assert.ok(!/script-src[^;]*'unsafe-inline'/.test(prodCsp));

    const devCsp = buildContentSecurityPolicy({ isProduction: false, nonce: n1 });
    assert.ok(devCsp.includes("'unsafe-eval'"));
  });

  it("classifies routes and computes single absolute non-restarting deadlines", () => {
    const config = {
      connectTimeoutMs: 15_000,
      apiTimeoutMs: 30_000,
      turnTimeoutMs: 125_000,
    };
    assert.equal(classifyProxyRoute("GET", ["conversations"]), "ordinary");
    assert.equal(
      classifyProxyRoute("POST", ["conversations", "c1", "turns"]),
      "turn"
    );
    assert.equal(
      classifyProxyRoute("POST", ["conversations", "c1", "turns", "stream"]),
      "sse"
    );

    const ordinaryPlan = computeProxyDeadlines("ordinary", 1_000, config);
    assert.equal(ordinaryPlan.headerWaitMs, 15_000);
    assert.equal(ordinaryPlan.nonSseDeadlineAt, 31_000);
    // If headers took 10s, remaining body budget is 20s (never restarted to 30s).
    assert.equal(computeRemainingDeadlineMs(ordinaryPlan.nonSseDeadlineAt, 11_000), 20_000);

    const turnPlan = computeProxyDeadlines("turn", 1_000, config);
    assert.equal(turnPlan.headerWaitMs, 125_000);
    assert.equal(turnPlan.nonSseDeadlineAt, 126_000);
    assert.equal(computeRemainingDeadlineMs(turnPlan.nonSseDeadlineAt, 101_000), 25_000);

    const ssePlan = computeProxyDeadlines("sse", 1_000, config);
    assert.equal(ssePlan.headerWaitMs, 15_000);
    assert.equal(ssePlan.nonSseDeadlineAt, 31_000);
  });

  it("aborts stalled non-SSE response bodies (ordinary & turn) at remaining deadline and errors downstream JSON parsing", async () => {
    const encoder = new TextEncoder();
    const upstreamController = new AbortController();
    let timeoutLoggedElapsed: number | null = null;
    let cleanupCount = 0;

    // Upstream sends partial JSON chunk then stalls indefinitely.
    const stalledUpstream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode('{"partial":'));
      },
    });

    const startedAt = Date.now() - 10;
    const passThrough = createProxyPassThroughStream({
      upstreamBody: stalledUpstream,
      upstreamController,
      bodyRemainingMs: 40,
      startedAt,
      onCleanup: () => {
        cleanupCount += 1;
      },
      onBodyTimeout: (elapsedMs) => {
        timeoutLoggedElapsed = elapsedMs;
      },
    });

    const response = new Response(passThrough, {
      status: 200,
      headers: { "content-type": "application/json" },
    });

    await assert.rejects(() => response.json(), /Upstream response body timed out/);
    assert.equal(upstreamController.signal.aborted, true);
    assert.equal(cleanupCount, 1);
    assert.ok(timeoutLoggedElapsed !== null && timeoutLoggedElapsed >= 40);
  });

  it("completes fast non-SSE bodies cleanly and clears body timer without firing timeout", async () => {
    const encoder = new TextEncoder();
    const upstreamController = new AbortController();
    let timedOut = false;
    let cleanupCount = 0;

    const fastUpstream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode('{"ok":true}'));
        controller.close();
      },
    });

    const passThrough = createProxyPassThroughStream({
      upstreamBody: fastUpstream,
      upstreamController,
      bodyRemainingMs: 200,
      startedAt: Date.now(),
      onCleanup: () => {
        cleanupCount += 1;
      },
      onBodyTimeout: () => {
        timedOut = true;
      },
    });

    const payload = await new Response(passThrough, {
      status: 200,
      headers: { "content-type": "application/json" },
    }).json();

    assert.deepEqual(payload, { ok: true });
    assert.equal(timedOut, false);
    assert.equal(cleanupCount, 1);
    assert.equal(upstreamController.signal.aborted, false);
  });

  it("exempts SSE pass-through streams from body timeout and propagates downstream cancel to upstream", async () => {
    const encoder = new TextEncoder();
    const upstreamController = new AbortController();
    let timedOut = false;
    let cleanupCount = 0;
    let upstreamCancelled = false;

    const sseUpstream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode(": heartbeat\n\n"));
        setTimeout(() => {
          if (!upstreamController.signal.aborted) {
            try {
              controller.enqueue(encoder.encode("event: message.delta\ndata: {}\n\n"));
            } catch {
              // Ignore if cancelled.
            }
          }
        }, 60);
      },
      cancel() {
        upstreamCancelled = true;
      },
    });

    const passThrough = createProxyPassThroughStream({
      upstreamBody: sseUpstream,
      upstreamController,
      bodyRemainingMs: null,
      startedAt: Date.now(),
      onCleanup: () => {
        cleanupCount += 1;
      },
      onBodyTimeout: () => {
        timedOut = true;
      },
    });

    const reader = passThrough.getReader();
    const first = await reader.read();
    assert.equal(first.done, false);
    assert.equal(new TextDecoder().decode(first.value), ": heartbeat\n\n");

    // Wait past 60ms (longer than a short 40ms ordinary budget) and verify second chunk arrives.
    const second = await reader.read();
    assert.equal(second.done, false);
    assert.equal(
      new TextDecoder().decode(second.value),
      "event: message.delta\ndata: {}\n\n"
    );

    // Downstream cancel aborts upstream controller, cancels upstream reader, and runs cleanup.
    await reader.cancel();
    assert.equal(upstreamController.signal.aborted, true);
    assert.equal(upstreamCancelled, true);
    assert.equal(timedOut, false);
    assert.equal(cleanupCount, 1);
  });
});

describe("Phase 3.0c-2a agent proxy routes & type contracts", () => {
  it("classifies agent and conversation-binding endpoints as ordinary routes", () => {
    assert.equal(classifyProxyRoute("GET", ["agents"]), "ordinary");
    assert.equal(classifyProxyRoute("POST", ["agents", "system"]), "ordinary");
    assert.equal(
      classifyProxyRoute("POST", ["agents", "system", "00000000-0000-0000-0000-000000000001", "set-default"]),
      "ordinary"
    );
    assert.equal(
      classifyProxyRoute("PATCH", ["conversations", "00000000-0000-0000-0000-000000000002", "agent"]),
      "ordinary"
    );
  });

  it("supports legacy conversations without agent fields and deleted-agent historical summaries", () => {
    const legacyConversation: Conversation = {
      id: "conv-legacy",
      owner_id: "user-1",
      title: "Legacy chat",
      status: "active",
      last_message_at: null,
      metadata: {},
      archived_at: null,
      deleted_at: null,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    };
    assert.equal(legacyConversation.agent_id, undefined);
    assert.equal(legacyConversation.agent, undefined);

    const boundConversation: Conversation = {
      ...legacyConversation,
      id: "conv-bound",
      agent_id: "agent-1",
      agent: {
        id: "agent-1",
        slug: "removed-helper",
        name: "Removed Helper",
        scope: "user",
        status: "deleted",
        version: 3,
        is_default: false,
        is_builtin: false,
      },
    };
    assert.equal(boundConversation.agent?.status, "deleted");

    const sampleProvenance: AgentExecutionProvenance = {
      agent_id: "agent-1",
      agent_slug: "general-assistant",
      agent_version: 1,
      agent_scope: "system",
    };
    const sampleAgent: Pick<AgentResponse, "id" | "is_builtin" | "is_default"> = {
      id: "agent-1",
      is_builtin: true,
      is_default: true,
    };
    assert.equal(sampleProvenance.agent_scope, "system");
    assert.equal(sampleAgent.is_default, true);
  });
});

describe("Phase 3.0c-2b default agent resolution & assistant provenance", () => {
  const {
    formatAgentOptionLabel,
    resolveDefaultAgentId,
    resolveNewConversationAgentId,
    resolvePreservedConversationSelection,
    shouldAwaitAgentLoadOnSubmit,
    shouldCommitAsyncLoad,
  } = loadTsxModule<{
    formatAgentOptionLabel: (
      agent: Pick<AgentResponse, "name" | "scope" | "is_default" | "status">
    ) => string;
    resolveDefaultAgentId: (agents: readonly AgentResponse[]) => string | null;
    resolveNewConversationAgentId: (options: {
      draftAgentId: string | null;
      hasUserSelected: boolean;
      resolvedAgents: readonly AgentResponse[] | null;
    }) => string | null;
    resolvePreservedConversationSelection: (
      items: readonly { id: string }[],
      currentId: string | null,
      preserveNullSelection: boolean
    ) => string | null;
    shouldAwaitAgentLoadOnSubmit: (options: {
      hasUserSelected: boolean;
      agentsLoaded: boolean;
      hasInFlightLoad: boolean;
    }) => boolean;
    shouldCommitAsyncLoad: (
      requestSeq: number,
      currentSeq: number,
      aborted: boolean
    ) => boolean;
  }>("src/components/agents/AgentSelector.tsx");

  const { extractAssistantMetadata } = loadAliasTsModule<{
    extractAssistantMetadata: (message: Message) => {
      provider: string;
      model: string;
      agentId?: string;
      agentSlug?: string;
      agentVersion?: number;
      agentScope?: string;
    } | null;
  }>("src/components/chat/MessageBubble.tsx", new Map());

  it("selects active default system agent and falls back to null when none active", () => {
    const baseAgent: AgentResponse = {
      id: "00000000-0000-0000-0000-000000000010",
      slug: "custom-priv",
      name: "Custom Priv",
      description: "",
      scope: "user",
      owner_id: "user-1",
      is_default: false,
      is_builtin: false,
      status: "active",
      version: 1,
      system_instructions: "Be helpful.",
      model_override: null,
      temperature: null,
      max_output_tokens: null,
      top_p: null,
      metadata: {},
      disabled_at: null,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    };

    const sysDefault: AgentResponse = {
      ...baseAgent,
      id: "00000000-0000-0000-0000-000000000001",
      slug: "general-assistant",
      name: "General Assistant",
      scope: "system",
      owner_id: null,
      is_default: true,
      is_builtin: true,
      status: "active",
    };

    assert.equal(resolveDefaultAgentId([baseAgent, sysDefault]), sysDefault.id);
    assert.equal(
      resolveDefaultAgentId([baseAgent, { ...sysDefault, status: "disabled" }]),
      null
    );
    assert.equal(
      resolveDefaultAgentId([baseAgent, { ...sysDefault, is_default: false }]),
      null
    );
    assert.equal(formatAgentOptionLabel(sysDefault), "General Assistant (Default)");
  });

  it("extracts agent provenance from assistant messages while preserving legacy Standard Chat", () => {
    const boundMessage: Message = {
      id: "m1",
      conversation_id: "c1",
      sender_user_id: null,
      role: "assistant",
      content: "Hello",
      sequence_number: 2,
      metadata: {
        provider: "mock",
        model: "nexa-mock-v1",
        latency_ms: 14,
        usage: { total_tokens: 12 },
        agent_id: "agent-1",
        agent_slug: "general-assistant",
        agent_version: 2,
        agent_scope: "system",
      },
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    };

    const boundMeta = extractAssistantMetadata(boundMessage);
    assert.ok(boundMeta);
    assert.equal(boundMeta.provider, "mock");
    assert.equal(boundMeta.model, "nexa-mock-v1");
    assert.equal(boundMeta.agentId, "agent-1");
    assert.equal(boundMeta.agentSlug, "general-assistant");
    assert.equal(boundMeta.agentVersion, 2);
    assert.equal(boundMeta.agentScope, "system");

    const legacyMessage: Message = {
      ...boundMessage,
      id: "m2",
      metadata: {
        provider: "mock",
        model: "nexa-mock-v1",
      },
    };
    const legacyMeta = extractAssistantMetadata(legacyMessage);
    assert.ok(legacyMeta);
    assert.equal(legacyMeta.agentId, undefined);
    assert.equal(legacyMeta.agentSlug, undefined);
    assert.equal(legacyMeta.agentVersion, undefined);
    assert.equal(legacyMeta.agentScope, undefined);
  });

  it("guards stale async agent loads after logout, user switch, retry, or modal close", () => {
    assert.equal(shouldCommitAsyncLoad(2, 2, false), true);
    assert.equal(shouldCommitAsyncLoad(1, 2, false), false);
    assert.equal(shouldCommitAsyncLoad(2, 2, true), false);
  });

  it("preserves New Chat null selection when refreshing conversations after agent edits", () => {
    const convs = [{ id: "conv-1" }, { id: "conv-2" }];
    // handleAgentsChanged keeps New Chat (null) instead of jumping to conv-1.
    assert.equal(resolvePreservedConversationSelection(convs, null, true), null);
    // Initial load still selects first conversation when preserveNullSelection=false.
    assert.equal(resolvePreservedConversationSelection(convs, null, false), "conv-1");
    // Existing selected conversation stays selected when still present.
    assert.equal(resolvePreservedConversationSelection(convs, "conv-2", true), "conv-2");
    // Deleted selected conversation falls back to first available item.
    assert.equal(resolvePreservedConversationSelection(convs, "conv-gone", true), "conv-1");
  });

  it("resolves default agent on early submission while respecting explicit Standard Chat null", () => {
    const sysDefault: AgentResponse = {
      id: "00000000-0000-0000-0000-000000000001",
      slug: "general-assistant",
      name: "General Assistant",
      description: "",
      scope: "system",
      owner_id: null,
      is_default: true,
      is_builtin: true,
      status: "active",
      version: 1,
      system_instructions: "",
      model_override: null,
      temperature: null,
      max_output_tokens: null,
      top_p: null,
      metadata: {},
      disabled_at: null,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    };

    // Early submit before draft state settled resolves active default system agent.
    assert.equal(
      resolveNewConversationAgentId({
        draftAgentId: null,
        hasUserSelected: false,
        resolvedAgents: [sysDefault],
      }),
      sysDefault.id
    );
    // Explicit user selection of Standard Chat (null) is preserved.
    assert.equal(
      resolveNewConversationAgentId({
        draftAgentId: null,
        hasUserSelected: true,
        resolvedAgents: [sysDefault],
      }),
      null
    );
    // Network failure (resolvedAgents=null) falls back cleanly to draftAgentId.
    assert.equal(
      resolveNewConversationAgentId({
        draftAgentId: null,
        hasUserSelected: false,
        resolvedAgents: null,
      }),
      null
    );

    // Awaits initial load and manual retry in-flight after earlier failure, unless user explicitly selected.
    assert.equal(
      shouldAwaitAgentLoadOnSubmit({
        hasUserSelected: false,
        agentsLoaded: false,
        hasInFlightLoad: true,
      }),
      true
    );
    assert.equal(
      shouldAwaitAgentLoadOnSubmit({
        hasUserSelected: false,
        agentsLoaded: true,
        hasInFlightLoad: true,
      }),
      true
    );
    assert.equal(
      shouldAwaitAgentLoadOnSubmit({
        hasUserSelected: false,
        agentsLoaded: true,
        hasInFlightLoad: false,
      }),
      false
    );
    assert.equal(
      shouldAwaitAgentLoadOnSubmit({
        hasUserSelected: true,
        agentsLoaded: true,
        hasInFlightLoad: true,
      }),
      false
    );
  });
});

describe("Phase 3.0c-2c-1 runtime agentApi & chatApi client tests", () => {
  const moduleCache = new Map<string, Record<string, unknown>>();
  const apiMod = loadAliasTsModule<{
    ApiHttpError: new (
      message: string,
      status: number,
      code?: string,
      requestId?: string | null,
      details?: Record<string, unknown> | unknown[]
    ) => Error & {
      status: number;
      code?: string;
      requestId?: string | null;
      details?: Record<string, unknown> | unknown[];
    };
    setInMemoryAccessToken: (token: string | null) => void;
    clearInMemoryAccessToken: () => void;
  }>("src/lib/api.ts", moduleCache);

  const agentApi = loadAliasTsModule<{
    listAgents: (params?: {
      scope?: string;
      status?: string;
      limit?: number;
      offset?: number;
    }) => Promise<{ items: unknown[]; total: number; limit: number; offset: number; has_more: boolean }>;
    getAgent: (agentId: string) => Promise<Record<string, unknown>>;
    createPrivateAgent: (payload: Record<string, unknown>) => Promise<Record<string, unknown>>;
    updatePrivateAgent: (
      agentId: string,
      payload: Record<string, unknown>
    ) => Promise<Record<string, unknown>>;
    deletePrivateAgent: (agentId: string) => Promise<void>;
    getSystemAgentOptions: () => Promise<Record<string, unknown>>;
    createSystemAgent: (payload: Record<string, unknown>) => Promise<Record<string, unknown>>;
    updateSystemAgent: (
      agentId: string,
      payload: Record<string, unknown>
    ) => Promise<Record<string, unknown>>;
    setDefaultSystemAgent: (
      agentId: string,
      payload: { expected_version: number }
    ) => Promise<Record<string, unknown>>;
    deleteSystemAgent: (agentId: string) => Promise<void>;
  }>("src/lib/agentApi.ts", moduleCache);

  const chatApi = loadAliasTsModule<{
    updateConversationAgent: (
      conversationId: string,
      payload: { agent_id: string | null }
    ) => Promise<Record<string, unknown>>;
  }>("src/lib/chatApi.ts", moduleCache);

  interface RecordedCall {
    url: string;
    method: string;
    headers: Headers;
    body: unknown;
  }

  async function withMockFetch(
    handler: (call: RecordedCall) => Response,
    run: (calls: RecordedCall[]) => Promise<void>
  ): Promise<void> {
    const originalFetch = globalThis.fetch;
    const calls: RecordedCall[] = [];
    globalThis.fetch = (async (
      input: RequestInfo | URL,
      init?: RequestInit
    ): Promise<Response> => {
      const headers = new Headers(init?.headers);
      const body =
        typeof init?.body === "string" ? JSON.parse(init.body) : init?.body;
      const call: RecordedCall = {
        url: typeof input === "string" ? input : input.toString(),
        method: init?.method ?? "GET",
        headers,
        body,
      };
      calls.push(call);
      return handler(call);
    }) as typeof fetch;

    try {
      apiMod.setInMemoryAccessToken("unit-bearer-token");
      await run(calls);
    } finally {
      globalThis.fetch = originalFetch;
      apiMod.clearInMemoryAccessToken();
    }
  }

  it("serializes requests, query parameters, auth headers, and 204 responses for all 10 agentApi functions", async () => {
    await withMockFetch(
      (call) => {
        if (call.method === "DELETE") {
          return new Response(null, { status: 204 });
        }
        if (call.url === "/api/v1/agents" || call.url.startsWith("/api/v1/agents?")) {
          return new Response(
            JSON.stringify({
              items: [{ id: "a1", slug: "s1", version: 1 }],
              total: 1,
              limit: 50,
              offset: 0,
              has_more: false,
            }),
            { status: 200, headers: { "content-type": "application/json" } }
          );
        }
        return new Response(JSON.stringify({ id: "a1", ok: true }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      },
      async (calls) => {
        const listed = await agentApi.listAgents({
          scope: "user",
          status: "active",
          limit: 50,
          offset: 0,
        });
        assert.equal(listed.total, 1);
        assert.equal(
          calls[0].url,
          "/api/v1/agents?scope=user&status=active&limit=50&offset=0"
        );
        assert.equal(calls[0].method, "GET");
        assert.equal(
          calls[0].headers.get("authorization"),
          "Bearer unit-bearer-token"
        );

        await agentApi.getAgent("id/with space");
        assert.equal(calls[1].url, "/api/v1/agents/id%2Fwith%20space");
        assert.equal(calls[1].method, "GET");

        await agentApi.createPrivateAgent({
          slug: "helper",
          name: "Helper",
          system_instructions: "Be brief.",
        });
        assert.equal(calls[2].url, "/api/v1/agents");
        assert.equal(calls[2].method, "POST");
        assert.equal(calls[2].headers.get("content-type"), "application/json");
        assert.deepEqual(calls[2].body, {
          slug: "helper",
          name: "Helper",
          system_instructions: "Be brief.",
        });

        await agentApi.updatePrivateAgent("agent-1", {
          expected_version: 2,
          status: "disabled",
        });
        assert.equal(calls[3].url, "/api/v1/agents/agent-1");
        assert.equal(calls[3].method, "PATCH");
        assert.deepEqual(calls[3].body, {
          expected_version: 2,
          status: "disabled",
        });

        const delPrivateRes = await agentApi.deletePrivateAgent("agent-1");
        assert.equal(delPrivateRes, undefined);
        assert.equal(calls[4].url, "/api/v1/agents/agent-1");
        assert.equal(calls[4].method, "DELETE");

        await agentApi.getSystemAgentOptions();
        assert.equal(calls[5].url, "/api/v1/agents/system/options");
        assert.equal(calls[5].method, "GET");

        await agentApi.createSystemAgent({
          slug: "sys-pro",
          name: "System Pro",
          model_override: "nexa-mock-pro",
          is_default: false,
        });
        assert.equal(calls[6].url, "/api/v1/agents/system");
        assert.equal(calls[6].method, "POST");
        assert.deepEqual(calls[6].body, {
          slug: "sys-pro",
          name: "System Pro",
          model_override: "nexa-mock-pro",
          is_default: false,
        });

        await agentApi.updateSystemAgent("sys-1", {
          expected_version: 3,
          name: "System Pro v2",
        });
        assert.equal(calls[7].url, "/api/v1/agents/system/sys-1");
        assert.equal(calls[7].method, "PATCH");
        assert.deepEqual(calls[7].body, {
          expected_version: 3,
          name: "System Pro v2",
        });

        await agentApi.setDefaultSystemAgent("sys-1", { expected_version: 4 });
        assert.equal(calls[8].url, "/api/v1/agents/system/sys-1/set-default");
        assert.equal(calls[8].method, "POST");
        assert.deepEqual(calls[8].body, { expected_version: 4 });

        const delSystemRes = await agentApi.deleteSystemAgent("sys-1");
        assert.equal(delSystemRes, undefined);
        assert.equal(calls[9].url, "/api/v1/agents/system/sys-1");
        assert.equal(calls[9].method, "DELETE");

        await agentApi.listAgents();
        assert.equal(calls[10].url, "/api/v1/agents");
        assert.equal(calls[10].method, "GET");

        for (const call of calls) {
          assert.equal(
            call.headers.get("authorization"),
            "Bearer unit-bearer-token"
          );
        }
      }
    );
  });

  it("serializes chatApi.updateConversationAgent bind and unbind (null) requests", async () => {
    await withMockFetch(
      (call) =>
        new Response(
          JSON.stringify({
            id: "conv-1",
            agent_id: (call.body as { agent_id: string | null }).agent_id,
          }),
          { status: 200, headers: { "content-type": "application/json" } }
        ),
      async (calls) => {
        const bound = await chatApi.updateConversationAgent("conv-1", {
          agent_id: "agent-1",
        });
        assert.equal(bound.agent_id, "agent-1");
        assert.equal(calls[0].url, "/api/v1/conversations/conv-1/agent");
        assert.equal(calls[0].method, "PATCH");
        assert.deepEqual(calls[0].body, { agent_id: "agent-1" });

        const unbound = await chatApi.updateConversationAgent("conv-1", {
          agent_id: null,
        });
        assert.equal(unbound.agent_id, null);
        assert.deepEqual(calls[1].body, { agent_id: null });

        for (const call of calls) {
          assert.equal(
            call.headers.get("authorization"),
            "Bearer unit-bearer-token"
          );
        }
      }
    );
  });

  it("propagates structured ApiHttpError for 404, 409, 422, and 429 responses", async () => {
    const cases = [
      { status: 404, code: "not_found", message: "Agent was not found." },
      {
        status: 409,
        code: "agent_version_conflict",
        message: "Agent has been modified concurrently.",
      },
      {
        status: 422,
        code: "validation_error",
        message: "Validation failed.",
      },
      {
        status: 429,
        code: "rate_limited",
        message: "Too many agent mutations.",
      },
    ];

    for (const testCase of cases) {
      await withMockFetch(
        () =>
          new Response(
            JSON.stringify({
              error: {
                code: testCase.code,
                message: testCase.message,
                details: { field: "expected_version" },
              },
              request_id: `req-${testCase.status}`,
            }),
            {
              status: testCase.status,
              headers: {
                "content-type": "application/json",
                "x-request-id": `req-${testCase.status}`,
              },
            }
          ),
        async () => {
          await assert.rejects(
            () =>
              agentApi.updatePrivateAgent("agent-1", {
                expected_version: 1,
                name: "Updated",
              }),
            (err: unknown) =>
              err instanceof apiMod.ApiHttpError &&
              err.status === testCase.status &&
              err.code === testCase.code &&
              err.message === testCase.message &&
              err.requestId === `req-${testCase.status}` &&
              typeof err.details === "object"
          );
        }
      );
    }
  });

  it("falls back safely to ApiHttpError when an error response body is non-JSON", async () => {
    await withMockFetch(
      () =>
        new Response("Bad Gateway", {
          status: 502,
          headers: {
            "content-type": "text/plain",
            "x-request-id": "req-502",
          },
        }),
      async () => {
        await assert.rejects(
          () => agentApi.listAgents(),
          (err: unknown) =>
            err instanceof apiMod.ApiHttpError &&
            err.status === 502 &&
            err.code === undefined &&
            err.requestId === "req-502" &&
            err.message === "Backend responded with HTTP 502"
        );
      }
    );
  });
});
