import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { describe, it } from "node:test";
import ts from "typescript";

function loadAliasTsModule<T extends Record<string, unknown>>(
  relativePath: string,
  moduleCache: Map<string, Record<string, unknown>> = new Map()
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

const cache = new Map<string, Record<string, unknown>>();
const apiModule = loadAliasTsModule<typeof import("../../src/lib/api")>("src/lib/api.ts", cache);
const groundingModule = loadAliasTsModule<typeof import("../../src/lib/groundingMetadata")>("src/lib/groundingMetadata.ts", cache);
const knowledgeApiModule = loadAliasTsModule<typeof import("../../src/lib/knowledgeApi")>("src/lib/knowledgeApi.ts", cache);
const ruleAstModule = loadAliasTsModule<typeof import("../../src/lib/ruleAstHelpers")>("src/lib/ruleAstHelpers.ts", cache);

const { ApiHttpError, applyAuthSession } = apiModule;
const {
  buildAgentMetadataWithAutoKnowledgeTools,
  buildAgentMetadataWithKnowledgeGrounding,
  readAgentAutoKnowledgeToolsEnabled,
} = groundingModule;
const {
  acquireKnowledgeCsvTriples,
  acquireKnowledgeDocument,
  acquireKnowledgeJsonBundle,
  archiveKnowledgeRule,
  archiveKnowledgeSource,
  createKnowledgeRule,
  deleteKnowledgeSource,
  listKnowledgeEntities,
  listKnowledgeFacts,
  listKnowledgeRules,
  listKnowledgeSources,
  runBackwardReasoning,
  runForwardReasoning,
  updateKnowledgeFact,
  updateKnowledgeRule,
} = knowledgeApiModule;
const {
  buildGuidedRuleAst,
  formatRuleConclusionSummary,
  formatRuleConditionSummary,
  formatSkippedStepReasons,
  parseRawDeclarativeAstJson,
} = ruleAstModule;

describe("Day 2 agent tool metadata & declarative rule helpers", () => {
  it("preserves sibling knowledge settings when toggling auto knowledge tools", () => {
    const step1 = buildAgentMetadataWithKnowledgeGrounding(null, true);
    const step2 = buildAgentMetadataWithAutoKnowledgeTools(step1, true);
    assert.equal(readAgentAutoKnowledgeToolsEnabled(step2), true);
    assert.deepEqual(step2.knowledge, { enabled: true });

    const step3 = buildAgentMetadataWithAutoKnowledgeTools(step2, false);
    assert.equal(readAgentAutoKnowledgeToolsEnabled(step3), false);
    assert.deepEqual(step3.knowledge, { enabled: true });
  });

  it("builds valid Company Departments Datalog rule AST from guided builder", () => {
    const result = buildGuidedRuleAst({
      subjectVar: "?d",
      relationSlug: "employee-count",
      objectMode: "var",
      objectValue: "?n",
      objectDatatype: "number",
      useComparison: true,
      compLeftVar: "?n",
      compOperator: "gt",
      compDatatype: "number",
      compValue: "20",
      enableAssertFact: true,
      assertSubjectVar: "?d",
      assertRelationSlug: "classified-as",
      assertObjectMode: "entity_ref",
      assertObjectValue: "large",
      assertObjectDatatype: "string",
      enableEmitFlag: true,
      flagCode: "large-department",
      flagTargetVar: "?d",
      flagSeverity: "info",
      flagMessageTemplate: "?d exceeds 20 employees",
    });

    assert.equal(result.ok, true);
    if (result.ok) {
      assert.equal(result.condition.node_type, "and");
      assert.equal(result.conclusions.length, 2);
      const condSummary = formatRuleConditionSummary(result.condition);
      const concSummary = formatRuleConclusionSummary(result.conclusions[0]);
      assert.match(condSummary, /\?d --\[employee-count\]--> \?n AND \?n gt 20/);
      assert.match(concSummary, /ASSERT \?d --\[classified-as\]--> large/);
    }
  });

  it("rejects invalid variables, non-finite numeric thresholds, and non-JSON executable code", () => {
    const badVar = buildGuidedRuleAst({
      subjectVar: "department",
      relationSlug: "employee-count",
      objectMode: "var",
      objectValue: "?n",
      objectDatatype: "number",
      useComparison: false,
      compLeftVar: "?n",
      compOperator: "gt",
      compDatatype: "number",
      compValue: "",
      enableAssertFact: true,
      assertSubjectVar: "?d",
      assertRelationSlug: "classified-as",
      assertObjectMode: "entity_ref",
      assertObjectValue: "large",
      assertObjectDatatype: "string",
      enableEmitFlag: false,
      flagCode: "",
      flagTargetVar: "?d",
      flagSeverity: "info",
      flagMessageTemplate: "",
    });
    assert.equal(badVar.ok, false);

    const badNumber = buildGuidedRuleAst({
      subjectVar: "?d",
      relationSlug: "employee-count",
      objectMode: "var",
      objectValue: "?n",
      objectDatatype: "number",
      useComparison: true,
      compLeftVar: "?n",
      compOperator: "gt",
      compDatatype: "number",
      compValue: "twenty",
      enableAssertFact: true,
      assertSubjectVar: "?d",
      assertRelationSlug: "classified-as",
      assertObjectMode: "entity_ref",
      assertObjectValue: "large",
      assertObjectDatatype: "string",
      enableEmitFlag: false,
      flagCode: "",
      flagTargetVar: "?d",
      flagSeverity: "info",
      flagMessageTemplate: "",
    });
    assert.equal(badNumber.ok, false);

    const badPython = parseRawDeclarativeAstJson(
      "def rule(x): return x > 20",
      "[]"
    );
    assert.equal(badPython.ok, false);

    const missingConclusionType = parseRawDeclarativeAstJson(
      '{"node_type":"fact_pattern"}',
      '[{"foo":"bar"}]'
    );
    assert.equal(missingConclusionType.ok, false);

    const entityTypeSummary = formatRuleConditionSummary({
      node_type: "entity_type",
      entity: { kind: "var", name: "?d" },
      entity_type: "department",
    });
    assert.match(entityTypeSummary, /\?d is type "department"/);
  });
});

describe("Day 2 runtime knowledgeApi client tests", () => {
  it("serializes knowledge acquisition, listing, rules, and reasoning endpoints accurately", async () => {
    const calls: Array<{ url: string; method: string; body?: string; auth?: string | null }> = [];
    const originalFetch = globalThis.fetch;

    applyAuthSession({
      access_token: "day2-token",
      token_type: "bearer",
      expires_in: 900,
      user: {
        id: "u1",
        email: "day2@example.com",
        display_name: "Day2 Tester",
        role: "user",
        status: "active",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
    });

    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      calls.push({
        url: String(input),
        method: init?.method ?? "GET",
        body: typeof init?.body === "string" ? init.body : undefined,
        auth: headers.get("Authorization"),
      });
      if ((init?.method ?? "GET") === "DELETE") {
        return new Response(null, { status: 204 });
      }
      return new Response(
        JSON.stringify({ items: [], total: 0, limit: 50, offset: 0, has_more: false }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }) as typeof fetch;

    try {
      await listKnowledgeSources({ status: "active", scope: "user", limit: 10, offset: 0 });
      await acquireKnowledgeJsonBundle({ title: "Bundle", raw_json: "{}" });
      await acquireKnowledgeCsvTriples({ title: "CSV", raw_csv: "a,b,c" });
      await acquireKnowledgeDocument({ title: "Doc", format: "markdown", content: "# Hi", source_type: "manual" });
      await archiveKnowledgeSource("src-1");
      await deleteKnowledgeSource("src-2");
      await listKnowledgeEntities({ q: "engineering" });
      await listKnowledgeFacts({ verification_status: "verified" });
      await listKnowledgeRules({ is_enabled: true, q: "large" });
      await createKnowledgeRule({
        slug: "r1",
        name: "Rule 1",
        condition: { node_type: "fact_pattern" },
        conclusions: [{ conclusion_type: "emit_flag" }],
      });
      await updateKnowledgeRule("rule-1", { expected_version: 1, is_enabled: false });
      await archiveKnowledgeRule("rule-1", 2);
      await runForwardReasoning({ persist_derived: false });
      await runBackwardReasoning({
        subject_entity_id: "ent-1",
        relation_id: "rel-1",
        object_entity_id: "ent-2",
      });
      await runBackwardReasoning({
        subject_entity_id: "ent-1",
        relation_id: "rel-2",
        object_value: "80",
        object_datatype: "number",
      });
      await updateKnowledgeFact("fact-1", {
        expected_version: 2,
        verification_status: "verified",
        confidence: 0.95,
      });
    } finally {
      globalThis.fetch = originalFetch;
      applyAuthSession(null);
    }

    assert.equal(calls.length, 16);
    for (const c of calls) {
      assert.equal(c.auth, "Bearer day2-token");
    }
    assert.equal(calls[0].url, "/api/v1/knowledge/sources?scope=user&status=active&limit=10&offset=0");
    assert.equal(calls[1].url, "/api/v1/knowledge/acquire/json-bundle");
    assert.equal(calls[2].url, "/api/v1/knowledge/acquire/csv-triples");
    assert.equal(calls[3].url, "/api/v1/knowledge/acquire/document");
    assert.equal(calls[4].url, "/api/v1/knowledge/sources/src-1/archive");
    assert.equal(calls[5].url, "/api/v1/knowledge/sources/src-2");
    assert.equal(calls[5].method, "DELETE");
    assert.equal(calls[6].url, "/api/v1/knowledge/entities?query=engineering");
    assert.equal(calls[7].url, "/api/v1/knowledge/facts?verification_status=verified");
    assert.equal(calls[8].url, "/api/v1/knowledge/rules?is_enabled=true&q=large");
    assert.equal(calls[9].url, "/api/v1/knowledge/rules");
    assert.equal(calls[10].url, "/api/v1/knowledge/rules/rule-1");
    assert.equal(calls[11].url, "/api/v1/knowledge/rules/rule-1/archive");
    assert.equal(calls[12].url, "/api/v1/knowledge/reasoning/forward");
    assert.match(calls[12].body ?? "", /"persist_derived":false/);
    assert.equal(calls[13].url, "/api/v1/knowledge/reasoning/backward");
    assert.match(calls[13].body ?? "", /"subject_entity_id":"ent-1"/);
    assert.equal(calls[14].url, "/api/v1/knowledge/reasoning/backward");
    assert.match(calls[14].body ?? "", /"object_value":"80"/);
    assert.match(calls[14].body ?? "", /"object_datatype":"number"/);
    assert.equal(calls[15].url, "/api/v1/knowledge/facts/fact-1");
    assert.equal(calls[15].method, "PATCH");
    assert.match(calls[15].body ?? "", /"expected_version":2/);
    assert.match(calls[15].body ?? "", /"confidence":0.95/);
  });

  it("propagates 403 and 409 API errors cleanly", async () => {
    const originalFetch = globalThis.fetch;
    applyAuthSession({
      access_token: "day2-token",
      token_type: "bearer",
      expires_in: 900,
      user: {
        id: "u1",
        email: "day2@example.com",
        display_name: "Day2 Tester",
        role: "user",
        status: "active",
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
    });
    globalThis.fetch = (async () =>
      new Response(
        JSON.stringify({
          error: { code: "version_conflict", message: "Version conflict" },
        }),
        { status: 409, headers: { "Content-Type": "application/json" } }
      )) as typeof fetch;

    try {
      await assert.rejects(
        () => updateKnowledgeRule("rule-1", { expected_version: 1, name: "X" }),
        (err: unknown) => err instanceof ApiHttpError && err.status === 409 && err.code === "version_conflict"
      );
    } finally {
      globalThis.fetch = originalFetch;
      applyAuthSession(null);
    }
  });

  it("formats skipped relation and entity diagnostic hints from forward reasoning traces", () => {
    const messages = formatSkippedStepReasons({
      derived_facts: [],
      emitted_flags: [],
      conflicts: [],
      termination_reason: "fixpoint",
      complete: true,
      truncated: false,
      trace: {
        stats: {
          iterations: 1,
          strata_evaluated: 1,
          rules_loaded: 1,
          rule_evaluations: 1,
          facts_loaded: 4,
          facts_derived: 0,
          flags_emitted: 0,
          conflicts_detected: 0,
          snapshot_truncated: false,
          trace_truncated: false,
        },
        steps: [
          {
            iteration: 1,
            stratum: 0,
            rule_id: "r1",
            rule_slug: "attendance-below-minimum",
            rule_version: 1,
            rule_scope: "user",
            matched: true,
            match_count: 1,
            derived_keys: [],
            emitted_flags: [],
            skipped_reasons: [
              "unresolved_relation:examination-eligibility",
              "unresolved_entity:ineligible",
            ],
          },
        ],
      },
    });
    assert.equal(messages.length, 2);
    assert.match(messages[0], /examination-eligibility/);
    assert.match(messages[1], /ineligible/);
  });
});
