"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AuthForm } from "@/components/auth/AuthForm";
import { useAuth } from "@/context/AuthProvider";
import { ApiHttpError } from "@/lib/api";
import { sanitizeDisplayString } from "@/lib/groundingMetadata";
import {
  archiveKnowledgeRule,
  createKnowledgeRule,
  deleteKnowledgeRule,
  getKnowledgeRule,
  listKnowledgeEntities,
  listKnowledgeRelations,
  listKnowledgeRules,
  listKnowledgeSources,
  runBackwardReasoning,
  runForwardReasoning,
  updateKnowledgeRule,
} from "@/lib/knowledgeApi";
import {
  buildGuidedRuleAst,
  formatRuleConclusionSummary,
  formatRuleConditionSummary,
  formatSkippedStepReasons,
  parseRawDeclarativeAstJson,
  type GuidedRuleInput,
} from "@/lib/ruleAstHelpers";
import type {
  BackwardChainResponse,
  ComparisonOperator,
  ForwardChainResponse,
  KnowledgeEntity,
  KnowledgeRelation,
  KnowledgeRule,
  KnowledgeScope,
  KnowledgeSource,
  ListableKnowledgeStatus,
  ObjectDatatype,
  ProofNodeResponse,
  RuleFlagSeverity,
} from "@/types/knowledge";

const PAGE_LIMIT = 50;

const DEFAULT_GUIDED: GuidedRuleInput = {
  subjectVar: "?d",
  relationSlug: "",
  objectMode: "var",
  objectValue: "?n",
  objectDatatype: "number",
  useComparison: true,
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
};

function formatRuleApiError(error: unknown, fallback: string): string {
  if (error instanceof ApiHttpError) {
    const clean = sanitizeDisplayString(error.message, 320) || fallback;
    return error.requestId ? `${clean} (request_id=${error.requestId})` : clean;
  }
  return fallback;
}

function ProofNodeTree({
  node,
  depth = 0,
  formatKey,
}: {
  node: ProofNodeResponse;
  depth?: number;
  formatKey?: (key: string) => string;
}) {
  const displayKey = formatKey ? formatKey(node.fact_key) : node.fact_key;
  return (
    <li className="space-y-1">
      <div
        className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-3 py-1.5 font-mono text-[11px] text-[var(--nexa-text)]"
        style={{ marginLeft: `${Math.min(depth, 5) * 14}px` }}
      >
        <span className={node.kind === "rule" ? "text-indigo-700 dark:text-indigo-300" : "text-emerald-700 dark:text-emerald-300"}>
          [{node.kind}]
        </span>{" "}
        {node.rule_slug
          ? `${node.rule_slug}${node.rule_version !== null ? `@v${node.rule_version}` : ""} -> `
          : ""}
        <span className="break-words">{displayKey}</span>{" "}
        <span className="text-[var(--nexa-text-muted)]">
          ({Math.round(node.confidence * 100)}%)
        </span>
      </div>
      {node.children.length > 0 && (
        <ul className="space-y-1">
          {node.children.map((child, idx) => (
            <ProofNodeTree
              key={`${child.fact_key}-${depth}-${idx}`}
              node={child}
              depth={depth + 1}
              formatKey={formatKey}
            />
          ))}
        </ul>
      )}
    </li>
  );
}

export function RulesWorkspace() {
  const { status: authStatus, user } = useAuth();

  const [rules, setRules] = useState<KnowledgeRule[]>([]);
  const [totalRules, setTotalRules] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [sources, setSources] = useState<KnowledgeSource[]>([]);

  const [statusFilter, setStatusFilter] =
    useState<ListableKnowledgeStatus>("active");
  const [enabledFilter, setEnabledFilter] = useState<
    "all" | "enabled" | "disabled"
  >("all");
  const [scopeFilter, setScopeFilter] = useState<"all" | KnowledgeScope>("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [debouncedSearchQuery, setDebouncedSearchQuery] = useState("");

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearchQuery(searchQuery);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchQuery]);

  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [statusBanner, setStatusBanner] = useState<string | null>(null);
  const [busyRuleId, setBusyRuleId] = useState<string | null>(null);
  const [confirmDeleteRuleId, setConfirmDeleteRuleId] = useState<string | null>(
    null
  );
  const [expandedAstId, setExpandedAstId] = useState<string | null>(null);

  // Create / Edit state
  const [formMode, setFormMode] = useState<"closed" | "create" | "edit">(
    "closed"
  );
  const [editingRule, setEditingRule] = useState<KnowledgeRule | null>(null);
  const [versionConflict, setVersionConflict] = useState(false);
  const [editorTab, setEditorTab] = useState<"guided" | "json">("guided");

  const [slug, setSlug] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [priority, setPriority] = useState("0");
  const [isEnabled, setIsEnabled] = useState(true);
  const [sourceId, setSourceId] = useState("");
  const [sourceLocator, setSourceLocator] = useState("");
  const [guided, setGuided] = useState<GuidedRuleInput>(DEFAULT_GUIDED);
  const [conditionJson, setConditionJson] = useState("{}");
  const [conclusionsJson, setConclusionsJson] = useState("[]");
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  // Reasoning preview & catalogs for human-readable conclusions
  const [catalogEntities, setCatalogEntities] = useState<KnowledgeEntity[]>([]);
  const [catalogRelations, setCatalogRelations] = useState<KnowledgeRelation[]>([]);
  const [previewRunning, setPreviewRunning] = useState(false);
  const [previewResult, setPreviewResult] =
    useState<ForwardChainResponse | null>(null);

  // Backward reasoning proof check panel
  const [showBackwardChecker, setShowBackwardChecker] = useState(false);
  const [bwSubjectId, setBwSubjectId] = useState("");
  const [bwRelationId, setBwRelationId] = useState("");
  const [bwTargetMode, setBwTargetMode] = useState<"entity" | "literal">("entity");
  const [bwObjectEntityId, setBwObjectEntityId] = useState("");
  const [bwObjectValue, setBwObjectValue] = useState("");
  const [bwObjectDatatype, setBwObjectDatatype] =
    useState<ObjectDatatype>("string");
  const [bwRunning, setBwRunning] = useState(false);
  const [bwResult, setBwResult] = useState<BackwardChainResponse | null>(null);

  const loadEpochRef = useRef(0);
  const rulesSeqRef = useRef(0);
  const rulesAbortRef = useRef<AbortController | null>(null);
  const sourcesAbortRef = useRef<AbortController | null>(null);

  const loadRules = useCallback(
    async (append = false, offset = 0) => {
      const epoch = loadEpochRef.current;
      const seq = ++rulesSeqRef.current;
      rulesAbortRef.current?.abort();
      const controller = new AbortController();
      rulesAbortRef.current = controller;
      setLoading(!append);
      try {
        const page = await listKnowledgeRules(
          {
            status: statusFilter,
            ...(scopeFilter !== "all" ? { scope: scopeFilter } : {}),
            ...(enabledFilter === "enabled"
              ? { is_enabled: true }
              : enabledFilter === "disabled"
                ? { is_enabled: false }
                : {}),
            ...(debouncedSearchQuery.trim() ? { q: debouncedSearchQuery.trim() } : {}),
            limit: PAGE_LIMIT,
            offset,
          },
          controller.signal
        );
        if (
          epoch !== loadEpochRef.current ||
          seq !== rulesSeqRef.current ||
          controller.signal.aborted
        ) {
          return;
        }
        setRules((prev) => (append ? [...prev, ...page.items] : page.items));
        setTotalRules(page.total);
        setHasMore(page.has_more);
      } catch (error) {
        if (
          epoch === loadEpochRef.current &&
          seq === rulesSeqRef.current &&
          !controller.signal.aborted
        ) {
          setErrorBanner(
            formatRuleApiError(error, "Unable to load declarative rules.")
          );
        }
      } finally {
        if (epoch === loadEpochRef.current && seq === rulesSeqRef.current) {
          setLoading(false);
        }
      }
    },
    [statusFilter, enabledFilter, scopeFilter, debouncedSearchQuery]
  );

  const loadSourcesForSelect = useCallback(async () => {
    const epoch = loadEpochRef.current;
    sourcesAbortRef.current?.abort();
    const controller = new AbortController();
    sourcesAbortRef.current = controller;
    try {
      const [srcRes, entRes, relRes] = await Promise.allSettled([
        listKnowledgeSources({ status: "active", limit: 100 }, controller.signal),
        listKnowledgeEntities({ status: "active", limit: 100 }, controller.signal),
        listKnowledgeRelations({ status: "active", limit: 100 }, controller.signal),
      ]);
      if (epoch !== loadEpochRef.current || controller.signal.aborted) {
        return;
      }
      if (srcRes.status === "fulfilled") {
        setSources(srcRes.value.items);
      }
      if (entRes.status === "fulfilled") {
        setCatalogEntities(entRes.value.items);
      }
      if (relRes.status === "fulfilled") {
        setCatalogRelations(relRes.value.items);
      }
    } catch {
      // Non-blocking catalog fallback
    }
  }, []);

  const userId = user?.id ?? null;
  useEffect(() => {
    loadEpochRef.current += 1;
    rulesAbortRef.current?.abort();
    sourcesAbortRef.current?.abort();
    setRules([]);
    setTotalRules(0);
    setHasMore(false);
    setStatusFilter("active");
    setEnabledFilter("all");
    setScopeFilter("all");
    setSearchQuery("");
    setDebouncedSearchQuery("");
    setSources([]);
    setCatalogEntities([]);
    setCatalogRelations([]);
    setPreviewResult(null);
    setShowBackwardChecker(false);
    setBwSubjectId("");
    setBwRelationId("");
    setBwObjectEntityId("");
    setBwObjectValue("");
    setBwResult(null);
    setFormMode("closed");
    setEditingRule(null);
    setVersionConflict(false);
    setFormError(null);
    setConfirmDeleteRuleId(null);
    setExpandedAstId(null);
    setErrorBanner(null);
    setStatusBanner(null);
    if (authStatus === "authenticated" && userId) {
      void loadSourcesForSelect();
    }
  }, [authStatus, userId, loadSourcesForSelect]);

  useEffect(() => {
    if (authStatus === "authenticated" && userId) {
      void loadRules(false, 0);
    }
  }, [authStatus, userId, loadRules]);

  const startCreate = () => {
    setFormMode("create");
    setEditingRule(null);
    setVersionConflict(false);
    setFormError(null);
    setEditorTab("guided");
    setSlug("");
    setName("");
    setDescription("");
    setPriority("0");
    setIsEnabled(true);
    setSourceId("");
    setSourceLocator("");
    setGuided(DEFAULT_GUIDED);
    setConditionJson("{}");
    setConclusionsJson("[]");
  };

  const startEdit = (rule: KnowledgeRule) => {
    if (rule.scope !== "user") {
      setErrorBanner("System rules are read-only.");
      return;
    }
    setFormMode("edit");
    setEditingRule(rule);
    setVersionConflict(false);
    setFormError(null);
    setEditorTab("json");
    setSlug(rule.slug);
    setName(rule.name);
    setDescription(rule.description);
    setPriority(String(rule.priority));
    setIsEnabled(rule.is_enabled);
    setSourceId(rule.source_id ?? "");
    setSourceLocator(rule.source_locator);
    setConditionJson(JSON.stringify(rule.condition, null, 2));
    setConclusionsJson(JSON.stringify(rule.conclusions, null, 2));
  };

  const handleSwitchToJsonTab = () => {
    if (editorTab === "guided") {
      const built = buildGuidedRuleAst(guided);
      if (built.ok) {
        setConditionJson(JSON.stringify(built.condition, null, 2));
        setConclusionsJson(JSON.stringify(built.conclusions, null, 2));
        setFormError(null);
      }
    }
    setEditorTab("json");
  };

  const handleReloadLatest = async () => {
    if (!editingRule) {
      return;
    }
    const epoch = loadEpochRef.current;
    setFormError(null);
    try {
      const fresh = await getKnowledgeRule(editingRule.id);
      if (epoch !== loadEpochRef.current) {
        return;
      }
      startEdit(fresh);
      setRules((prev) => prev.map((r) => (r.id === fresh.id ? fresh : r)));
      setStatusBanner(`Loaded latest rule version (v${fresh.version}).`);
    } catch (error) {
      if (epoch === loadEpochRef.current) {
        setFormError(
          formatRuleApiError(error, "Unable to reload the latest rule.")
        );
      }
    }
  };

  const handleSubmitRule = async (event: FormEvent) => {
    event.preventDefault();
    if (submitting) {
      return;
    }
    setFormError(null);
    setVersionConflict(false);
    setStatusBanner(null);

    if (formMode === "create" && !slug.trim()) {
      setFormError("Rule slug is required.");
      return;
    }
    if (!name.trim()) {
      setFormError("Rule name is required.");
      return;
    }
    const parsedPriority = Number(priority.trim() || "0");
    if (
      !Number.isSafeInteger(parsedPriority) ||
      parsedPriority < -1000 ||
      parsedPriority > 1000
    ) {
      setFormError("Priority must be an integer between -1000 and 1000.");
      return;
    }

    const astResult =
      editorTab === "guided"
        ? buildGuidedRuleAst(guided)
        : parseRawDeclarativeAstJson(conditionJson, conclusionsJson);
    if (!astResult.ok) {
      setFormError(astResult.error);
      return;
    }

    setSubmitting(true);
    try {
      if (formMode === "create") {
        const created = await createKnowledgeRule({
          slug: slug.trim(),
          name: name.trim(),
          description: description.trim(),
          condition: astResult.condition,
          conclusions: astResult.conclusions,
          is_enabled: isEnabled,
          priority: parsedPriority,
          source_id: sourceId || null,
          source_locator: sourceLocator.trim(),
        });
        setFormMode("closed");
        setStatusBanner(
          `Created declarative rule "${created.name}" (${created.slug}).`
        );
        await Promise.all([loadRules(false, 0), loadSourcesForSelect()]);
      } else if (formMode === "edit" && editingRule) {
        const updated = await updateKnowledgeRule(editingRule.id, {
          expected_version: editingRule.version,
          name: name.trim(),
          description: description.trim(),
          condition: astResult.condition,
          conclusions: astResult.conclusions,
          is_enabled: isEnabled,
          priority: parsedPriority,
          source_id: sourceId || null,
          source_locator: sourceLocator.trim(),
        });
        setFormMode("closed");
        setEditingRule(null);
        setStatusBanner(
          `Updated rule "${updated.name}" to v${updated.version}.`
        );
        await Promise.all([loadRules(false, 0), loadSourcesForSelect()]);
      }
    } catch (error) {
      if (error instanceof ApiHttpError && error.status === 409) {
        setVersionConflict(true);
      }
      setFormError(
        formatRuleApiError(error, "Declarative rule validation or save failed.")
      );
    } finally {
      setSubmitting(false);
    }
  };

  const handleToggleEnabled = async (rule: KnowledgeRule) => {
    if (busyRuleId || rule.scope !== "user" || rule.status !== "active") {
      return;
    }
    setBusyRuleId(rule.id);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const updated = await updateKnowledgeRule(rule.id, {
        expected_version: rule.version,
        is_enabled: !rule.is_enabled,
      });
      setRules((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
      setStatusBanner(
        `Rule "${updated.name}" is now ${updated.is_enabled ? "enabled" : "disabled"}.`
      );
    } catch (error) {
      setErrorBanner(
        formatRuleApiError(error, "Unable to toggle rule enabled state.")
      );
      if (error instanceof ApiHttpError && error.status === 409) {
        await loadRules(false, 0);
      }
    } finally {
      setBusyRuleId(null);
    }
  };

  const handleArchiveRule = async (rule: KnowledgeRule) => {
    if (busyRuleId || rule.scope !== "user" || rule.status !== "active") {
      return;
    }
    setBusyRuleId(rule.id);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const archived = await archiveKnowledgeRule(rule.id, rule.version);
      setStatusBanner(
        `Archived rule "${archived.name}" (v${archived.version}).`
      );
      await loadRules(false, 0);
    } catch (error) {
      setErrorBanner(formatRuleApiError(error, "Unable to archive rule."));
      if (error instanceof ApiHttpError && error.status === 409) {
        await loadRules(false, 0);
      }
    } finally {
      setBusyRuleId(null);
    }
  };

  const handleDeleteRule = async (rule: KnowledgeRule) => {
    if (busyRuleId || rule.scope !== "user") {
      return;
    }
    setBusyRuleId(rule.id);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      await deleteKnowledgeRule(rule.id, rule.version);
      setConfirmDeleteRuleId(null);
      setStatusBanner(`Deleted rule "${rule.name}".`);
      await loadRules(false, 0);
    } catch (error) {
      setErrorBanner(formatRuleApiError(error, "Unable to delete rule."));
      if (error instanceof ApiHttpError && error.status === 409) {
        await loadRules(false, 0);
      }
    } finally {
      setBusyRuleId(null);
    }
  };

  const entityMap = useMemo(() => {
    const map = new Map<string, KnowledgeEntity>();
    for (const ent of catalogEntities) {
      map.set(ent.id.toLowerCase(), ent);
    }
    return map;
  }, [catalogEntities]);

  const relationMap = useMemo(() => {
    const map = new Map<string, KnowledgeRelation>();
    for (const rel of catalogRelations) {
      map.set(rel.id.toLowerCase(), rel);
    }
    return map;
  }, [catalogRelations]);

  const formatEntityLabel = (entityId: string): string => {
    const ent = entityMap.get(entityId.toLowerCase());
    return ent ? `${ent.name} (${ent.slug})` : entityId.slice(0, 8);
  };

  const formatRelationSlug = (relationId: string): string => {
    const rel = relationMap.get(relationId.toLowerCase());
    return rel ? rel.slug : relationId.slice(0, 8);
  };

  const formatCanonicalKey = (canonicalKey: string): string =>
    canonicalKey.replace(
      /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi,
      (uuid) => {
        const lower = uuid.toLowerCase();
        const ent = entityMap.get(lower);
        if (ent) {
          return `${ent.name} (${ent.slug})`;
        }
        const rel = relationMap.get(lower);
        if (rel) {
          return rel.slug;
        }
        return uuid.slice(0, 8);
      }
    );

  const handlePreviewReasoning = async () => {
    if (previewRunning) {
      return;
    }
    const epoch = loadEpochRef.current;
    setPreviewRunning(true);
    setErrorBanner(null);
    try {
      const [res] = await Promise.all([
        runForwardReasoning({
          include_system: true,
          persist_derived: false,
        }),
        loadSourcesForSelect(),
      ]);
      if (epoch === loadEpochRef.current) {
        setPreviewResult(res);
      }
    } catch (error) {
      if (epoch === loadEpochRef.current) {
        setErrorBanner(
          formatRuleApiError(error, "Unable to execute deterministic preview.")
        );
      }
    } finally {
      if (epoch === loadEpochRef.current) {
        setPreviewRunning(false);
      }
    }
  };

  const handleBackwardReasoningSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (bwRunning) {
      return;
    }
    setErrorBanner(null);
    if (!bwSubjectId || !bwRelationId) {
      setErrorBanner("Subject entity and relation are required for backward proof check.");
      return;
    }
    if (bwTargetMode === "entity" && !bwObjectEntityId) {
      setErrorBanner("Target entity is required.");
      return;
    }
    if (bwTargetMode === "literal" && !bwObjectValue.trim()) {
      setErrorBanner("Target literal value is required.");
      return;
    }
    const epoch = loadEpochRef.current;
    setBwRunning(true);
    try {
      const res = await runBackwardReasoning({
        subject_entity_id: bwSubjectId,
        relation_id: bwRelationId,
        ...(bwTargetMode === "entity"
          ? { object_entity_id: bwObjectEntityId }
          : {
              object_value: bwObjectValue.trim(),
              object_datatype: bwObjectDatatype,
            }),
        include_system: true,
      });
      if (epoch === loadEpochRef.current) {
        setBwResult(res);
      }
    } catch (error) {
      if (epoch === loadEpochRef.current) {
        setErrorBanner(
          formatRuleApiError(error, "Unable to execute backward proof check.")
        );
      }
    } finally {
      if (epoch === loadEpochRef.current) {
        setBwRunning(false);
      }
    }
  };

  if (authStatus === "loading") {
    return (
      <div className="space-y-4">
        <div className="h-8 w-56 animate-pulse rounded-lg bg-[var(--nexa-surface)]" />
        <div className="h-48 animate-pulse rounded-2xl border border-[var(--nexa-border)] bg-[var(--nexa-surface)]" />
      </div>
    );
  }

  if (authStatus === "unauthenticated") {
    return (
      <div className="mx-auto max-w-md py-6">
        <div className="mb-5 text-center">
          <h1 className="text-2xl font-bold text-[var(--nexa-text-heading)]">Declarative Rules</h1>
          <p className="mt-1 text-sm text-[var(--nexa-text-muted)]">
            Sign in to inspect, author, and test declarative reasoning rules.
          </p>
        </div>
        <AuthForm />
      </div>
    );
  }

  return (
    <div className="space-y-6" data-testid="rules-workspace">
      <div className="nexa-panel flex flex-wrap items-start justify-between gap-4 p-5 sm:p-6">
        <div>
          <span className="inline-flex items-center rounded-full border border-indigo-400/30 bg-indigo-500/10 px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-indigo-800 dark:text-indigo-200">
            Deterministic Inference Studio
          </span>
          <h1 className="mt-2 text-2xl font-semibold tracking-tight text-[var(--nexa-text-heading)]">
            Declarative Knowledge Rules
          </h1>
          <p className="mt-1 max-w-3xl text-sm text-[var(--nexa-text-secondary)]">
            Author clear IF -&gt; THEN reasoning rules in the Guided Builder or
            Declarative AST JSON editor. Rules run deterministically to classify
            facts and emit policy flags—no code execution is ever permitted.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={previewRunning}
            data-testid="rules-preview-button"
            onClick={() => void handlePreviewReasoning()}
            className="nexa-btn-secondary border-indigo-400/40 bg-indigo-500/15 px-3.5 py-2 text-xs text-indigo-900 dark:text-indigo-100 hover:border-indigo-400/70 disabled:opacity-50"
          >
            {previewRunning ? "Running Inference..." : "Test Rules (Forward Preview)"}
          </button>
          <button
            type="button"
            data-testid="rules-backward-toggle-button"
            onClick={() => setShowBackwardChecker((prev) => !prev)}
            className="nexa-btn-secondary px-3.5 py-2 text-xs"
          >
            {showBackwardChecker ? "Hide Goal Proof" : "Goal Proof Check"}
          </button>
          <button
            type="button"
            data-testid="new-rule-button"
            onClick={startCreate}
            className="nexa-btn-primary px-3.5 py-2 text-xs"
          >
            New Rule
          </button>
          <Link
            href="/chat"
            className="nexa-btn-secondary px-3.5 py-2 text-xs text-sky-800 dark:text-cyan-200 hover:border-cyan-400/60"
          >
            Use in Chat <span aria-hidden="true">-&gt;</span>
          </Link>
        </div>
      </div>

      {statusBanner && (
        <div
          role="status"
          data-testid="rules-status-banner"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/35 bg-emerald-50 dark:bg-emerald-950/30 px-4 py-3 text-xs text-emerald-800 dark:text-emerald-200"
        >
          <span>{statusBanner}</span>
          <button
            type="button"
            onClick={() => setStatusBanner(null)}
            className="font-semibold text-emerald-700 dark:text-emerald-300 hover:underline"
          >
            Dismiss
          </button>
        </div>
      )}

      {errorBanner && (
        <div
          role="alert"
          data-testid="rules-error-banner"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-500/35 bg-rose-50 dark:bg-rose-950/35 px-4 py-3 text-xs text-rose-800 dark:text-rose-200"
        >
          <span>{errorBanner}</span>
          <button
            type="button"
            onClick={() => setErrorBanner(null)}
            className="font-semibold text-rose-700 dark:text-rose-300 hover:underline"
          >
            Dismiss
          </button>
        </div>
      )}

      {previewResult && (
        <section
          data-testid="rules-preview-result"
          className="nexa-panel space-y-3 border-indigo-400/40 bg-[var(--nexa-surface)] p-5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
              Deterministic Forward Reasoning Preview (read-only)
            </h2>
            <button
              type="button"
              onClick={() => setPreviewResult(null)}
              className="text-xs text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text-heading)]"
            >
              Close preview
            </button>
          </div>
          <p className="text-xs text-[var(--nexa-text-secondary)]">
            Status: <span className="font-mono">{previewResult.termination_reason}</span> ·
            Rules evaluated: {previewResult.trace.stats.rule_evaluations} ·
            Derived facts: {previewResult.derived_facts.length} · Emitted flags:{" "}
            {previewResult.emitted_flags.length} · Conflicts:{" "}
            {previewResult.conflicts.length}
          </p>
          {previewResult.derived_facts.length > 0 && (
            <div className="space-y-1 text-xs">
              <p className="font-medium text-sky-700 dark:text-sky-300">Derived Conclusions:</p>
              <ul className="space-y-1">
                {previewResult.derived_facts.map((df) => (
                  <li
                    key={df.canonical_key}
                    className="break-words rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-3 py-1.5 font-mono text-[11px] text-[var(--nexa-text)]"
                  >
                    [{df.derived_by_rule_slug}]{" "}
                    {formatEntityLabel(df.subject_entity_id)} --[
                    {formatRelationSlug(df.relation_id)}]-&gt;{" "}
                    {df.object_entity_id
                      ? formatEntityLabel(df.object_entity_id)
                      : df.object_value}{" "}
                    ({df.verification_status}, {Math.round(df.confidence * 100)}
                    %)
                  </li>
                ))}
              </ul>
            </div>
          )}
          {previewResult.emitted_flags.length > 0 && (
            <div className="space-y-1 text-xs">
              <p className="font-medium text-amber-700 dark:text-amber-300">Emitted Flags:</p>
              <ul className="space-y-1">
                {previewResult.emitted_flags.map((ef, idx) => (
                  <li
                    key={`${ef.rule_id}-${ef.flag_code}-${ef.target_entity_id}-${idx}`}
                    className="break-words rounded-lg border border-amber-500/30 bg-amber-50 dark:bg-amber-950/30 px-3 py-1.5 text-[11px] text-amber-800 dark:text-amber-200"
                  >
                    [{ef.severity}] {ef.flag_code} ({formatEntityLabel(ef.target_entity_id)}): {ef.message}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {previewResult.conflicts.length > 0 && (
            <div className="space-y-1 text-xs">
              <p className="font-medium text-rose-700 dark:text-rose-300">Detected Conflicts:</p>
              <ul className="space-y-1">
                {previewResult.conflicts.map((cf, idx) => (
                  <li
                    key={`${cf.candidate_key}-${cf.existing_key}-${idx}`}
                    className="break-words rounded-lg border border-rose-500/30 bg-rose-50 dark:bg-rose-950/30 px-3 py-1.5 text-[11px] text-rose-800 dark:text-rose-200"
                  >
                    {cf.conflict_type} ({cf.resolution}):{" "}
                    {formatEntityLabel(cf.subject_entity_id)} --[
                    {formatRelationSlug(cf.relation_id)}] ({formatCanonicalKey(cf.candidate_key)}{" "}
                    vs {formatCanonicalKey(cf.existing_key)})
                  </li>
                ))}
              </ul>
            </div>
          )}
          {(() => {
            const skippedNotices = formatSkippedStepReasons(previewResult);
            if (skippedNotices.length === 0) {
              return null;
            }
            return (
              <div
                data-testid="rules-preview-skipped"
                className="space-y-1 text-xs"
              >
                <p className="font-medium text-amber-700 dark:text-amber-300">
                  Skipped Derivation Diagnostics:
                </p>
                <ul className="space-y-1">
                  {skippedNotices.map((notice, idx) => (
                    <li
                      key={`${idx}-${notice}`}
                      className="break-words rounded-lg border border-amber-500/30 bg-amber-50 dark:bg-amber-950/30 px-3 py-1.5 text-[11px] text-amber-800 dark:text-amber-200"
                    >
                      {notice}
                    </li>
                  ))}
                </ul>
              </div>
            );
          })()}
        </section>
      )}

      {showBackwardChecker && (
        <section
          data-testid="rules-backward-panel"
          className="nexa-panel space-y-4 border-cyan-400/35 p-5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                Goal Proof Check (Backward Reasoning)
              </h2>
              <p className="text-xs text-[var(--nexa-text-muted)]">
                Verify deterministically whether a target triple can be proved
                from stored facts and enabled rules, with full proof-tree
                traceability.
              </p>
            </div>
          </div>

          <form
            onSubmit={(e) => void handleBackwardReasoningSubmit(e)}
            className="grid gap-3 sm:grid-cols-4"
          >
            <div>
              <label
                htmlFor="bw-subject"
                className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
              >
                Subject Entity
              </label>
              <select
                id="bw-subject"
                value={bwSubjectId}
                onChange={(e) => setBwSubjectId(e.target.value)}
                className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
              >
                <option value="">Select entity...</option>
                {catalogEntities.map((ent) => (
                  <option key={ent.id} value={ent.id}>
                    {ent.name} ({ent.slug})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label
                htmlFor="bw-relation"
                className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
              >
                Relation
              </label>
              <select
                id="bw-relation"
                value={bwRelationId}
                onChange={(e) => setBwRelationId(e.target.value)}
                className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
              >
                <option value="">Select relation...</option>
                {catalogRelations.map((rel) => (
                  <option key={rel.id} value={rel.id}>
                    {rel.name} ({rel.slug})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label
                htmlFor="bw-target-mode"
                className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
              >
                Target Mode
              </label>
              <select
                id="bw-target-mode"
                value={bwTargetMode}
                onChange={(e) =>
                  setBwTargetMode(
                    e.target.value === "literal" ? "literal" : "entity"
                  )
                }
                className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
              >
                <option value="entity">Entity Reference</option>
                <option value="literal">Literal Value</option>
              </select>
            </div>
            <div>
              {bwTargetMode === "entity" ? (
                <>
                  <label
                    htmlFor="bw-object-entity"
                    className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                  >
                    Target Entity
                  </label>
                  <select
                    id="bw-object-entity"
                    value={bwObjectEntityId}
                    onChange={(e) => setBwObjectEntityId(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
                  >
                    <option value="">Select target...</option>
                    {catalogEntities.map((ent) => (
                      <option key={ent.id} value={ent.id}>
                        {ent.name} ({ent.slug})
                      </option>
                    ))}
                  </select>
                </>
              ) : (
                <div className="grid grid-cols-2 gap-1.5">
                  <div>
                    <label
                      htmlFor="bw-object-value"
                      className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                    >
                      Value
                    </label>
                    <input
                      id="bw-object-value"
                      type="text"
                      value={bwObjectValue}
                      onChange={(e) => setBwObjectValue(e.target.value)}
                      placeholder="Value"
                      className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2 py-2 text-xs text-[var(--nexa-text-heading)]"
                    />
                  </div>
                  <div>
                    <label
                      htmlFor="bw-object-type"
                      className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                    >
                      Type
                    </label>
                    <select
                      id="bw-object-type"
                      value={bwObjectDatatype}
                      onChange={(e) =>
                        setBwObjectDatatype(e.target.value as ObjectDatatype)
                      }
                      className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2 py-2 text-xs text-[var(--nexa-text-heading)]"
                    >
                      <option value="string">string</option>
                      <option value="number">number</option>
                      <option value="boolean">boolean</option>
                      <option value="datetime">datetime</option>
                      <option value="json">json</option>
                    </select>
                  </div>
                </div>
              )}
            </div>
            <div className="sm:col-span-4 flex justify-end">
              <button
                type="submit"
                disabled={bwRunning}
                data-testid="backward-prove-submit"
                className="nexa-btn-primary px-4 py-2 text-xs"
              >
                {bwRunning ? "Checking Proof..." : "Prove Goal"}
              </button>
            </div>
          </form>

          {bwResult && (
            <div
              data-testid="rules-backward-result"
              className="nexa-inset space-y-2 p-3.5 text-xs"
            >
              <p className="font-medium text-[var(--nexa-text)]">
                Proof Status:{" "}
                <span
                  className={
                    bwResult.proved
                      ? "font-mono text-emerald-700 dark:text-emerald-300"
                      : "font-mono text-amber-700 dark:text-amber-300"
                  }
                >
                  {bwResult.status}
                </span>{" "}
                · Confidence:{" "}
                {bwResult.confidence !== null
                  ? `${Math.round(bwResult.confidence * 100)}%`
                  : "—"}
                {" · "}Supporting facts: {bwResult.supporting_fact_ids.length}
                {" · "}Termination:{" "}
                <span className="font-mono">{bwResult.termination_reason}</span>
              </p>
              {bwResult.proof_tree && (
                <ul className="space-y-1">
                  <ProofNodeTree
                    node={bwResult.proof_tree}
                    formatKey={formatCanonicalKey}
                  />
                </ul>
              )}
            </div>
          )}
        </section>
      )}

      {/* CREATE / EDIT FORM */}
      {formMode !== "closed" && (
        <section
          data-testid="rule-editor-panel"
          className="nexa-panel space-y-4 p-5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-base font-semibold text-[var(--nexa-text-heading)]">
              {formMode === "create"
                ? "Create Declarative Rule"
                : `Edit Rule: ${editingRule?.name ?? ""}`}
            </h2>
            <button
              type="button"
              onClick={() => {
                setFormMode("closed");
                setEditingRule(null);
                setFormError(null);
              }}
              className="rounded-lg border border-[var(--nexa-border-strong)] px-3 py-1 text-xs text-[var(--nexa-text-secondary)] hover:bg-[var(--nexa-surface-hover)]"
            >
              Cancel
            </button>
          </div>

          {formError && (
            <div
              role="alert"
              data-testid="rule-form-error"
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-500/35 bg-rose-50 dark:bg-rose-950/35 px-3.5 py-2.5 text-xs text-rose-800 dark:text-rose-200"
            >
              <span>{formError}</span>
              {versionConflict && editingRule && (
                <button
                  type="button"
                  onClick={() => void handleReloadLatest()}
                  className="rounded border border-rose-400/40 bg-rose-500/20 px-2.5 py-1 font-semibold text-rose-900 dark:text-rose-100"
                >
                  Reload latest
                </button>
              )}
            </div>
          )}

          <form
            onSubmit={(e) => void handleSubmitRule(e)}
            className="space-y-4"
            noValidate
          >
            <div className="grid gap-3 sm:grid-cols-3">
              <div>
                <label
                  htmlFor="rule-slug"
                  className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                >
                  Slug {formMode === "edit" ? "(immutable)" : ""}
                </label>
                <input
                  id="rule-slug"
                  type="text"
                  disabled={formMode === "edit" || submitting}
                  value={slug}
                  onChange={(e) => setSlug(e.target.value)}
                  placeholder="e.g. large-department-rule"
                  className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 font-mono text-xs text-[var(--nexa-text-heading)] disabled:opacity-60"
                />
              </div>
              <div>
                <label
                  htmlFor="rule-name"
                  className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                >
                  Name
                </label>
                <input
                  id="rule-name"
                  type="text"
                  disabled={submitting}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Large Department Classification"
                  className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs text-[var(--nexa-text-heading)]"
                />
              </div>
              <div>
                <label
                  htmlFor="rule-priority"
                  className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                >
                  Priority (-1000 to 1000)
                </label>
                <input
                  id="rule-priority"
                  type="text"
                  disabled={submitting}
                  value={priority}
                  onChange={(e) => setPriority(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs text-[var(--nexa-text-heading)]"
                />
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-3">
              <div className="sm:col-span-2">
                <label
                  htmlFor="rule-description"
                  className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                >
                  Description
                </label>
                <input
                  id="rule-description"
                  type="text"
                  disabled={submitting}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="Classify departments with more than 20 employees as Large."
                  className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs text-[var(--nexa-text-heading)]"
                />
              </div>
              <div>
                <label
                  htmlFor="rule-source"
                  className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                >
                  Provenance Source (optional)
                </label>
                <select
                  id="rule-source"
                  disabled={submitting}
                  value={sourceId}
                  onChange={(e) => setSourceId(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
                >
                  <option value="">None</option>
                  {sources.map((src) => (
                    <option key={src.id} value={src.id}>
                      {src.title}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {/* Editor Mode Switcher */}
            <div className="flex flex-wrap items-center gap-2 border-t border-[var(--nexa-border)] pt-3">
              <button
                type="button"
                data-testid="rule-editor-guided-tab"
                onClick={() => setEditorTab("guided")}
                className={
                  editorTab === "guided"
                    ? "rounded-lg bg-[var(--nexa-surface)] px-3 py-1.5 text-xs font-semibold text-sky-700 dark:text-sky-300 ring-1 ring-sky-500/40"
                    : "rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-3 py-1.5 text-xs text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text-heading)]"
                }
              >
                Guided Builder
              </button>
              <button
                type="button"
                data-testid="rule-editor-json-tab"
                onClick={handleSwitchToJsonTab}
                className={
                  editorTab === "json"
                    ? "rounded-lg bg-[var(--nexa-surface)] px-3 py-1.5 text-xs font-semibold text-sky-700 dark:text-sky-300 ring-1 ring-sky-500/40"
                    : "rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-3 py-1.5 text-xs text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text-heading)]"
                }
              >
                Declarative AST JSON
              </button>
              <label className="ml-auto flex cursor-pointer items-center gap-2 text-xs text-[var(--nexa-text)]">
                <input
                  type="checkbox"
                  checked={isEnabled}
                  onChange={(e) => setIsEnabled(e.target.checked)}
                  className="h-4 w-4 rounded border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] text-sky-500"
                />
                Rule enabled for reasoning
              </label>
            </div>

            {editorTab === "guided" ? (
              <div className="nexa-inset space-y-4 p-4">
                <div className="space-y-2 rounded-xl border border-cyan-400/25 border-l-2 border-l-cyan-400 bg-[var(--nexa-inset)] p-3.5">
                  <p className="text-xs font-semibold text-sky-700 dark:text-cyan-300">
                    IF Condition (Fact Pattern)
                  </p>
                  <div className="grid gap-2.5 sm:grid-cols-4">
                    <div>
                      <label
                        htmlFor="guided-subject-var"
                        className="block text-[11px] text-[var(--nexa-text-muted)]"
                      >
                        Subject Variable
                      </label>
                      <input
                        id="guided-subject-var"
                        type="text"
                        value={guided.subjectVar}
                        onChange={(e) =>
                          setGuided((g) => ({ ...g, subjectVar: e.target.value }))
                        }
                        className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                      />
                    </div>
                    <div>
                      <label
                        htmlFor="guided-relation-slug"
                        className="block text-[11px] text-[var(--nexa-text-muted)]"
                      >
                        Relation Slug
                      </label>
                      <input
                        id="guided-relation-slug"
                        type="text"
                        placeholder="employee-count"
                        value={guided.relationSlug}
                        onChange={(e) =>
                          setGuided((g) => ({
                            ...g,
                            relationSlug: e.target.value,
                          }))
                        }
                        className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                      />
                    </div>
                    <div>
                      <label
                        htmlFor="guided-object-mode"
                        className="block text-[11px] text-[var(--nexa-text-muted)]"
                      >
                        Object Type
                      </label>
                      <select
                        id="guided-object-mode"
                        value={guided.objectMode}
                        onChange={(e) =>
                          setGuided((g) => ({
                            ...g,
                            objectMode: e.target.value as GuidedRuleInput["objectMode"],
                          }))
                        }
                        className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                      >
                        <option value="var">Variable (?n)</option>
                        <option value="entity_ref">Entity Slug</option>
                        <option value="literal">Literal Value</option>
                      </select>
                    </div>
                    <div>
                      <label
                        htmlFor="guided-object-value"
                        className="block text-[11px] text-[var(--nexa-text-muted)]"
                      >
                        Object Var / Value
                      </label>
                      <input
                        id="guided-object-value"
                        type="text"
                        value={guided.objectValue}
                        onChange={(e) =>
                          setGuided((g) => ({
                            ...g,
                            objectValue: e.target.value,
                          }))
                        }
                        className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                      />
                    </div>
                  </div>
                </div>

                <div className="space-y-2 border-t border-[var(--nexa-border)] pt-3">
                  <label className="flex cursor-pointer items-center gap-2 text-xs font-semibold text-sky-700 dark:text-sky-300">
                    <input
                      type="checkbox"
                      checked={guided.useComparison}
                      onChange={(e) =>
                        setGuided((g) => ({
                          ...g,
                          useComparison: e.target.checked,
                        }))
                      }
                      className="h-3.5 w-3.5 rounded border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)]"
                    />
                    AND Comparison Condition
                  </label>
                  {guided.useComparison && (
                    <div className="grid gap-2.5 sm:grid-cols-4">
                      <div>
                        <label
                          htmlFor="guided-comp-var"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Variable
                        </label>
                        <input
                          id="guided-comp-var"
                          type="text"
                          value={guided.compLeftVar}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              compLeftVar: e.target.value,
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                        />
                      </div>
                      <div>
                        <label
                          htmlFor="guided-comp-op"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Operator
                        </label>
                        <select
                          id="guided-comp-op"
                          value={guided.compOperator}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              compOperator: e.target.value as ComparisonOperator,
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                        >
                          <option value="gt">gt (&gt;)</option>
                          <option value="gte">gte (&gt;=)</option>
                          <option value="lt">lt (&lt;)</option>
                          <option value="lte">lte (&lt;=)</option>
                          <option value="eq">eq (=)</option>
                          <option value="ne">ne (!=)</option>
                          <option value="contains">contains</option>
                          <option value="starts_with">starts_with</option>
                        </select>
                      </div>
                      <div>
                        <label
                          htmlFor="guided-comp-datatype"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Datatype
                        </label>
                        <select
                          id="guided-comp-datatype"
                          value={guided.compDatatype}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              compDatatype: e.target.value as GuidedRuleInput["compDatatype"],
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                        >
                          <option value="number">number</option>
                          <option value="string">string</option>
                          <option value="boolean">boolean</option>
                          <option value="datetime">datetime</option>
                        </select>
                      </div>
                      <div>
                        <label
                          htmlFor="guided-comp-value"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Threshold / Value
                        </label>
                        <input
                          id="guided-comp-value"
                          type="text"
                          placeholder="20"
                          value={guided.compValue}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              compValue: e.target.value,
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                        />
                      </div>
                    </div>
                  )}
                </div>

                <div className="space-y-3 rounded-xl border border-emerald-400/25 border-l-2 border-l-emerald-400 bg-[var(--nexa-inset)] p-3.5">
                  <p className="text-xs font-semibold text-emerald-700 dark:text-emerald-300">
                    THEN Consequence (Conclusions)
                  </p>
                  <label className="flex cursor-pointer items-center gap-2 text-xs text-[var(--nexa-text)]">
                    <input
                      type="checkbox"
                      checked={guided.enableAssertFact}
                      onChange={(e) =>
                        setGuided((g) => ({
                          ...g,
                          enableAssertFact: e.target.checked,
                        }))
                      }
                      className="h-3.5 w-3.5 rounded border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)]"
                    />
                    Assert Derived Fact
                  </label>
                  {guided.enableAssertFact && (
                    <div className="grid gap-2.5 sm:grid-cols-4">
                      <div>
                        <label
                          htmlFor="guided-assert-subj"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Subject Var
                        </label>
                        <input
                          id="guided-assert-subj"
                          type="text"
                          value={guided.assertSubjectVar}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              assertSubjectVar: e.target.value,
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                        />
                      </div>
                      <div>
                        <label
                          htmlFor="guided-assert-rel"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Relation Slug
                        </label>
                        <input
                          id="guided-assert-rel"
                          type="text"
                          value={guided.assertRelationSlug}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              assertRelationSlug: e.target.value,
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                        />
                      </div>
                      <div>
                        <label
                          htmlFor="guided-assert-mode"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Target Type
                        </label>
                        <select
                          id="guided-assert-mode"
                          value={guided.assertObjectMode}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              assertObjectMode: e.target.value as GuidedRuleInput["assertObjectMode"],
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                        >
                          <option value="entity_ref">Entity Slug</option>
                          <option value="literal">Literal Value</option>
                          <option value="var">Bound Variable</option>
                        </select>
                      </div>
                      <div>
                        <label
                          htmlFor="guided-assert-val"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Target Slug / Value
                        </label>
                        <input
                          id="guided-assert-val"
                          type="text"
                          value={guided.assertObjectValue}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              assertObjectValue: e.target.value,
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                        />
                      </div>
                      <p className="sm:col-span-4 text-[11px] text-[var(--nexa-text-muted)]">
                        Ensure the conclusion{" "}
                        <code className="text-sky-700 dark:text-cyan-300">Relation Slug</code>{" "}
                        exists in Knowledge Base → Entities &amp; Relations (and
                        the target entity exists when{" "}
                        <code className="text-sky-700 dark:text-cyan-300">Target Type</code> is{" "}
                        <strong>Entity Slug</strong>; choose{" "}
                        <strong>Literal Value</strong> for plain strings).
                      </p>
                    </div>
                  )}

                  <label className="flex cursor-pointer items-center gap-2 text-xs text-[var(--nexa-text)]">
                    <input
                      type="checkbox"
                      checked={guided.enableEmitFlag}
                      onChange={(e) =>
                        setGuided((g) => ({
                          ...g,
                          enableEmitFlag: e.target.checked,
                        }))
                      }
                      className="h-3.5 w-3.5 rounded border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)]"
                    />
                    Emit Reasoning Flag
                  </label>
                  {guided.enableEmitFlag && (
                    <div className="grid gap-2.5 sm:grid-cols-4">
                      <div>
                        <label
                          htmlFor="guided-flag-code"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Flag Code
                        </label>
                        <input
                          id="guided-flag-code"
                          type="text"
                          placeholder="large-department"
                          value={guided.flagCode}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              flagCode: e.target.value,
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                        />
                      </div>
                      <div>
                        <label
                          htmlFor="guided-flag-target"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Target Var
                        </label>
                        <input
                          id="guided-flag-target"
                          type="text"
                          value={guided.flagTargetVar}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              flagTargetVar: e.target.value,
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                        />
                      </div>
                      <div>
                        <label
                          htmlFor="guided-flag-severity"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Severity
                        </label>
                        <select
                          id="guided-flag-severity"
                          value={guided.flagSeverity}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              flagSeverity: e.target.value as RuleFlagSeverity,
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                        >
                          <option value="info">info</option>
                          <option value="warning">warning</option>
                          <option value="critical">critical</option>
                        </select>
                      </div>
                      <div>
                        <label
                          htmlFor="guided-flag-msg"
                          className="block text-[11px] text-[var(--nexa-text-muted)]"
                        >
                          Message Template
                        </label>
                        <input
                          id="guided-flag-msg"
                          type="text"
                          placeholder="?d exceeds 20 employees"
                          value={guided.flagMessageTemplate}
                          onChange={(e) =>
                            setGuided((g) => ({
                              ...g,
                              flagMessageTemplate: e.target.value,
                            }))
                          }
                          className="mt-1 w-full rounded border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                        />
                      </div>
                    </div>
                  )}
                </div>
              </div>
            ) : (
              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label
                    htmlFor="rule-condition-json"
                    className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                  >
                    Condition AST JSON
                  </label>
                  <textarea
                    id="rule-condition-json"
                    rows={10}
                    value={conditionJson}
                    onChange={(e) => setConditionJson(e.target.value)}
                    className="nexa-scroll mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 font-mono text-[11px] text-[var(--nexa-text)]"
                  />
                </div>
                <div>
                  <label
                    htmlFor="rule-conclusions-json"
                    className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                  >
                    Conclusions AST JSON Array
                  </label>
                  <textarea
                    id="rule-conclusions-json"
                    rows={10}
                    value={conclusionsJson}
                    onChange={(e) => setConclusionsJson(e.target.value)}
                    className="nexa-scroll mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 font-mono text-[11px] text-[var(--nexa-text)]"
                  />
                </div>
              </div>
            )}

            <div className="flex justify-end gap-2">
              <button
                type="submit"
                disabled={submitting}
                data-testid="rule-submit-button"
                className="nexa-btn-primary px-4 py-2 text-xs"
              >
                {submitting
                  ? "Saving..."
                  : formMode === "create"
                    ? "Create Rule"
                    : "Save Rule"}
              </button>
            </div>
          </form>
        </section>
      )}

      {/* FILTERS */}
      <div className="nexa-panel flex flex-wrap items-center gap-2 p-4">
        <input
          type="search"
          aria-label="Search rules"
          placeholder="Search rules by name or slug..."
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          className="min-w-[180px] flex-1 rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-1.5 text-xs text-[var(--nexa-text-heading)] placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
        />
        <select
          aria-label="Filter rules by status"
          value={statusFilter}
          onChange={(e) =>
            setStatusFilter(
              e.target.value === "archived" ? "archived" : "active"
            )
          }
          className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text)]"
        >
          <option value="active">Active rules</option>
          <option value="archived">Archived rules</option>
        </select>
        <select
          aria-label="Filter rules by enabled state"
          value={enabledFilter}
          onChange={(e) =>
            setEnabledFilter(
              e.target.value === "enabled" || e.target.value === "disabled"
                ? e.target.value
                : "all"
            )
          }
          className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text)]"
        >
          <option value="all">All enabled states</option>
          <option value="enabled">Enabled only</option>
          <option value="disabled">Disabled only</option>
        </select>
        <select
          aria-label="Filter rules by scope"
          value={scopeFilter}
          onChange={(e) =>
            setScopeFilter(
              e.target.value === "user" || e.target.value === "system"
                ? e.target.value
                : "all"
            )
          }
          className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text)]"
        >
          <option value="all">All scopes</option>
          <option value="user">My private rules</option>
          <option value="system">System rules</option>
        </select>
      </div>

      {/* RULES LIST */}
      {loading ? (
        <div className="py-10 text-center text-xs text-[var(--nexa-text-muted)]">
          Loading declarative rules...
        </div>
      ) : rules.length === 0 ? (
        <div className="rounded-2xl border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-6 text-center">
          <p className="text-sm font-medium text-[var(--nexa-text)]">
            No declarative rules found
          </p>
          <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
            Create a rule to classify entities or emit deterministic flags
            during grounded agent turns.
          </p>
        </div>
      ) : (
        <div className="space-y-3" data-testid="knowledge-rules-list">
          <p className="text-xs text-[var(--nexa-text-muted)]">
            Showing {rules.length} of {totalRules} rule
            {totalRules === 1 ? "" : "s"}
          </p>
          {rules.map((rule) => {
            const isBusy = busyRuleId === rule.id;
            const isAstOpen = expandedAstId === rule.id;
            const confirmingDelete = confirmDeleteRuleId === rule.id;
            return (
              <article
                key={rule.id}
                data-testid={`knowledge-rule-item-${rule.slug}`}
                className="nexa-panel p-4"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                        {rule.name}
                      </h3>
                      <span className="rounded bg-[var(--nexa-surface)] px-1.5 py-0.5 font-mono text-[11px] text-sky-700 dark:text-cyan-300">
                        {rule.slug}
                      </span>
                      <span
                        className={
                          rule.is_enabled && rule.status === "active"
                            ? "rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-700 dark:text-emerald-300"
                            : "rounded-full border border-amber-500/35 bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-700 dark:text-amber-300"
                        }
                      >
                        {rule.status === "archived"
                          ? "archived"
                          : rule.is_enabled
                            ? "enabled"
                            : "disabled"}
                      </span>
                      <span className="rounded-full border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2 py-0.5 text-[10px] text-[var(--nexa-text-secondary)]">
                        {rule.scope}
                      </span>
                      <span className="nexa-tabular font-mono text-[11px] text-[var(--nexa-text-muted)]">
                        priority {rule.priority} · spec {rule.specificity} · v
                        {rule.version}
                      </span>
                    </div>

                    {rule.description && (
                      <p className="text-xs text-[var(--nexa-text-secondary)]">
                        {rule.description}
                      </p>
                    )}

                    <div className="grid gap-2 pt-1 sm:grid-cols-2">
                      <div className="break-words rounded-xl border border-cyan-400/20 border-l-2 border-l-cyan-400 bg-[var(--nexa-inset)] px-3 py-2 font-mono text-[11px] text-[var(--nexa-text)]">
                        <span className="font-semibold text-sky-700 dark:text-cyan-300">
                          IF{" "}
                        </span>
                        {formatRuleConditionSummary(rule.condition)}
                      </div>
                      <div className="break-words rounded-xl border border-emerald-400/20 border-l-2 border-l-emerald-400 bg-[var(--nexa-inset)] px-3 py-2 font-mono text-[11px] text-[var(--nexa-text)]">
                        <span className="font-semibold text-emerald-700 dark:text-emerald-300">
                          THEN{" "}
                        </span>
                        {rule.conclusions
                          .map(formatRuleConclusionSummary)
                          .join(" ; ")}
                      </div>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() =>
                        setExpandedAstId(isAstOpen ? null : rule.id)
                      }
                      className="rounded-md border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-text-secondary)] hover:bg-[var(--nexa-surface-hover)]"
                    >
                      {isAstOpen ? "Hide AST" : "Inspect AST"}
                    </button>
                    {rule.scope === "user" && rule.status === "active" && (
                      <>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleToggleEnabled(rule)}
                          className="rounded-md border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-text)] hover:bg-[var(--nexa-surface-hover)] disabled:opacity-50"
                        >
                          {rule.is_enabled ? "Disable" : "Enable"}
                        </button>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => startEdit(rule)}
                          className="rounded-md border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-text)] hover:bg-[var(--nexa-surface-hover)] disabled:opacity-50"
                        >
                          Edit
                        </button>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleArchiveRule(rule)}
                          className="rounded-md border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1 text-[11px] font-medium text-amber-700 dark:text-amber-300 hover:bg-[var(--nexa-surface-hover)] disabled:opacity-50"
                        >
                          Archive
                        </button>
                      </>
                    )}
                    {rule.scope === "user" && (
                      <>
                        {confirmingDelete ? (
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void handleDeleteRule(rule)}
                            className="rounded-md bg-rose-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-rose-500"
                          >
                            Confirm delete
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => setConfirmDeleteRuleId(rule.id)}
                            className="rounded-md border border-rose-500/35 bg-rose-50 dark:bg-rose-950/30 px-2.5 py-1 text-[11px] font-medium text-rose-800 dark:text-rose-200 hover:bg-rose-100 dark:hover:bg-rose-950/60"
                          >
                            Delete
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </div>

                {isAstOpen && (
                  <pre className="nexa-scroll mt-3 max-h-64 overflow-auto rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-inset)] p-3 font-mono text-[11px] text-[var(--nexa-text-secondary)]">
                    {JSON.stringify(
                      {
                        ast_schema_version: rule.ast_schema_version,
                        condition: rule.condition,
                        conclusions: rule.conclusions,
                      },
                      null,
                      2
                    )}
                  </pre>
                )}
              </article>
            );
          })}

          {hasMore && (
            <button
              type="button"
              onClick={() => void loadRules(true, rules.length)}
              className="w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs font-medium text-[var(--nexa-text)] hover:bg-[var(--nexa-surface-hover)]"
            >
              Load more rules
            </button>
          )}
        </div>
      )}
    </div>
  );
}
