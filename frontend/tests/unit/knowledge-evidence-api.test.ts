import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { describe, it } from "node:test";
import ts from "typescript";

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

  const mod = { exports: {} as T };
  moduleCache.set(fullPath, mod.exports);
  const nodeRequire = createRequire(fullPath);

  const customRequire = (specifier: string) => {
    if (specifier.startsWith("@/")) {
      const subPath = specifier.slice(2);
      const candidates = [
        resolve(process.cwd(), "src", `${subPath}.ts`),
        resolve(process.cwd(), "src", `${subPath}.tsx`),
        resolve(process.cwd(), "src", subPath, "index.ts"),
      ];
      for (const candidate of candidates) {
        if (existsSync(candidate)) {
          return loadAliasTsModule(
            candidate.replace(`${process.cwd()}\\`, "").replace(`${process.cwd()}/`, ""),
            moduleCache
          );
        }
      }
    }
    return nodeRequire(specifier);
  };

  const fn = new Function("exports", "module", "require", outputText);
  fn(mod.exports, mod, customRequire);
  moduleCache.set(fullPath, mod.exports);
  return mod.exports;
}

async function withMockFetch<T>(
  handler: (url: string, init?: RequestInit) => Promise<Response>,
  run: () => Promise<T>
): Promise<T> {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    return handler(url, init);
  }) as typeof fetch;
  try {
    return await run();
  } finally {
    globalThis.fetch = originalFetch;
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Phase 4.2c knowledge evidence resolution, caching, deduplication & isolation", () => {
  const cache = new Map<string, Record<string, unknown>>();
  const apiMod = loadAliasTsModule<{
    setInMemoryAccessToken: (token: string | null) => void;
    clearInMemoryAccessToken: () => void;
    applyAuthSession: (session: unknown) => void;
  }>("src/lib/api.ts", cache);
  const evidenceMod = loadAliasTsModule<{
    MAX_RESOLVE_FACT_IDS: number;
    MAX_RESOLVE_SOURCE_IDS: number;
    clearKnowledgeEvidenceCache: () => void;
    sanitizeSafeHttpUri: (value: unknown) => string | null;
    resolveGroundingEvidence: (params: {
      factIds: readonly string[];
      sourceIds: readonly string[];
    }) => Promise<{
      facts: Array<Record<string, unknown>>;
      sources: Array<Record<string, unknown>>;
      omittedFactCount: number;
      omittedSourceCount: number;
      hasTransientErrors: boolean;
    }>;
  }>("src/lib/knowledgeEvidenceApi.ts", cache);

  const FACT_1 = "11111111-1111-4111-8111-111111111101";
  const FACT_DELETED = "11111111-1111-4111-8111-111111111102";
  const FACT_404 = "11111111-1111-4111-8111-111111111103";
  const FACT_500 = "11111111-1111-4111-8111-111111111104";
  const FACT_MALFORMED = "11111111-1111-4111-8111-111111111105";
  const ENT_SUBJ = "22222222-2222-4222-8222-222222222201";
  const REL_1 = "33333333-3333-4333-8333-333333333301";
  const SRC_1 = "44444444-4444-4444-8444-444444444401";
  const SRC_ARCHIVED = "44444444-4444-4444-8444-444444444402";
  const SRC_403 = "44444444-4444-4444-8444-444444444403";

  it("resolves facts and sources cleanly, sanitizes URIs, handles deleted/archived/404/500/malformed/invalid, and strips internal metadata", async () => {
    evidenceMod.clearKnowledgeEvidenceCache();
    apiMod.setInMemoryAccessToken("user-a-token");

    assert.equal(
      evidenceMod.sanitizeSafeHttpUri("https://docs.example.com/runbook"),
      "https://docs.example.com/runbook"
    );
    assert.equal(
      evidenceMod.sanitizeSafeHttpUri("https://user:pass@docs.example.com/runbook"),
      null
    );
    assert.equal(evidenceMod.sanitizeSafeHttpUri("javascript:alert(1)"), null);
    assert.equal(evidenceMod.sanitizeSafeHttpUri("data:text/html,hi"), null);

    const calls: string[] = [];
    await withMockFetch(
      async (url, init) => {
        calls.push(url);
        const headers = new Headers(init?.headers);
        assert.equal(headers.get("authorization"), "Bearer user-a-token");

        if (url.endsWith(`/facts/${FACT_1}`)) {
          return jsonResponse({
            id: FACT_1,
            scope: "user",
            owner_id: "secret-owner-uuid",
            subject_entity_id: ENT_SUBJ,
            relation_id: REL_1,
            object_entity_id: null,
            object_value: "critical",
            object_datatype: "string",
            polarity: "affirmed",
            confidence: 0.92,
            verification_status: "verified",
            status: "active",
            metadata: { secret_internal: "do-not-expose" },
            evidence: [{ source_id: SRC_1 }],
          });
        }
        if (url.endsWith(`/facts/${FACT_DELETED}`)) {
          return jsonResponse({ id: FACT_DELETED, status: "deleted" });
        }
        if (url.endsWith(`/facts/${FACT_404}`)) {
          return jsonResponse({ error: { code: "not_found", message: "Not found" } }, 404);
        }
        if (url.endsWith(`/facts/${FACT_500}`)) {
          return jsonResponse({ error: { code: "internal_error", message: "Boom" } }, 500);
        }
        if (url.endsWith(`/facts/${FACT_MALFORMED}`)) {
          return jsonResponse({ id: FACT_MALFORMED, status: "active" }); // missing required fields
        }
        if (url.endsWith(`/entities/${ENT_SUBJ}`)) {
          return jsonResponse({
            id: ENT_SUBJ,
            slug: "billing-svc",
            name: "Billing Service",
            status: "active",
          });
        }
        if (url.endsWith(`/relations/${REL_1}`)) {
          return jsonResponse({
            id: REL_1,
            slug: "has-risk",
            name: "Has Risk",
            status: "active",
          });
        }
        if (url.endsWith(`/sources/${SRC_1}`)) {
          return jsonResponse({
            id: SRC_1,
            scope: "user",
            source_type: "manual",
            title: "Ops Runbook",
            uri: "javascript:alert(1)", // must be stripped!
            status: "active",
            content_hash: "deadbeef",
            metadata: { internal: true },
          });
        }
        if (url.endsWith(`/sources/${SRC_ARCHIVED}`)) {
          return jsonResponse({
            id: SRC_ARCHIVED,
            scope: "system",
            source_type: "document",
            title: "Legacy Policy",
            uri: "https://policy.example.com/v1",
            status: "archived",
          });
        }
        if (url.endsWith(`/sources/${SRC_403}`)) {
          return jsonResponse({ error: { code: "forbidden", message: "Forbidden" } }, 403);
        }
        return jsonResponse({}, 404);
      },
      async () => {
        const res = await evidenceMod.resolveGroundingEvidence({
          factIds: [
            FACT_1,
            FACT_1, // duplicate
            FACT_DELETED,
            FACT_404,
            FACT_500,
            FACT_MALFORMED,
            "not-a-uuid",
          ],
          sourceIds: [SRC_1, SRC_ARCHIVED, SRC_403],
        });

        assert.equal(res.hasTransientErrors, true);
        assert.equal(res.facts.length, 6);
        assert.equal(res.facts[0].resolutionStatus, "resolved");
        assert.equal(
          res.facts[0].statement,
          "Billing Service (billing-svc) — has-risk → critical"
        );
        assert.equal(res.facts[0].verificationStatus, "verified");
        assert.equal("metadata" in res.facts[0], false);
        assert.equal("owner_id" in res.facts[0], false);

        assert.equal(res.facts[1].resolutionStatus, "unavailable"); // deleted
        assert.equal(res.facts[2].resolutionStatus, "unavailable"); // 404
        assert.equal(res.facts[3].resolutionStatus, "error"); // 500
        assert.equal(res.facts[4].resolutionStatus, "error"); // malformed
        assert.equal(res.facts[5].resolutionStatus, "invalid"); // non-UUID (0 fetches)
        assert.equal(calls.some((u) => u.includes("not-a-uuid")), false);

        assert.equal(res.sources.length, 3);
        assert.equal(res.sources[0].resolutionStatus, "resolved");
        assert.equal(res.sources[0].title, "Ops Runbook");
        assert.equal(res.sources[0].uri, null); // javascript: stripped
        assert.equal("content_hash" in res.sources[0], false);
        assert.equal(res.sources[1].archived, true);
        assert.equal(res.sources[1].uri, "https://policy.example.com/v1");
        assert.equal(res.sources[2].resolutionStatus, "unavailable"); // 403
      }
    );
    apiMod.clearInMemoryAccessToken();
  });

  it("deduplicates concurrent requests, bounds oversized ID lists, and purges cache on account switch", async () => {
    evidenceMod.clearKnowledgeEvidenceCache();
    apiMod.setInMemoryAccessToken("user-a-token");

    let fetchCount = 0;
    const manyFactIds = Array.from(
      { length: 20 },
      (_, i) => `11111111-1111-4111-8111-${String(i).padStart(12, "0")}`
    );

    await withMockFetch(
      async (url) => {
        fetchCount += 1;
        if (url.includes("/facts/")) {
          const id = url.split("/facts/")[1];
          return jsonResponse({
            id,
            scope: "user",
            subject_entity_id: ENT_SUBJ,
            relation_id: REL_1,
            object_entity_id: null,
            object_value: "ok",
            polarity: "affirmed",
            verification_status: "verified",
            status: "active",
            evidence: [],
          });
        }
        if (url.includes("/entities/")) {
          return jsonResponse({ id: ENT_SUBJ, slug: "svc", name: "Svc", status: "active" });
        }
        if (url.includes("/relations/")) {
          return jsonResponse({ id: REL_1, slug: "state", name: "State", status: "active" });
        }
        return jsonResponse({}, 404);
      },
      async () => {
        // Two simultaneous resolutions for the same 20 fact IDs:
        // Bounded to 12 facts + 1 entity + 1 relation = 14 total fetches (single-flight!).
        const [r1, r2] = await Promise.all([
          evidenceMod.resolveGroundingEvidence({ factIds: manyFactIds, sourceIds: [] }),
          evidenceMod.resolveGroundingEvidence({ factIds: manyFactIds, sourceIds: [] }),
        ]);
        assert.equal(r1.facts.length, evidenceMod.MAX_RESOLVE_FACT_IDS);
        assert.equal(r1.omittedFactCount, 8);
        assert.equal(r2.facts.length, evidenceMod.MAX_RESOLVE_FACT_IDS);
        assert.equal(fetchCount, 14);

        // Third call hits warm cache -> 0 additional fetches!
        await evidenceMod.resolveGroundingEvidence({
          factIds: [manyFactIds[0]],
          sourceIds: [],
        });
        assert.equal(fetchCount, 14);

        // Switching user/token MUST purge the cache so User B cannot read User A's cached facts!
        apiMod.setInMemoryAccessToken("user-b-token");
        await evidenceMod.resolveGroundingEvidence({
          factIds: [manyFactIds[0]],
          sourceIds: [],
        });
        assert.ok(fetchCount > 14);
      }
    );
    apiMod.clearInMemoryAccessToken();
  });

  it("prevents in-flight User A fetches from poisoning User B cache after account switch, rejects >2048-char URIs, and retries transient 500 errors", async () => {
    evidenceMod.clearKnowledgeEvidenceCache();
    apiMod.applyAuthSession({
      access_token: "tok-a",
      user: { id: "user-a" },
    });

    // Reject oversized >2048-char URIs instead of truncating them into broken links.
    assert.equal(
      evidenceMod.sanitizeSafeHttpUri(`https://example.com/${"a".repeat(2050)}`),
      null
    );

    let releaseUserA!: () => void;
    const userAGate = new Promise<void>((res) => {
      releaseUserA = res;
    });
    let attemptsFor500 = 0;

    await withMockFetch(
      async (url, init) => {
        const auth = new Headers(init?.headers).get("authorization");
        if (url.endsWith(`/sources/${SRC_1}`)) {
          if (auth === "Bearer tok-a") {
            await userAGate;
            return jsonResponse({
              id: SRC_1,
              scope: "user",
              source_type: "manual",
              title: "User A Private Secret Doc",
              status: "active",
            });
          }
          return jsonResponse({ error: { code: "not_found" } }, 404);
        }
        if (url.endsWith(`/sources/${SRC_ARCHIVED}`)) {
          attemptsFor500 += 1;
          if (attemptsFor500 === 1) {
            return jsonResponse({ error: { code: "internal" } }, 500);
          }
          return jsonResponse({
            id: SRC_ARCHIVED,
            scope: "system",
            source_type: "manual",
            title: "Recovered System Source",
            status: "active",
          });
        }
        return jsonResponse({}, 404);
      },
      async () => {
        // Start User A resolution while in-flight.
        const userAPromise = evidenceMod.resolveGroundingEvidence({
          factIds: [],
          sourceIds: [SRC_1],
        });
        await Promise.resolve();

        // User A logs out and User B logs in BEFORE User A's HTTP response settles.
        apiMod.applyAuthSession(null);
        apiMod.applyAuthSession({
          access_token: "tok-b",
          user: { id: "user-b" },
        });

        // Release User A's stale response -> MUST NOT populate User B's cache!
        releaseUserA();
        await userAPromise;

        const userBRes = await evidenceMod.resolveGroundingEvidence({
          factIds: [],
          sourceIds: [SRC_1],
        });
        assert.equal(userBRes.sources[0].resolutionStatus, "unavailable");
        assert.equal(userBRes.sources[0].title, undefined);

        // Transient 500 is NOT cached and succeeds on subsequent retry.
        const firstTry = await evidenceMod.resolveGroundingEvidence({
          factIds: [],
          sourceIds: [SRC_ARCHIVED],
        });
        assert.equal(firstTry.hasTransientErrors, true);
        assert.equal(firstTry.sources[0].resolutionStatus, "error");

        const retryTry = await evidenceMod.resolveGroundingEvidence({
          factIds: [],
          sourceIds: [SRC_ARCHIVED],
        });
        assert.equal(retryTry.hasTransientErrors, false);
        assert.equal(retryTry.sources[0].resolutionStatus, "resolved");
        assert.equal(retryTry.sources[0].title, "Recovered System Source");
      }
    );
    apiMod.applyAuthSession(null);
  });
});
