"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AuthForm } from "@/components/auth/AuthForm";
import { useAuth } from "@/context/AuthProvider";
import { ApiHttpError } from "@/lib/api";
import { sanitizeDisplayString } from "@/lib/groundingMetadata";
import { sanitizeSafeHttpUri } from "@/lib/knowledgeEvidenceApi";
import {
  acquireKnowledgeCsvTriples,
  acquireKnowledgeDocument,
  acquireKnowledgeJsonBundle,
  archiveKnowledgeSource,
  createKnowledgeEntity,
  createKnowledgeFact,
  createKnowledgeRelation,
  deleteKnowledgeEntity,
  deleteKnowledgeFact,
  deleteKnowledgeRelation,
  deleteKnowledgeSource,
  getKnowledgeFact,
  listKnowledgeEntities,
  listKnowledgeFacts,
  listKnowledgeRelations,
  listKnowledgeSourceSegments,
  listKnowledgeSources,
  updateKnowledgeFact,
} from "@/lib/knowledgeApi";
import type {
  AcquisitionResponse,
  KnowledgeDocumentSegment,
  KnowledgeEntity,
  KnowledgeFact,
  KnowledgeRelation,
  KnowledgeScope,
  KnowledgeSource,
  ListableKnowledgeStatus,
  ObjectDatatype,
  SourceType,
  VerificationStatus,
} from "@/types/knowledge";

type KnowledgeTab = "sources" | "facts" | "entities";
type AcquisitionMode = "json_bundle" | "csv" | "document";

const PAGE_LIMIT = 50;

function formatKnowledgeApiError(error: unknown, fallback: string): string {
  if (error instanceof ApiHttpError) {
    const clean = sanitizeDisplayString(error.message, 280) || fallback;
    return error.requestId ? `${clean} (request_id=${error.requestId})` : clean;
  }
  return fallback;
}

function formatDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleString();
}

function getTabFromUrl(): KnowledgeTab {
  if (typeof window === "undefined") {
    return "sources";
  }
  const tabParam = new URLSearchParams(window.location.search).get("tab");
  if (tabParam === "facts" || tabParam === "entities" || tabParam === "sources") {
    return tabParam;
  }
  return "sources";
}

export function KnowledgeWorkspace() {
  const { status: authStatus, user } = useAuth();
  const [activeTab, setActiveTab] = useState<KnowledgeTab>("sources");

  useEffect(() => {
    setActiveTab(getTabFromUrl());
  }, []);

  // Shared lookup lists & catalog state
  const [sources, setSources] = useState<KnowledgeSource[]>([]);
  const [sourcesTotal, setSourcesTotal] = useState(0);
  const [sourcesHasMore, setSourcesHasMore] = useState(false);
  const [sourcesLoading, setSourcesLoading] = useState(false);
  const [sourcesStatusFilter, setSourcesStatusFilter] =
    useState<ListableKnowledgeStatus>("active");
  const [sourcesScopeFilter, setSourcesScopeFilter] = useState<
    "all" | KnowledgeScope
  >("all");

  const [entities, setEntities] = useState<KnowledgeEntity[]>([]);
  const [entitiesTotal, setEntitiesTotal] = useState(0);
  const [entitiesHasMore, setEntitiesHasMore] = useState(false);
  const [entitiesLoading, setEntitiesLoading] = useState(false);
  const [entitySearch, setEntitySearch] = useState("");
  const [debouncedEntitySearch, setDebouncedEntitySearch] = useState("");
  const [entitiesScopeFilter, setEntitiesScopeFilter] = useState<
    "all" | KnowledgeScope
  >("all");

  const [relations, setRelations] = useState<KnowledgeRelation[]>([]);
  const [relationsTotal, setRelationsTotal] = useState(0);
  const [relationsHasMore, setRelationsHasMore] = useState(false);
  const [relationsLoading, setRelationsLoading] = useState(false);

  const [facts, setFacts] = useState<KnowledgeFact[]>([]);
  const [factsTotal, setFactsTotal] = useState(0);
  const [factsHasMore, setFactsHasMore] = useState(false);
  const [factsLoading, setFactsLoading] = useState(false);
  const [factsStatusFilter, setFactsStatusFilter] = useState<
    "all" | VerificationStatus
  >("all");
  const [factsScopeFilter, setFactsScopeFilter] = useState<
    "all" | KnowledgeScope
  >("all");
  const [sourceSearch, setSourceSearch] = useState("");
  const [factSearch, setFactSearch] = useState("");

  // Independent unfiltered active catalogs so Fact creation dropdowns and SPO labels
  // stay populated even when Sources/Entities filters are narrowed or archived.
  const [catalogSources, setCatalogSources] = useState<KnowledgeSource[]>([]);
  const [catalogEntities, setCatalogEntities] = useState<KnowledgeEntity[]>([]);
  const [catalogRelations, setCatalogRelations] = useState<KnowledgeRelation[]>([]);

  // Inline fact editor state (verification status + confidence with optimistic concurrency)
  const [editingFactId, setEditingFactId] = useState<string | null>(null);
  const [editFactStatus, setEditFactStatus] =
    useState<VerificationStatus>("verified");
  const [editFactConfidence, setEditFactConfidence] = useState("1.0");

  // Feedback banners
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [statusBanner, setStatusBanner] = useState<string | null>(null);

  // Source segments & delete confirmation
  const [expandedSourceId, setExpandedSourceId] = useState<string | null>(null);
  const [sourceSegments, setSourceSegments] = useState<
    KnowledgeDocumentSegment[]
  >([]);
  const [segmentsLoading, setSegmentsLoading] = useState(false);
  const [busySourceId, setBusySourceId] = useState<string | null>(null);
  const [confirmDeleteSourceId, setConfirmDeleteSourceId] = useState<
    string | null
  >(null);

  // Selected fact detail
  const [selectedFact, setSelectedFact] = useState<KnowledgeFact | null>(null);
  const [selectedFactLoading, setSelectedFactLoading] = useState(false);
  const [busyFactId, setBusyFactId] = useState<string | null>(null);
  const [confirmDeleteFactId, setConfirmDeleteFactId] = useState<string | null>(
    null
  );

  // Acquisition form
  const [acqMode, setAcqMode] = useState<AcquisitionMode>("json_bundle");
  const [acqTitle, setAcqTitle] = useState("");
  const [acqUri, setAcqUri] = useState("");
  const [acqJson, setAcqJson] = useState("");
  const [acqCsv, setAcqCsv] = useState("");
  const [acqDocFormat, setAcqDocFormat] = useState<"markdown" | "plain_text">(
    "markdown"
  );
  const [acqDocType, setAcqDocType] = useState<SourceType>("document");
  const [acqDocContent, setAcqDocContent] = useState("");
  const [acqSubmitting, setAcqSubmitting] = useState(false);
  const [lastAcquisition, setLastAcquisition] =
    useState<AcquisitionResponse | null>(null);

  // Fact creation form
  const [showCreateFact, setShowCreateFact] = useState(false);
  const [factSubjectId, setFactSubjectId] = useState("");
  const [factRelationId, setFactRelationId] = useState("");
  const [factTargetMode, setFactTargetMode] = useState<"literal" | "entity">(
    "literal"
  );
  const [factObjectEntityId, setFactObjectEntityId] = useState("");
  const [factObjectValue, setFactObjectValue] = useState("");
  const [factObjectDatatype, setFactObjectDatatype] =
    useState<ObjectDatatype>("string");
  const [factConfidence, setFactConfidence] = useState("1.0");
  const [factVerification, setFactVerification] =
    useState<VerificationStatus>("verified");
  const [factEvidenceSourceId, setFactEvidenceSourceId] = useState("");
  const [factEvidenceExcerpt, setFactEvidenceExcerpt] = useState("");
  const [factSubmitting, setFactSubmitting] = useState(false);

  // Entity & Relation creation forms
  const [showCreateEntity, setShowCreateEntity] = useState(false);
  const [newEntitySlug, setNewEntitySlug] = useState("");
  const [newEntityName, setNewEntityName] = useState("");
  const [newEntityType, setNewEntityType] = useState("concept");
  const [newEntityDesc, setNewEntityDesc] = useState("");
  const [entitySubmitting, setEntitySubmitting] = useState(false);
  const [busyEntityId, setBusyEntityId] = useState<string | null>(null);

  const [showCreateRelation, setShowCreateRelation] = useState(false);
  const [newRelSlug, setNewRelSlug] = useState("");
  const [newRelName, setNewRelName] = useState("");
  const [newRelDesc, setNewRelDesc] = useState("");
  const [relSubmitting, setRelSubmitting] = useState(false);
  const [busyRelId, setBusyRelId] = useState<string | null>(null);

  const loadEpochRef = useRef(0);
  const sourcesSeqRef = useRef(0);
  const entitiesSeqRef = useRef(0);
  const relationsSeqRef = useRef(0);
  const factsSeqRef = useRef(0);
  const detailSeqRef = useRef(0);
  const sourcesAbortRef = useRef<AbortController | null>(null);
  const entitiesAbortRef = useRef<AbortController | null>(null);
  const relationsAbortRef = useRef<AbortController | null>(null);
  const factsAbortRef = useRef<AbortController | null>(null);
  const detailAbortRef = useRef<AbortController | null>(null);
  const catalogAbortRef = useRef<AbortController | null>(null);

  const loadCatalogs = useCallback(async () => {
    const epoch = loadEpochRef.current;
    catalogAbortRef.current?.abort();
    const controller = new AbortController();
    catalogAbortRef.current = controller;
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
        setCatalogSources(srcRes.value.items);
      }
      if (entRes.status === "fulfilled") {
        setCatalogEntities(entRes.value.items);
      }
      if (relRes.status === "fulfilled") {
        setCatalogRelations(relRes.value.items);
      }
    } catch {
      // Non-blocking catalog refresh
    }
  }, []);

  const loadSources = useCallback(
    async (append = false, offset = 0) => {
      const epoch = loadEpochRef.current;
      const seq = ++sourcesSeqRef.current;
      sourcesAbortRef.current?.abort();
      const controller = new AbortController();
      sourcesAbortRef.current = controller;
      setSourcesLoading(!append);
      try {
        const page = await listKnowledgeSources(
          {
            status: sourcesStatusFilter,
            ...(sourcesScopeFilter !== "all"
              ? { scope: sourcesScopeFilter }
              : {}),
            limit: PAGE_LIMIT,
            offset,
          },
          controller.signal
        );
        if (
          epoch !== loadEpochRef.current ||
          seq !== sourcesSeqRef.current ||
          controller.signal.aborted
        ) {
          return;
        }
        setSources((prev) => (append ? [...prev, ...page.items] : page.items));
        setSourcesTotal(page.total);
        setSourcesHasMore(page.has_more);
      } catch (error) {
        if (
          epoch === loadEpochRef.current &&
          seq === sourcesSeqRef.current &&
          !controller.signal.aborted
        ) {
          setErrorBanner(
            formatKnowledgeApiError(error, "Unable to load knowledge sources.")
          );
        }
      } finally {
        if (epoch === loadEpochRef.current && seq === sourcesSeqRef.current) {
          setSourcesLoading(false);
        }
      }
    },
    [sourcesStatusFilter, sourcesScopeFilter]
  );

  const loadEntities = useCallback(
    async (append = false, offset = 0) => {
      const epoch = loadEpochRef.current;
      const seq = ++entitiesSeqRef.current;
      entitiesAbortRef.current?.abort();
      const controller = new AbortController();
      entitiesAbortRef.current = controller;
      setEntitiesLoading(!append);
      try {
        const page = await listKnowledgeEntities(
          {
            status: "active",
            ...(entitiesScopeFilter !== "all"
              ? { scope: entitiesScopeFilter }
              : {}),
            ...(debouncedEntitySearch.trim()
              ? { q: debouncedEntitySearch.trim() }
              : {}),
            limit: PAGE_LIMIT,
            offset,
          },
          controller.signal
        );
        if (
          epoch !== loadEpochRef.current ||
          seq !== entitiesSeqRef.current ||
          controller.signal.aborted
        ) {
          return;
        }
        setEntities((prev) => (append ? [...prev, ...page.items] : page.items));
        setEntitiesTotal(page.total);
        setEntitiesHasMore(page.has_more);
      } catch (error) {
        if (
          epoch === loadEpochRef.current &&
          seq === entitiesSeqRef.current &&
          !controller.signal.aborted
        ) {
          setErrorBanner(
            formatKnowledgeApiError(error, "Unable to load knowledge entities.")
          );
        }
      } finally {
        if (epoch === loadEpochRef.current && seq === entitiesSeqRef.current) {
          setEntitiesLoading(false);
        }
      }
    },
    [entitiesScopeFilter, debouncedEntitySearch]
  );

  const loadRelations = useCallback(async (append = false, offset = 0) => {
    const epoch = loadEpochRef.current;
    const seq = ++relationsSeqRef.current;
    relationsAbortRef.current?.abort();
    const controller = new AbortController();
    relationsAbortRef.current = controller;
    setRelationsLoading(!append);
    try {
      const page = await listKnowledgeRelations(
        {
          status: "active",
          limit: PAGE_LIMIT,
          offset,
        },
        controller.signal
      );
      if (
        epoch !== loadEpochRef.current ||
        seq !== relationsSeqRef.current ||
        controller.signal.aborted
      ) {
        return;
      }
      setRelations((prev) => (append ? [...prev, ...page.items] : page.items));
      setRelationsTotal(page.total);
      setRelationsHasMore(page.has_more);
    } catch (error) {
      if (
        epoch === loadEpochRef.current &&
        seq === relationsSeqRef.current &&
        !controller.signal.aborted
      ) {
        setErrorBanner(
          formatKnowledgeApiError(error, "Unable to load knowledge relations.")
        );
      }
    } finally {
      if (epoch === loadEpochRef.current && seq === relationsSeqRef.current) {
        setRelationsLoading(false);
      }
    }
  }, []);

  const loadFacts = useCallback(
    async (append = false, offset = 0) => {
      const epoch = loadEpochRef.current;
      const seq = ++factsSeqRef.current;
      factsAbortRef.current?.abort();
      const controller = new AbortController();
      factsAbortRef.current = controller;
      setFactsLoading(!append);
      try {
        const page = await listKnowledgeFacts(
          {
            ...(factsScopeFilter !== "all" ? { scope: factsScopeFilter } : {}),
            ...(factsStatusFilter !== "all"
              ? { verification_status: factsStatusFilter }
              : {}),
            limit: PAGE_LIMIT,
            offset,
          },
          controller.signal
        );
        if (
          epoch !== loadEpochRef.current ||
          seq !== factsSeqRef.current ||
          controller.signal.aborted
        ) {
          return;
        }
        setFacts((prev) => (append ? [...prev, ...page.items] : page.items));
        setFactsTotal(page.total);
        setFactsHasMore(page.has_more);
      } catch (error) {
        if (
          epoch === loadEpochRef.current &&
          seq === factsSeqRef.current &&
          !controller.signal.aborted
        ) {
          setErrorBanner(
            formatKnowledgeApiError(error, "Unable to load knowledge facts.")
          );
        }
      } finally {
        if (epoch === loadEpochRef.current && seq === factsSeqRef.current) {
          setFactsLoading(false);
        }
      }
    },
    [factsScopeFilter, factsStatusFilter]
  );

  const refreshAllKnowledge = useCallback(async () => {
    await Promise.all([
      loadSources(false, 0),
      loadEntities(false, 0),
      loadRelations(false, 0),
      loadFacts(false, 0),
      loadCatalogs(),
    ]);
  }, [loadSources, loadEntities, loadRelations, loadFacts, loadCatalogs]);

  // Reset cleanly on account change or logout
  const userId = user?.id ?? null;
  useEffect(() => {
    loadEpochRef.current += 1;
    sourcesAbortRef.current?.abort();
    entitiesAbortRef.current?.abort();
    relationsAbortRef.current?.abort();
    factsAbortRef.current?.abort();
    detailAbortRef.current?.abort();
    catalogAbortRef.current?.abort();
    setActiveTab(userId ? getTabFromUrl() : "sources");
    setSources([]);
    setSourcesTotal(0);
    setSourcesHasMore(false);
    setSourcesStatusFilter("active");
    setSourcesScopeFilter("all");
    setSourceSearch("");
    setEntities([]);
    setEntitiesTotal(0);
    setEntitiesHasMore(false);
    setEntitySearch("");
    setDebouncedEntitySearch("");
    setEntitiesScopeFilter("all");
    setRelations([]);
    setRelationsTotal(0);
    setRelationsHasMore(false);
    setFacts([]);
    setFactsTotal(0);
    setFactsHasMore(false);
    setFactsStatusFilter("all");
    setFactsScopeFilter("all");
    setFactSearch("");
    setCatalogSources([]);
    setCatalogEntities([]);
    setCatalogRelations([]);
    setEditingFactId(null);
    setSelectedFact(null);
    setExpandedSourceId(null);
    setSourceSegments([]);
    setConfirmDeleteSourceId(null);
    setConfirmDeleteFactId(null);
    setAcqTitle("");
    setAcqUri("");
    setAcqJson("");
    setAcqCsv("");
    setAcqDocContent("");
    setShowCreateFact(false);
    setFactSubjectId("");
    setFactRelationId("");
    setFactObjectEntityId("");
    setFactObjectValue("");
    setFactEvidenceSourceId("");
    setFactEvidenceExcerpt("");
    setShowCreateEntity(false);
    setNewEntitySlug("");
    setNewEntityName("");
    setNewEntityDesc("");
    setShowCreateRelation(false);
    setNewRelSlug("");
    setNewRelName("");
    setNewRelDesc("");
    setErrorBanner(null);
    setStatusBanner(null);
    setLastAcquisition(null);
    if (authStatus === "authenticated" && userId) {
      void loadRelations(false, 0);
      void loadCatalogs();
    }
  }, [authStatus, userId, loadRelations, loadCatalogs]);

  // Reload filtered slices on filter/user changes when authenticated
  useEffect(() => {
    if (authStatus === "authenticated" && userId) {
      void loadSources(false, 0);
    }
  }, [authStatus, userId, loadSources]);

  useEffect(() => {
    if (authStatus === "authenticated" && userId) {
      void loadFacts(false, 0);
    }
  }, [authStatus, userId, loadFacts]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedEntitySearch(entitySearch);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [entitySearch]);

  useEffect(() => {
    if (authStatus === "authenticated" && userId) {
      void loadEntities(false, 0);
    }
  }, [authStatus, userId, loadEntities]);

  const entityMap = useMemo(() => {
    const map = new Map<string, KnowledgeEntity>();
    for (const item of catalogEntities) {
      map.set(item.id, item);
    }
    for (const item of entities) {
      map.set(item.id, item);
    }
    return map;
  }, [catalogEntities, entities]);

  const relationMap = useMemo(() => {
    const map = new Map<string, KnowledgeRelation>();
    for (const item of catalogRelations) {
      map.set(item.id, item);
    }
    for (const item of relations) {
      map.set(item.id, item);
    }
    return map;
  }, [catalogRelations, relations]);

  const sourceMap = useMemo(() => {
    const map = new Map<string, KnowledgeSource>();
    for (const item of catalogSources) {
      map.set(item.id, item);
    }
    for (const item of sources) {
      map.set(item.id, item);
    }
    return map;
  }, [catalogSources, sources]);

  const activeCatalogSources = useMemo(() => {
    const seen = new Map<string, KnowledgeSource>();
    for (const src of [...catalogSources, ...sources]) {
      if (src.status === "active") {
        seen.set(src.id, src);
      }
    }
    return Array.from(seen.values());
  }, [catalogSources, sources]);

  const activeCatalogEntities = useMemo(() => {
    const seen = new Map<string, KnowledgeEntity>();
    for (const ent of [...catalogEntities, ...entities]) {
      if (ent.status === "active") {
        seen.set(ent.id, ent);
      }
    }
    return Array.from(seen.values());
  }, [catalogEntities, entities]);

  const activeCatalogRelations = useMemo(() => {
    const seen = new Map<string, KnowledgeRelation>();
    for (const rel of [...catalogRelations, ...relations]) {
      if (rel.status === "active") {
        seen.set(rel.id, rel);
      }
    }
    return Array.from(seen.values());
  }, [catalogRelations, relations]);

  const visibleSources = useMemo(() => {
    const q = sourceSearch.trim().toLowerCase();
    if (!q) {
      return sources;
    }
    return sources.filter(
      (s) =>
        s.title.toLowerCase().includes(q) ||
        s.source_type.toLowerCase().includes(q) ||
        (s.uri?.toLowerCase().includes(q) ?? false)
    );
  }, [sources, sourceSearch]);

  const visibleFacts = useMemo(() => {
    const q = factSearch.trim().toLowerCase();
    if (!q) {
      return facts;
    }
    return facts.filter((fact) => {
      const subj = entityMap.get(fact.subject_entity_id);
      const rel = relationMap.get(fact.relation_id);
      const obj = fact.object_entity_id ? entityMap.get(fact.object_entity_id) : undefined;
      const haystack = [
        subj?.name,
        subj?.slug,
        rel?.slug,
        rel?.name,
        obj?.name,
        obj?.slug,
        fact.object_value,
        fact.verification_status,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [facts, factSearch, entityMap, relationMap]);

  const handleAcquireSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (acqSubmitting) {
      return;
    }
    setErrorBanner(null);
    setStatusBanner(null);
    setLastAcquisition(null);

    const title = acqTitle.trim();
    if (!title) {
      setErrorBanner("Source title is required.");
      return;
    }
    const uri = acqUri.trim() || null;

    setAcqSubmitting(true);
    try {
      let result: AcquisitionResponse;
      if (acqMode === "json_bundle") {
        if (!acqJson.trim()) {
          setErrorBanner("Structured JSON payload is required.");
          return;
        }
        try {
          JSON.parse(acqJson);
        } catch {
          setErrorBanner(
            "Invalid JSON syntax. Please provide a valid structured knowledge JSON object."
          );
          return;
        }
        result = await acquireKnowledgeJsonBundle({
          title,
          raw_json: acqJson,
          uri,
        });
      } else if (acqMode === "csv") {
        if (!acqCsv.trim()) {
          setErrorBanner("CSV triple content is required.");
          return;
        }
        result = await acquireKnowledgeCsvTriples({
          title,
          raw_csv: acqCsv,
          uri,
        });
      } else {
        if (!acqDocContent.trim()) {
          setErrorBanner("Document content is required.");
          return;
        }
        result = await acquireKnowledgeDocument({
          title,
          format: acqDocFormat,
          content: acqDocContent,
          uri,
          source_type: acqDocType,
        });
      }

      setLastAcquisition(result);
      setStatusBanner(
        result.deduplicated
          ? `Source "${result.source.title}" matched an existing active knowledge source (idempotent deduplication).`
          : `Acquired "${result.source.title}": ${result.entities_created} entities, ${result.relations_created} relations, ${result.facts_created} facts, ${result.segments_created} segments.`
      );
      setAcqTitle("");
      setAcqUri("");
      if (acqMode === "json_bundle") {
        setAcqJson("");
      } else if (acqMode === "csv") {
        setAcqCsv("");
      } else {
        setAcqDocContent("");
      }
      await refreshAllKnowledge();
    } catch (error) {
      setErrorBanner(
        formatKnowledgeApiError(error, "Knowledge acquisition failed.")
      );
    } finally {
      setAcqSubmitting(false);
    }
  };

  const handleToggleSegments = async (source: KnowledgeSource) => {
    if (expandedSourceId === source.id) {
      detailAbortRef.current?.abort();
      setExpandedSourceId(null);
      setSourceSegments([]);
      return;
    }
    const epoch = loadEpochRef.current;
    const seq = ++detailSeqRef.current;
    detailAbortRef.current?.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;

    setExpandedSourceId(source.id);
    setSourceSegments([]);
    if (source.status !== "active") {
      return;
    }
    setSegmentsLoading(true);
    setErrorBanner(null);
    try {
      const segs = await listKnowledgeSourceSegments(source.id, controller.signal);
      if (
        epoch === loadEpochRef.current &&
        seq === detailSeqRef.current &&
        !controller.signal.aborted
      ) {
        setSourceSegments(segs);
      }
    } catch (error) {
      if (
        epoch === loadEpochRef.current &&
        seq === detailSeqRef.current &&
        !controller.signal.aborted
      ) {
        setErrorBanner(
          formatKnowledgeApiError(error, "Unable to load document segments.")
        );
      }
    } finally {
      if (epoch === loadEpochRef.current && seq === detailSeqRef.current) {
        setSegmentsLoading(false);
      }
    }
  };

  const handleArchiveSource = async (source: KnowledgeSource) => {
    if (busySourceId || source.scope !== "user") {
      return;
    }
    setBusySourceId(source.id);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      await archiveKnowledgeSource(source.id);
      setStatusBanner(`Archived source "${source.title}".`);
      if (expandedSourceId === source.id) {
        setExpandedSourceId(null);
        setSourceSegments([]);
      }
      await Promise.all([loadSources(false, 0), loadCatalogs()]);
    } catch (error) {
      setErrorBanner(
        formatKnowledgeApiError(error, "Unable to archive source.")
      );
    } finally {
      setBusySourceId(null);
    }
  };

  const handleDeleteSource = async (source: KnowledgeSource) => {
    if (busySourceId || source.scope !== "user") {
      return;
    }
    setBusySourceId(source.id);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      await deleteKnowledgeSource(source.id);
      setConfirmDeleteSourceId(null);
      if (expandedSourceId === source.id) {
        setExpandedSourceId(null);
        setSourceSegments([]);
      }
      setStatusBanner(`Deleted source "${source.title}".`);
      await refreshAllKnowledge();
    } catch (error) {
      setErrorBanner(
        formatKnowledgeApiError(error, "Unable to delete source.")
      );
    } finally {
      setBusySourceId(null);
    }
  };

  const handleInspectFact = async (fact: KnowledgeFact) => {
    if (selectedFact?.id === fact.id) {
      detailAbortRef.current?.abort();
      setSelectedFact(null);
      return;
    }
    const epoch = loadEpochRef.current;
    const seq = ++detailSeqRef.current;
    detailAbortRef.current?.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;

    setSelectedFactLoading(true);
    setErrorBanner(null);
    try {
      const detail = await getKnowledgeFact(fact.id, controller.signal);
      if (
        epoch === loadEpochRef.current &&
        seq === detailSeqRef.current &&
        !controller.signal.aborted
      ) {
        setSelectedFact(detail);
      }
    } catch (error) {
      if (
        epoch === loadEpochRef.current &&
        seq === detailSeqRef.current &&
        !controller.signal.aborted
      ) {
        setErrorBanner(
          formatKnowledgeApiError(error, "Unable to load fact details.")
        );
      }
    } finally {
      if (epoch === loadEpochRef.current && seq === detailSeqRef.current) {
        setSelectedFactLoading(false);
      }
    }
  };

  const handleUpdateFactStatus = async (
    fact: KnowledgeFact,
    verificationStatus: VerificationStatus
  ) => {
    if (busyFactId || fact.scope !== "user") {
      return;
    }
    setBusyFactId(fact.id);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const updated = await updateKnowledgeFact(fact.id, {
        expected_version: fact.version,
        verification_status: verificationStatus,
      });
      setFacts((prev) =>
        prev.map((item) => (item.id === updated.id ? updated : item))
      );
      if (selectedFact?.id === updated.id) {
        setSelectedFact(updated);
      }
      setStatusBanner(
        `Updated fact verification status to "${updated.verification_status}".`
      );
    } catch (error) {
      setErrorBanner(
        formatKnowledgeApiError(error, "Unable to update fact verification.")
      );
      if (error instanceof ApiHttpError && error.status === 409) {
        await loadFacts(false, 0);
      }
    } finally {
      setBusyFactId(null);
    }
  };

  const startEditFact = (fact: KnowledgeFact) => {
    setEditingFactId(fact.id);
    setEditFactStatus(fact.verification_status);
    setEditFactConfidence(String(fact.confidence));
    setErrorBanner(null);
  };

  const handleSaveFactEdit = async (fact: KnowledgeFact) => {
    if (busyFactId || fact.scope !== "user") {
      return;
    }
    const trimmedConf = editFactConfidence.trim();
    const parsedConf = trimmedConf ? Number(trimmedConf) : Number.NaN;
    if (!Number.isFinite(parsedConf) || parsedConf < 0 || parsedConf > 1) {
      setErrorBanner("Confidence must be a number between 0 and 1.");
      return;
    }
    setBusyFactId(fact.id);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      const updated = await updateKnowledgeFact(fact.id, {
        expected_version: fact.version,
        verification_status: editFactStatus,
        confidence: parsedConf,
      });
      setFacts((prev) =>
        prev.map((item) => (item.id === updated.id ? updated : item))
      );
      if (selectedFact?.id === updated.id) {
        setSelectedFact(updated);
      }
      setEditingFactId(null);
      setStatusBanner(
        `Updated fact (v${updated.version}): ${updated.verification_status}, ${Math.round(updated.confidence * 100)}% confidence.`
      );
    } catch (error) {
      setErrorBanner(formatKnowledgeApiError(error, "Unable to update fact."));
      if (error instanceof ApiHttpError && error.status === 409) {
        await loadFacts(false, 0);
      }
    } finally {
      setBusyFactId(null);
    }
  };

  const handleDeleteFact = async (fact: KnowledgeFact) => {
    if (busyFactId || fact.scope !== "user") {
      return;
    }
    setBusyFactId(fact.id);
    setErrorBanner(null);
    setStatusBanner(null);
    try {
      await deleteKnowledgeFact(fact.id, fact.version);
      setConfirmDeleteFactId(null);
      if (selectedFact?.id === fact.id) {
        setSelectedFact(null);
      }
      setStatusBanner("Deleted private knowledge fact.");
      await loadFacts(false, 0);
    } catch (error) {
      setErrorBanner(formatKnowledgeApiError(error, "Unable to delete fact."));
      if (error instanceof ApiHttpError && error.status === 409) {
        await loadFacts(false, 0);
      }
    } finally {
      setBusyFactId(null);
    }
  };

  const handleCreateFact = async (event: FormEvent) => {
    event.preventDefault();
    if (factSubmitting) {
      return;
    }
    setErrorBanner(null);
    setStatusBanner(null);

    if (!factSubjectId || !factRelationId || !factEvidenceSourceId) {
      setErrorBanner(
        "Subject entity, relation, and backing source are required."
      );
      return;
    }
    const trimmedConf = factConfidence.trim();
    const parsedConf = trimmedConf ? Number(trimmedConf) : Number.NaN;
    if (!Number.isFinite(parsedConf) || parsedConf < 0 || parsedConf > 1) {
      setErrorBanner("Confidence must be a number between 0 and 1.");
      return;
    }
    if (factTargetMode === "entity" && !factObjectEntityId) {
      setErrorBanner("Select a target entity for entity-reference facts.");
      return;
    }
    if (factTargetMode === "literal" && !factObjectValue.trim()) {
      setErrorBanner("Object literal value is required.");
      return;
    }

    setFactSubmitting(true);
    try {
      await createKnowledgeFact({
        subject_entity_id: factSubjectId,
        relation_id: factRelationId,
        ...(factTargetMode === "entity"
          ? { object_entity_id: factObjectEntityId }
          : {
              object_value: factObjectValue.trim(),
              object_datatype: factObjectDatatype,
            }),
        confidence: parsedConf,
        verification_status: factVerification,
        evidence: [
          {
            source_id: factEvidenceSourceId,
            excerpt: factEvidenceExcerpt.trim(),
            locator: "ui-manual",
            source_confidence: parsedConf,
          },
        ],
      });
      setStatusBanner("Created knowledge fact with source provenance.");
      setFactObjectValue("");
      setFactEvidenceExcerpt("");
      setShowCreateFact(false);
      await Promise.all([loadFacts(false, 0), loadCatalogs()]);
    } catch (error) {
      setErrorBanner(
        formatKnowledgeApiError(error, "Unable to create knowledge fact.")
      );
    } finally {
      setFactSubmitting(false);
    }
  };

  const handleCreateEntity = async (event: FormEvent) => {
    event.preventDefault();
    if (entitySubmitting) {
      return;
    }
    setErrorBanner(null);
    setStatusBanner(null);
    if (!newEntitySlug.trim() || !newEntityName.trim() || !newEntityType.trim()) {
      setErrorBanner("Entity slug, name, and type are required.");
      return;
    }
    setEntitySubmitting(true);
    try {
      const created = await createKnowledgeEntity({
        slug: newEntitySlug.trim(),
        name: newEntityName.trim(),
        entity_type: newEntityType.trim(),
        description: newEntityDesc.trim(),
      });
      setStatusBanner(`Created entity "${created.name}" (${created.slug}).`);
      setNewEntitySlug("");
      setNewEntityName("");
      setNewEntityDesc("");
      setShowCreateEntity(false);
      await Promise.all([loadEntities(false, 0), loadCatalogs()]);
    } catch (error) {
      setErrorBanner(
        formatKnowledgeApiError(error, "Unable to create entity.")
      );
    } finally {
      setEntitySubmitting(false);
    }
  };

  const handleDeleteEntity = async (entity: KnowledgeEntity) => {
    if (busyEntityId || entity.scope !== "user") {
      return;
    }
    setBusyEntityId(entity.id);
    setErrorBanner(null);
    try {
      await deleteKnowledgeEntity(entity.id, entity.version);
      setStatusBanner(`Deleted entity "${entity.name}".`);
      await Promise.all([loadEntities(false, 0), loadFacts(false, 0), loadCatalogs()]);
    } catch (error) {
      setErrorBanner(
        formatKnowledgeApiError(error, "Unable to delete entity.")
      );
    } finally {
      setBusyEntityId(null);
    }
  };

  const handleCreateRelation = async (event: FormEvent) => {
    event.preventDefault();
    if (relSubmitting) {
      return;
    }
    setErrorBanner(null);
    setStatusBanner(null);
    if (!newRelSlug.trim() || !newRelName.trim()) {
      setErrorBanner("Relation slug and name are required.");
      return;
    }
    setRelSubmitting(true);
    try {
      const created = await createKnowledgeRelation({
        slug: newRelSlug.trim(),
        name: newRelName.trim(),
        description: newRelDesc.trim(),
      });
      setStatusBanner(`Created relation "${created.name}" (${created.slug}).`);
      setNewRelSlug("");
      setNewRelName("");
      setNewRelDesc("");
      setShowCreateRelation(false);
      await Promise.all([loadRelations(false, 0), loadCatalogs()]);
    } catch (error) {
      setErrorBanner(
        formatKnowledgeApiError(error, "Unable to create relation.")
      );
    } finally {
      setRelSubmitting(false);
    }
  };

  const handleDeleteRelation = async (relation: KnowledgeRelation) => {
    if (busyRelId || relation.scope !== "user") {
      return;
    }
    setBusyRelId(relation.id);
    setErrorBanner(null);
    try {
      await deleteKnowledgeRelation(relation.id, relation.version);
      setStatusBanner(`Deleted relation "${relation.name}".`);
      await Promise.all([loadRelations(false, 0), loadCatalogs()]);
    } catch (error) {
      setErrorBanner(
        formatKnowledgeApiError(error, "Unable to delete relation.")
      );
    } finally {
      setBusyRelId(null);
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
          <h1 className="text-2xl font-bold text-[var(--nexa-text-heading)]">Knowledge Base</h1>
          <p className="mt-1 text-sm text-[var(--nexa-text-muted)]">
            Sign in to acquire structured knowledge, browse verified facts, and
            inspect provenance sources.
          </p>
        </div>
        <AuthForm />
      </div>
    );
  }

  return (
    <div className="space-y-6" data-testid="knowledge-workspace">
      <div className="nexa-panel flex flex-wrap items-start justify-between gap-4 p-5 sm:p-6">
        <div>
          <span className="inline-flex items-center rounded-full border border-cyan-400/30 bg-cyan-500/10 px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-sky-800 dark:text-cyan-200">
            Structured Knowledge Base
          </span>
          <h1 className="mt-2 text-2xl font-semibold tracking-tight text-[var(--nexa-text-heading)]">
            Knowledge Management
          </h1>
          <p className="mt-1 max-w-2xl text-sm text-[var(--nexa-text-secondary)]">
            Add company documents, CSV tables, or structured facts so Nexa-AI
            grounds every answer in verified evidence and cites exact sources.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void refreshAllKnowledge()}
            className="nexa-btn-secondary px-3.5 py-2 text-xs"
          >
            Refresh Knowledge
          </button>
          <Link
            href="/rules"
            className="nexa-btn-secondary border-indigo-400/35 bg-indigo-500/10 px-3.5 py-2 text-xs text-indigo-900 dark:text-indigo-100 hover:border-indigo-400/60"
          >
            Define Rules <span aria-hidden="true">-&gt;</span>
          </Link>
          <Link
            href="/chat"
            className="nexa-btn-primary px-3.5 py-2 text-xs"
          >
            Ask Nexa-AI <span aria-hidden="true">-&gt;</span>
          </Link>
        </div>
      </div>

      {/* Tabs */}
      <div
        role="tablist"
        aria-label="Knowledge sections"
        className="flex flex-wrap gap-2 border-b border-[var(--nexa-border)] pb-3"
      >
        {(
          [
            {
              id: "sources",
              label: `Sources & Acquisition (${sourcesTotal})`,
            },
            { id: "facts", label: `Facts & Evidence (${factsTotal})` },
            {
              id: "entities",
              label: `Entities (${entitiesTotal}) & Relations (${relationsTotal})`,
            },
          ] as const
        ).map((tab) => {
          const selected = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={selected}
              data-testid={`knowledge-tab-${tab.id}`}
              onClick={() => setActiveTab(tab.id)}
              className={
                selected
                  ? "nexa-btn-primary px-3.5 py-2 text-xs"
                  : "rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-surface)] px-3.5 py-2 text-xs font-medium text-[var(--nexa-text-secondary)] transition hover:border-[var(--nexa-border-strong)] hover:text-[var(--nexa-text-heading)]"
              }
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {statusBanner && (
        <div
          role="status"
          data-testid="knowledge-status-banner"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/35 bg-emerald-50 dark:bg-emerald-950/30 px-4 py-3 text-xs text-emerald-800 dark:text-emerald-200"
        >
          <span>{statusBanner}</span>
          <button
            type="button"
            onClick={() => setStatusBanner(null)}
            className="font-semibold text-emerald-700 dark:text-emerald-300 underline-offset-2 hover:underline"
          >
            Dismiss
          </button>
        </div>
      )}

      {errorBanner && (
        <div
          role="alert"
          data-testid="knowledge-error-banner"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-500/35 bg-rose-50 dark:bg-rose-950/35 px-4 py-3 text-xs text-rose-800 dark:text-rose-200"
        >
          <span>{errorBanner}</span>
          <button
            type="button"
            onClick={() => setErrorBanner(null)}
            className="font-semibold text-rose-700 dark:text-rose-300 underline-offset-2 hover:underline"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* TAB 1: SOURCES & ACQUISITION */}
      {activeTab === "sources" && (
        <div className="grid gap-6 lg:grid-cols-12">
          <section className="nexa-panel min-w-0 space-y-4 p-5 lg:col-span-5">
            <div>
              <h2 className="text-base font-semibold text-[var(--nexa-text-heading)]">
                Ingestion Studio
              </h2>
              <p className="mt-0.5 text-xs leading-relaxed text-[var(--nexa-text-muted)]">
                Add company hierarchies, policies, technical docs, or research
                notes. Everything stays isolated with strict source provenance.
              </p>
              <div className="mt-2 flex flex-wrap gap-1.5 text-[10px] text-sky-800 dark:text-cyan-200">
                <span className="rounded-md border border-cyan-400/25 bg-cyan-500/10 px-2 py-0.5">
                  Company & Org
                </span>
                <span className="rounded-md border border-blue-400/25 bg-blue-500/10 px-2 py-0.5">
                  Policies
                </span>
                <span className="rounded-md border border-indigo-400/25 bg-indigo-500/10 px-2 py-0.5">
                  Technical Docs
                </span>
                <span className="rounded-md border border-emerald-400/25 bg-emerald-500/10 px-2 py-0.5">
                  Research
                </span>
              </div>
            </div>

            <div className="flex flex-wrap gap-1.5">
              {(
                [
                  { id: "json_bundle", label: "JSON Bundle" },
                  { id: "csv", label: "CSV Triples" },
                  { id: "document", label: "Document" },
                ] as const
              ).map((m) => (
                <button
                  key={m.id}
                  type="button"
                  data-testid={`acquire-mode-${m.id}`}
                  onClick={() => setAcqMode(m.id)}
                  className={
                    acqMode === m.id
                      ? "rounded-lg bg-[var(--nexa-surface)] px-3 py-1.5 text-xs font-semibold text-sky-700 dark:text-sky-300 ring-1 ring-sky-500/40"
                      : "rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-inset)] px-3 py-1.5 text-xs font-medium text-[var(--nexa-text-muted)] hover:text-[var(--nexa-text-heading)]"
                  }
                >
                  {m.label}
                </button>
              ))}
            </div>

            <form
              onSubmit={(e) => void handleAcquireSubmit(e)}
              className="space-y-3"
              noValidate
            >
              <div>
                <label
                  htmlFor="acq-title"
                  className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                >
                  Source Title
                </label>
                <input
                  id="acq-title"
                  type="text"
                  required
                  disabled={acqSubmitting}
                  value={acqTitle}
                  onChange={(e) => setAcqTitle(e.target.value)}
                  placeholder="e.g. Company Organization Handbook"
                  className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs text-[var(--nexa-text-heading)] placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                />
              </div>

              <div>
                <label
                  htmlFor="acq-uri"
                  className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                >
                  Source URI (optional)
                </label>
                <input
                  id="acq-uri"
                  type="text"
                  disabled={acqSubmitting}
                  value={acqUri}
                  onChange={(e) => setAcqUri(e.target.value)}
                  placeholder="https://example.org/handbook"
                  className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs text-[var(--nexa-text-heading)] placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                />
              </div>

              {acqMode === "json_bundle" && (
                <div>
                  <label
                    htmlFor="acq-json"
                    className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                  >
                    Structured JSON Bundle
                  </label>
                  <textarea
                    id="acq-json"
                    rows={10}
                    disabled={acqSubmitting}
                    value={acqJson}
                    onChange={(e) => setAcqJson(e.target.value)}
                    placeholder={
                      '{\n  "entities": [\n    {"slug": "student", "name": "Student", "entity_type": "student"},\n    {"slug": "section-q", "name": "Section Q", "entity_type": "section"}\n  ],\n  "relations": [\n    {"slug": "belongs-to", "name": "Belongs To"},\n    {"slug": "attendance", "name": "Attendance", "is_functional": true}\n  ],\n  "facts": [\n    {"subject_slug": "student", "relation_slug": "belongs-to", "object_slug": "section-q", "verification_status": "verified"},\n    {"subject_slug": "student", "relation_slug": "attendance", "object_value": "68", "object_datatype": "number", "verification_status": "verified"}\n  ]\n}'
                    }
                    className="nexa-scroll mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 font-mono text-[11px] text-[var(--nexa-text)] placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                  />
                  <p className="mt-1.5 text-[11px] text-[var(--nexa-text-muted)]">
                    For entity links, set{" "}
                    <code className="text-sky-700 dark:text-cyan-300">object_slug</code> and omit{" "}
                    <code className="text-sky-700 dark:text-cyan-300">object_value</code> /{" "}
                    <code className="text-sky-700 dark:text-cyan-300">object_datatype</code>. For
                    literal values, pass a string{" "}
                    <code className="text-sky-700 dark:text-cyan-300">object_value</code> with{" "}
                    <code className="text-sky-700 dark:text-cyan-300">object_datatype</code> in{" "}
                    <code className="text-sky-700 dark:text-cyan-300">
                      string | number | boolean | datetime | json
                    </code>
                    .
                  </p>
                </div>
              )}

              {acqMode === "csv" && (
                <div>
                  <label
                    htmlFor="acq-csv"
                    className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                  >
                    CSV SPO Triples
                  </label>
                  <textarea
                    id="acq-csv"
                    rows={8}
                    disabled={acqSubmitting}
                    value={acqCsv}
                    onChange={(e) => setAcqCsv(e.target.value)}
                    placeholder={
                      "subject_slug,relation_slug,object_slug,object_value,object_datatype,confidence,verification_status,excerpt\nengineering,employee-count,,25,number,1.0,verified,Handbook section 2"
                    }
                    className="nexa-scroll mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 font-mono text-[11px] text-[var(--nexa-text)] placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                  />
                  <p className="mt-1.5 text-[11px] text-[var(--nexa-text-muted)]">
                    Leave <code className="text-sky-700 dark:text-cyan-300">object_value</code> and{" "}
                    <code className="text-sky-700 dark:text-cyan-300">object_datatype</code> blank
                    when using <code className="text-sky-700 dark:text-cyan-300">object_slug</code>;
                    supported literal{" "}
                    <code className="text-sky-700 dark:text-cyan-300">object_datatype</code>{" "}
                    values:{" "}
                    <code className="text-sky-700 dark:text-cyan-300">
                      string | number | boolean | datetime | json
                    </code>
                    .
                  </p>
                </div>
              )}

              {acqMode === "document" && (
                <div className="space-y-3">
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label
                        htmlFor="acq-doc-format"
                        className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                      >
                        Format
                      </label>
                      <select
                        id="acq-doc-format"
                        disabled={acqSubmitting}
                        value={acqDocFormat}
                        onChange={(e) =>
                          setAcqDocFormat(
                            e.target.value === "plain_text"
                              ? "plain_text"
                              : "markdown"
                          )
                        }
                        className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)] focus:border-sky-500 focus:outline-none"
                      >
                        <option value="markdown">Markdown</option>
                        <option value="plain_text">Plain text</option>
                      </select>
                    </div>
                    <div>
                      <label
                        htmlFor="acq-doc-type"
                        className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                      >
                        Source Type
                      </label>
                      <select
                        id="acq-doc-type"
                        disabled={acqSubmitting}
                        value={acqDocType}
                        onChange={(e) =>
                          setAcqDocType(e.target.value as SourceType)
                        }
                        className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)] focus:border-sky-500 focus:outline-none"
                      >
                        <option value="document">document</option>
                        <option value="manual">manual</option>
                      </select>
                    </div>
                  </div>
                  <div>
                    <label
                      htmlFor="acq-doc-content"
                      className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                    >
                      Document Content
                    </label>
                    <textarea
                      id="acq-doc-content"
                      rows={8}
                      disabled={acqSubmitting}
                      value={acqDocContent}
                      onChange={(e) => setAcqDocContent(e.target.value)}
                      placeholder="# Heading&#10;&#10;Paste Markdown or plain text document content..."
                      className="nexa-scroll mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs text-[var(--nexa-text)] placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                    />
                  </div>
                </div>
              )}

              <button
                type="submit"
                disabled={acqSubmitting}
                data-testid="acquire-submit-button"
                className="nexa-btn-primary w-full px-4 py-2.5 text-xs"
              >
                {acqSubmitting ? "Acquiring..." : "Acquire Knowledge"}
              </button>
            </form>

            {lastAcquisition && (
              <div
                data-testid="acquisition-summary-card"
                className="nexa-inset p-3.5 text-[11px] text-[var(--nexa-text-secondary)]"
              >
                <p className="font-semibold text-sky-800 dark:text-cyan-200">
                  Ingestion Summary ({lastAcquisition.source.title})
                </p>
                <p className="nexa-tabular mt-1 text-[var(--nexa-text-muted)]">
                  Entities: +{lastAcquisition.entities_created} (reused{" "}
                  {lastAcquisition.entities_reused}) · Relations: +
                  {lastAcquisition.relations_created} (reused{" "}
                  {lastAcquisition.relations_reused}) · Facts: +
                  {lastAcquisition.facts_created} (dedup{" "}
                  {lastAcquisition.facts_deduplicated}) · Segments:{" "}
                  {lastAcquisition.segments_created}
                </p>
              </div>
            )}
          </section>

          <section className="nexa-panel min-w-0 space-y-4 p-5 lg:col-span-7">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-base font-semibold text-[var(--nexa-text-heading)]">
                  Knowledge Sources
                </h2>
                <p className="nexa-tabular text-[11px] text-[var(--nexa-text-muted)]">
                  Showing {visibleSources.length} of {sourcesTotal} source
                  {sourcesTotal === 1 ? "" : "s"}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="search"
                  aria-label="Filter loaded sources"
                  placeholder="Search sources..."
                  value={sourceSearch}
                  onChange={(e) => setSourceSearch(e.target.value)}
                  className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)] placeholder:text-slate-500 focus:border-cyan-400/60 focus:outline-none"
                />
                <select
                  aria-label="Filter sources by status"
                  value={sourcesStatusFilter}
                  onChange={(e) =>
                    setSourcesStatusFilter(
                      e.target.value === "archived" ? "archived" : "active"
                    )
                  }
                  className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text)] focus:border-cyan-400/60 focus:outline-none"
                >
                  <option value="active">Active</option>
                  <option value="archived">Archived</option>
                </select>
                <select
                  aria-label="Filter sources by scope"
                  value={sourcesScopeFilter}
                  onChange={(e) =>
                    setSourcesScopeFilter(
                      e.target.value === "user" || e.target.value === "system"
                        ? e.target.value
                        : "all"
                    )
                  }
                  className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text)] focus:border-cyan-400/60 focus:outline-none"
                >
                  <option value="all">All scopes</option>
                  <option value="user">My private sources</option>
                  <option value="system">System sources</option>
                </select>
              </div>
            </div>

            {sourcesLoading && (
              <div className="py-8 text-center text-xs text-[var(--nexa-text-muted)]">
                Loading knowledge sources...
              </div>
            )}

            {!sourcesLoading && visibleSources.length === 0 && (
              <div className="nexa-inset p-6 text-center">
                <p className="text-sm font-medium text-[var(--nexa-text)]">
                  No knowledge sources found
                </p>
                <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
                  {sourceSearch.trim()
                    ? `No loaded sources match "${sourceSearch.trim()}".`
                    : "Acquire structured JSON, CSV triples, or documents on the left to populate your knowledge base."}
                </p>
              </div>
            )}

            {!sourcesLoading && visibleSources.length > 0 && (
              <ul className="space-y-2.5" data-testid="knowledge-sources-list">
                {visibleSources.map((src) => {
                  const safeUri = sanitizeSafeHttpUri(src.uri);
                  const isBusy = busySourceId === src.id;
                  const isExpanded = expandedSourceId === src.id;
                  const confirmingDelete = confirmDeleteSourceId === src.id;
                  return (
                    <li
                      key={src.id}
                      data-testid={`knowledge-source-item-${src.id}`}
                      className="rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-inset)] p-3.5"
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="truncate text-sm font-semibold text-[var(--nexa-text-heading)]">
                              {src.title}
                            </span>
                            <span className="rounded bg-[var(--nexa-surface)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--nexa-text-secondary)]">
                              {src.source_type}
                            </span>
                            <span className="rounded-full border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2 py-0.5 text-[10px] text-[var(--nexa-text-secondary)]">
                              {src.scope}
                            </span>
                            <span
                              className={
                                src.status === "active"
                                  ? "rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2 py-0.5 text-[10px] text-emerald-700 dark:text-emerald-300"
                                  : "rounded-full border border-amber-500/35 bg-amber-500/15 px-2 py-0.5 text-[10px] text-amber-700 dark:text-amber-300"
                              }
                            >
                              {src.status}
                            </span>
                          </div>
                          {safeUri && (
                            <p className="mt-1 truncate text-[11px] text-sky-400">
                              <a
                                href={safeUri}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="hover:underline"
                              >
                                {safeUri}
                              </a>
                            </p>
                          )}
                          <p className="mt-1 text-[11px] text-slate-500">
                            Created {formatDate(src.created_at)}
                          </p>
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5">
                          {src.status === "active" && (
                            <button
                              type="button"
                              onClick={() => void handleToggleSegments(src)}
                              className="rounded-md border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-text)] hover:bg-[var(--nexa-surface-hover)]"
                            >
                              {isExpanded ? "Hide segments" : "Segments"}
                            </button>
                          )}
                          {src.scope === "user" && (
                            <>
                              {src.status === "active" && (
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => void handleArchiveSource(src)}
                                  className="rounded-md border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1 text-[11px] font-medium text-amber-700 dark:text-amber-300 hover:bg-[var(--nexa-surface-hover)] disabled:opacity-50"
                                >
                                  Archive
                                </button>
                              )}
                              {confirmingDelete ? (
                                <>
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() => void handleDeleteSource(src)}
                                    className="rounded-md bg-rose-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-rose-500"
                                  >
                                    Confirm
                                  </button>
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() =>
                                      setConfirmDeleteSourceId(null)
                                    }
                                    className="rounded-md border border-[var(--nexa-border-strong)] px-2 py-1 text-[11px] text-[var(--nexa-text-secondary)] hover:bg-[var(--nexa-surface-hover)]"
                                  >
                                    Cancel
                                  </button>
                                </>
                              ) : (
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() =>
                                    setConfirmDeleteSourceId(src.id)
                                  }
                                  className="rounded-md border border-rose-500/35 bg-rose-50 dark:bg-rose-950/30 px-2.5 py-1 text-[11px] font-medium text-rose-800 dark:text-rose-200 hover:bg-rose-100 dark:hover:bg-rose-950/60"
                                >
                                  Delete
                                </button>
                              )}
                            </>
                          )}
                        </div>
                      </div>

                      {isExpanded && (
                        <div className="mt-3 border-t border-[var(--nexa-border)] pt-2.5 text-[11px]">
                          {segmentsLoading ? (
                            <p className="text-[var(--nexa-text-muted)]">
                              Loading segments...
                            </p>
                          ) : sourceSegments.length === 0 ? (
                            <p className="text-[var(--nexa-text-muted)]">
                              No stored document segments for this source.
                            </p>
                          ) : (
                            <ul className="space-y-1.5">
                              {sourceSegments.map((seg) => (
                                <li
                                  key={seg.id}
                                  className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-surface)] p-2"
                                >
                                  <p className="font-mono text-[10px] text-sky-700 dark:text-sky-300">
                                    #{seg.segment_index + 1} · {seg.locator}
                                    {seg.heading_path.length > 0
                                      ? ` (${seg.heading_path.join(" / ")})`
                                      : ""}
                                  </p>
                                  <p className="mt-1 whitespace-pre-wrap break-words text-[var(--nexa-text-secondary)]">
                                    {seg.content}
                                  </p>
                                </li>
                              ))}
                            </ul>
                          )}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}

            {sourcesHasMore && (
              <button
                type="button"
                onClick={() => void loadSources(true, sources.length)}
                className="w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs font-medium text-[var(--nexa-text)] hover:bg-[var(--nexa-surface-hover)]"
              >
                Load more sources
              </button>
            )}
          </section>
        </div>
      )}

      {/* TAB 2: FACTS & EVIDENCE */}
      {activeTab === "facts" && (
        <div className="space-y-5">
          <div className="nexa-panel flex flex-wrap items-center justify-between gap-3 p-4">
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="search"
                aria-label="Search facts"
                data-testid="facts-search-input"
                placeholder="Search facts by entity, relation, or value..."
                value={factSearch}
                onChange={(e) => setFactSearch(e.target.value)}
                className="min-w-[200px] rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)] placeholder:text-slate-500 focus:border-cyan-400/60 focus:outline-none"
              />
              <select
                aria-label="Filter facts by verification status"
                value={factsStatusFilter}
                onChange={(e) =>
                  setFactsStatusFilter(
                    e.target.value as "all" | VerificationStatus
                  )
                }
                className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text)] focus:border-cyan-400/60 focus:outline-none"
              >
                <option value="all">All verification statuses</option>
                <option value="verified">Verified</option>
                <option value="unverified">Unverified</option>
                <option value="disputed">Disputed</option>
                <option value="deprecated">Deprecated</option>
              </select>
              <select
                aria-label="Filter facts by scope"
                value={factsScopeFilter}
                onChange={(e) =>
                  setFactsScopeFilter(
                    e.target.value === "user" || e.target.value === "system"
                      ? e.target.value
                      : "all"
                  )
                }
                className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text)] focus:border-cyan-400/60 focus:outline-none"
              >
                <option value="all">All scopes</option>
                <option value="user">My private facts</option>
                <option value="system">System facts</option>
              </select>
            </div>
            <div className="flex items-center gap-3">
              <span className="nexa-tabular text-xs text-[var(--nexa-text-muted)]">
                Showing {visibleFacts.length} of {factsTotal}
              </span>
              <button
                type="button"
                onClick={() => setShowCreateFact((prev) => !prev)}
                className="nexa-btn-primary px-3.5 py-1.5 text-xs"
              >
                {showCreateFact ? "Close Fact Form" : "New Fact"}
              </button>
            </div>
          </div>

          {showCreateFact && (
            <form
              onSubmit={(e) => void handleCreateFact(e)}
              className="nexa-panel space-y-3 p-5"
            >
              <h2 className="text-sm font-semibold text-[var(--nexa-text-heading)]">
                Create Structured Fact
              </h2>
              {activeCatalogEntities.length === 0 || activeCatalogRelations.length === 0 || activeCatalogSources.length === 0 ? (
                <p className="text-xs text-amber-700 dark:text-amber-300">
                  Create or acquire at least one entity, relation, and active
                  source first before creating individual facts.
                </p>
              ) : (
                <>
                  <div className="grid gap-3 sm:grid-cols-3">
                    <div>
                      <label
                        htmlFor="fact-subject"
                        className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                      >
                        Subject Entity
                      </label>
                      <select
                        id="fact-subject"
                        value={factSubjectId}
                        onChange={(e) => setFactSubjectId(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
                      >
                        <option value="">Select subject...</option>
                        {activeCatalogEntities.map((ent) => (
                          <option key={ent.id} value={ent.id}>
                            {ent.name} ({ent.slug})
                          </option>
                        ))}
                      </select>
                    </div>

                    <div>
                      <label
                        htmlFor="fact-relation"
                        className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                      >
                        Relation
                      </label>
                      <select
                        id="fact-relation"
                        value={factRelationId}
                        onChange={(e) => setFactRelationId(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
                      >
                        <option value="">Select relation...</option>
                        {activeCatalogRelations.map((rel) => (
                          <option key={rel.id} value={rel.id}>
                            {rel.name} ({rel.slug})
                          </option>
                        ))}
                      </select>
                    </div>

                    <div>
                      <label
                        htmlFor="fact-target-mode"
                        className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                      >
                        Target Type
                      </label>
                      <select
                        id="fact-target-mode"
                        value={factTargetMode}
                        onChange={(e) =>
                          setFactTargetMode(
                            e.target.value === "entity" ? "entity" : "literal"
                          )
                        }
                        className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
                      >
                        <option value="literal">Literal Value</option>
                        <option value="entity">Entity Reference</option>
                      </select>
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-3">
                    {factTargetMode === "entity" ? (
                      <div>
                        <label
                          htmlFor="fact-object-entity"
                          className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                        >
                          Target Entity
                        </label>
                        <select
                          id="fact-object-entity"
                          value={factObjectEntityId}
                          onChange={(e) =>
                            setFactObjectEntityId(e.target.value)
                          }
                          className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
                        >
                          <option value="">Select target entity...</option>
                          {activeCatalogEntities.map((ent) => (
                            <option key={ent.id} value={ent.id}>
                              {ent.name} ({ent.slug})
                            </option>
                          ))}
                        </select>
                      </div>
                    ) : (
                      <>
                        <div>
                          <label
                            htmlFor="fact-object-value"
                            className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                          >
                            Object Value
                          </label>
                          <input
                            id="fact-object-value"
                            type="text"
                            value={factObjectValue}
                            onChange={(e) => setFactObjectValue(e.target.value)}
                            placeholder="25"
                            className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs text-[var(--nexa-text-heading)]"
                          />
                        </div>
                        <div>
                          <label
                            htmlFor="fact-object-datatype"
                            className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                          >
                            Datatype
                          </label>
                          <select
                            id="fact-object-datatype"
                            value={factObjectDatatype}
                            onChange={(e) =>
                              setFactObjectDatatype(
                                e.target.value as ObjectDatatype
                              )
                            }
                            className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
                          >
                            <option value="string">string</option>
                            <option value="number">number</option>
                            <option value="boolean">boolean</option>
                            <option value="datetime">datetime</option>
                            <option value="json">json</option>
                          </select>
                        </div>
                      </>
                    )}

                    <div>
                      <label
                        htmlFor="fact-verification"
                        className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                      >
                        Verification Status
                      </label>
                      <select
                        id="fact-verification"
                        value={factVerification}
                        onChange={(e) =>
                          setFactVerification(
                            e.target.value as VerificationStatus
                          )
                        }
                        className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
                      >
                        <option value="verified">verified</option>
                        <option value="unverified">unverified</option>
                        <option value="disputed">disputed</option>
                      </select>
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-3">
                    <div>
                      <label
                        htmlFor="fact-source"
                        className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                      >
                        Backing Source
                      </label>
                      <select
                        id="fact-source"
                        value={factEvidenceSourceId}
                        onChange={(e) =>
                          setFactEvidenceSourceId(e.target.value)
                        }
                        className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-2 text-xs text-[var(--nexa-text-heading)]"
                      >
                        <option value="">Select active source...</option>
                        {activeCatalogSources.map((src) => (
                          <option key={src.id} value={src.id}>
                            {src.title}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label
                        htmlFor="fact-confidence"
                        className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                      >
                        Confidence (0–1)
                      </label>
                      <input
                        id="fact-confidence"
                        type="text"
                        value={factConfidence}
                        onChange={(e) => setFactConfidence(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs text-[var(--nexa-text-heading)]"
                      />
                    </div>
                    <div>
                      <label
                        htmlFor="fact-excerpt"
                        className="block text-xs font-medium text-[var(--nexa-text-secondary)]"
                      >
                        Evidence Excerpt
                      </label>
                      <input
                        id="fact-excerpt"
                        type="text"
                        value={factEvidenceExcerpt}
                        onChange={(e) => setFactEvidenceExcerpt(e.target.value)}
                        placeholder="Supporting quote or section..."
                        className="mt-1 w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs text-[var(--nexa-text-heading)]"
                      />
                    </div>
                  </div>

                  <div className="flex justify-end">
                    <button
                      type="submit"
                      disabled={factSubmitting}
                      className="nexa-btn-primary px-4 py-2 text-xs disabled:opacity-50"
                    >
                      {factSubmitting ? "Creating..." : "Create Fact"}
                    </button>
                  </div>
                </>
              )}
            </form>
          )}

          {factsLoading && (
            <div className="py-8 text-center text-xs text-[var(--nexa-text-muted)]">
              Loading knowledge facts...
            </div>
          )}

          {!factsLoading && visibleFacts.length === 0 && (
            <div className="nexa-panel p-6 text-center">
              <p className="text-sm font-medium text-[var(--nexa-text)]">
                No matching knowledge facts
              </p>
              <p className="mt-1 text-xs text-[var(--nexa-text-muted)]">
                Acquire a JSON bundle or CSV file, or adjust your search,
                verification, and scope filters.
              </p>
            </div>
          )}

          {!factsLoading && visibleFacts.length > 0 && (
            <ul className="space-y-2.5" data-testid="knowledge-facts-list">
              {visibleFacts.map((fact) => {
                const subj = entityMap.get(fact.subject_entity_id);
                const rel = relationMap.get(fact.relation_id);
                const objEnt = fact.object_entity_id
                  ? entityMap.get(fact.object_entity_id)
                  : undefined;
                const subjLabel = subj
                  ? `${subj.name} (${subj.slug})`
                  : fact.subject_entity_id.slice(0, 8);
                const relLabel = rel ? rel.slug : fact.relation_id.slice(0, 8);
                const objLabel = objEnt
                  ? `${objEnt.name} (${objEnt.slug})`
                  : fact.object_entity_id
                    ? fact.object_entity_id.slice(0, 8)
                    : fact.object_value ?? "(null)";
                const isSelected = selectedFact?.id === fact.id;
                const isBusy = busyFactId === fact.id;
                const confirmingDelete = confirmDeleteFactId === fact.id;

                return (
                  <li
                    key={fact.id}
                    data-testid={`knowledge-fact-item-${fact.id}`}
                    className="nexa-panel p-4"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div className="min-w-0 flex-1 space-y-2.5">
                        <div className="flex flex-wrap items-center gap-2 text-xs sm:text-sm">
                          {fact.polarity === "negated" && (
                            <span className="rounded-md border border-rose-400/35 bg-rose-500/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-rose-800 dark:text-rose-200">
                              NOT
                            </span>
                          )}
                          <span className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1 font-medium text-[var(--nexa-text-heading)]">
                            {subjLabel}
                          </span>
                          <span className="font-mono text-xs text-sky-700 dark:text-cyan-300">
                            --[{relLabel}]--&gt;
                          </span>
                          <span className="rounded-lg border border-blue-500/30 bg-blue-500/10 px-2.5 py-1 font-medium text-blue-800 dark:border-blue-400/30 dark:text-blue-100">
                            {objLabel}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-2 text-[11px] text-[var(--nexa-text-muted)]">
                          <span
                            className={
                              fact.verification_status === "verified"
                                ? "rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2 py-0.5 font-medium text-emerald-700 dark:text-emerald-300"
                                : fact.verification_status === "disputed"
                                  ? "rounded-full border border-rose-500/35 bg-rose-500/15 px-2 py-0.5 font-medium text-rose-700 dark:text-rose-300"
                                  : "rounded-full border border-amber-500/35 bg-amber-500/15 px-2 py-0.5 font-medium text-amber-700 dark:text-amber-300"
                            }
                          >
                            {fact.verification_status}
                          </span>
                          <span className="nexa-tabular">
                            confidence {Math.round(fact.confidence * 100)}%
                          </span>
                          <span>{fact.scope}</span>
                          <span>{fact.evidence.length} evidence link(s)</span>
                          <span className="font-mono">v{fact.version}</span>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => void handleInspectFact(fact)}
                          className="rounded-md border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-text)] hover:bg-[var(--nexa-surface-hover)]"
                        >
                          {isSelected ? "Hide evidence" : "Inspect evidence"}
                        </button>
                        {fact.scope === "user" && (
                          <>
                            {fact.verification_status !== "verified" && (
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() =>
                                  void handleUpdateFactStatus(fact, "verified")
                                }
                                className="rounded-md border border-emerald-500/35 bg-emerald-50 dark:bg-emerald-950/30 px-2.5 py-1 text-[11px] font-medium text-emerald-800 dark:text-emerald-200 hover:bg-emerald-100 dark:hover:bg-emerald-950/60"
                              >
                                Verify
                              </button>
                            )}
                            {fact.verification_status !== "disputed" && (
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() =>
                                  void handleUpdateFactStatus(fact, "disputed")
                                }
                                className="rounded-md border border-amber-500/35 bg-amber-50 dark:bg-amber-950/30 px-2.5 py-1 text-[11px] font-medium text-amber-800 dark:text-amber-200 hover:bg-amber-100 dark:hover:bg-amber-950/60"
                              >
                                Dispute
                              </button>
                            )}
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() =>
                                editingFactId === fact.id
                                  ? setEditingFactId(null)
                                  : startEditFact(fact)
                              }
                              className="rounded-md border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1 text-[11px] font-medium text-[var(--nexa-text)] hover:bg-[var(--nexa-surface-hover)]"
                            >
                              {editingFactId === fact.id ? "Cancel edit" : "Edit"}
                            </button>
                            {confirmingDelete ? (
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() => void handleDeleteFact(fact)}
                                className="rounded-md bg-rose-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-rose-500"
                              >
                                Confirm delete
                              </button>
                            ) : (
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() => setConfirmDeleteFactId(fact.id)}
                                className="rounded-md border border-rose-500/35 bg-rose-50 dark:bg-rose-950/30 px-2.5 py-1 text-[11px] font-medium text-rose-800 dark:text-rose-200 hover:bg-rose-100 dark:hover:bg-rose-950/60"
                              >
                                Delete
                              </button>
                            )}
                          </>
                        )}
                      </div>
                    </div>

                    {editingFactId === fact.id && fact.scope === "user" && (
                      <div
                        data-testid={`knowledge-fact-editor-${fact.id}`}
                        className="nexa-inset mt-3 flex flex-wrap items-end gap-3 p-3 text-xs"
                      >
                        <div>
                          <label
                            htmlFor={`edit-status-${fact.id}`}
                            className="block text-[11px] font-medium text-[var(--nexa-text-secondary)]"
                          >
                            Verification Status
                          </label>
                          <select
                            id={`edit-status-${fact.id}`}
                            value={editFactStatus}
                            onChange={(e) =>
                              setEditFactStatus(
                                e.target.value as VerificationStatus
                              )
                            }
                            className="mt-1 rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                          >
                            <option value="verified">verified</option>
                            <option value="unverified">unverified</option>
                            <option value="disputed">disputed</option>
                            <option value="deprecated">deprecated</option>
                          </select>
                        </div>
                        <div>
                          <label
                            htmlFor={`edit-conf-${fact.id}`}
                            className="block text-[11px] font-medium text-[var(--nexa-text-secondary)]"
                          >
                            Confidence (0–1)
                          </label>
                          <input
                            id={`edit-conf-${fact.id}`}
                            type="text"
                            value={editFactConfidence}
                            onChange={(e) =>
                              setEditFactConfidence(e.target.value)
                            }
                            className="mt-1 w-24 rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                          />
                        </div>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleSaveFactEdit(fact)}
                          className="nexa-btn-primary px-3 py-1.5 text-xs"
                        >
                          {isBusy ? "Saving..." : "Save Fact"}
                        </button>
                      </div>
                    )}

                    {isSelected && (
                      <div
                        data-testid={`knowledge-fact-evidence-${fact.id}`}
                        className="mt-3 border-t border-[var(--nexa-border)] pt-3 text-[11px]"
                      >
                        {selectedFactLoading ? (
                          <p className="text-[var(--nexa-text-muted)]">
                            Loading evidence details...
                          </p>
                        ) : (
                          <div className="space-y-2">
                            <p className="font-semibold text-[var(--nexa-text-secondary)]">
                              Provenance Evidence ({selectedFact.evidence.length})
                            </p>
                            {selectedFact.evidence.map((ev) => {
                              const src = sourceMap.get(ev.source_id);
                              return (
                                <div
                                  key={ev.id}
                                  className="rounded-lg border border-[var(--nexa-border)] bg-[var(--nexa-inset)] p-2.5 text-[var(--nexa-text-secondary)]"
                                >
                                  <p className="font-medium text-[var(--nexa-text-heading)]">
                                    Source:{" "}
                                    {src
                                      ? `${src.title} (${src.source_type})`
                                      : ev.source_id}
                                  </p>
                                  {ev.excerpt && (
                                    <p className="mt-1 break-words text-[var(--nexa-text-secondary)]">
                                      Excerpt: &ldquo;{ev.excerpt}&rdquo;
                                    </p>
                                  )}
                                  <p className="mt-1 text-slate-500">
                                    Locator: {ev.locator || "—"} · Confidence{" "}
                                    {Math.round(ev.source_confidence * 100)}%
                                  </p>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}

          {factsHasMore && (
            <button
              type="button"
              onClick={() => void loadFacts(true, facts.length)}
              className="w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs font-medium text-[var(--nexa-text)] hover:bg-[var(--nexa-surface-hover)]"
            >
              Load more facts
            </button>
          )}
        </div>
      )}

      {/* TAB 3: ENTITIES & RELATIONS */}
      {activeTab === "entities" && (
        <div className="grid gap-6 lg:grid-cols-2">
          {/* Entities */}
          <section className="nexa-panel min-w-0 space-y-4 p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-base font-semibold text-[var(--nexa-text-heading)]">
                Entities ({entitiesTotal})
              </h2>
              <button
                type="button"
                onClick={() => setShowCreateEntity((p) => !p)}
                className="nexa-btn-primary px-3 py-1.5 text-xs"
              >
                {showCreateEntity ? "Cancel" : "New Entity"}
              </button>
            </div>

            {showCreateEntity && (
              <form
                onSubmit={(e) => void handleCreateEntity(e)}
                className="space-y-2.5 rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-inset)] p-3.5"
              >
                <div className="grid gap-2.5 sm:grid-cols-3">
                  <input
                    type="text"
                    aria-label="Entity slug"
                    placeholder="slug (e.g. engineering)"
                    value={newEntitySlug}
                    onChange={(e) => setNewEntitySlug(e.target.value)}
                    className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                  />
                  <input
                    type="text"
                    aria-label="Entity name"
                    placeholder="Display name"
                    value={newEntityName}
                    onChange={(e) => setNewEntityName(e.target.value)}
                    className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                  />
                  <input
                    type="text"
                    aria-label="Entity type"
                    placeholder="Type (department)"
                    value={newEntityType}
                    onChange={(e) => setNewEntityType(e.target.value)}
                    className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                  />
                </div>
                <input
                  type="text"
                  aria-label="Entity description"
                  placeholder="Optional description"
                  value={newEntityDesc}
                  onChange={(e) => setNewEntityDesc(e.target.value)}
                  className="w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                />
                <div className="flex justify-end">
                  <button
                    type="submit"
                    disabled={entitySubmitting}
                    className="nexa-btn-primary px-3 py-1.5 text-xs"
                  >
                    {entitySubmitting ? "Saving..." : "Create Entity"}
                  </button>
                </div>
              </form>
            )}

            <div className="flex flex-wrap gap-2">
              <input
                type="search"
                aria-label="Search entities"
                placeholder="Search entities by name or slug..."
                value={entitySearch}
                onChange={(e) => setEntitySearch(e.target.value)}
                className="min-w-0 flex-1 rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-1.5 text-xs text-[var(--nexa-text-heading)] placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
              />
              <select
                aria-label="Filter entities by scope"
                value={entitiesScopeFilter}
                onChange={(e) =>
                  setEntitiesScopeFilter(
                    e.target.value === "user" || e.target.value === "system"
                      ? e.target.value
                      : "all"
                  )
                }
                className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text)]"
              >
                <option value="all">All scopes</option>
                <option value="user">Private</option>
                <option value="system">System</option>
              </select>
            </div>

            {entitiesLoading ? (
              <p className="py-6 text-center text-xs text-[var(--nexa-text-muted)]">
                Loading entities...
              </p>
            ) : entities.length === 0 ? (
              <p className="py-6 text-center text-xs text-[var(--nexa-text-muted)]">
                No entities found.
              </p>
            ) : (
              <ul className="space-y-2" data-testid="knowledge-entities-list">
                {entities.map((ent) => (
                  <li
                    key={ent.id}
                    className="flex items-start justify-between gap-2 rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-inset)] p-3"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-xs font-semibold text-[var(--nexa-text-heading)]">
                          {ent.name}
                        </span>
                        <span className="rounded bg-[var(--nexa-surface)] px-1.5 py-0.5 font-mono text-[10px] text-sky-700 dark:text-sky-300">
                          {ent.slug}
                        </span>
                        <span className="rounded bg-[var(--nexa-inset)] px-1.5 py-0.5 text-[10px] text-[var(--nexa-text-muted)]">
                          {ent.entity_type}
                        </span>
                        <span className="text-[10px] text-slate-500">
                          {ent.scope}
                        </span>
                      </div>
                      {ent.description && (
                        <p className="mt-1 text-[11px] text-[var(--nexa-text-muted)]">
                          {ent.description}
                        </p>
                      )}
                    </div>
                    {ent.scope === "user" && (
                      <button
                        type="button"
                        disabled={busyEntityId === ent.id}
                        onClick={() => void handleDeleteEntity(ent)}
                        className="rounded-md border border-rose-500/35 bg-rose-50 dark:bg-rose-950/30 px-2 py-1 text-[10px] text-rose-800 dark:text-rose-200 hover:bg-rose-100 dark:hover:bg-rose-950/60"
                      >
                        Delete
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}

            {entitiesHasMore && (
              <button
                type="button"
                onClick={() => void loadEntities(true, entities.length)}
                className="w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs font-medium text-[var(--nexa-text)] hover:bg-[var(--nexa-surface-hover)]"
              >
                Load more entities
              </button>
            )}
          </section>

          {/* Relations */}
          <section className="nexa-panel min-w-0 space-y-4 p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-base font-semibold text-[var(--nexa-text-heading)]">
                Relations ({relationsTotal})
              </h2>
              <button
                type="button"
                onClick={() => setShowCreateRelation((p) => !p)}
                className="nexa-btn-primary px-3 py-1.5 text-xs"
              >
                {showCreateRelation ? "Cancel" : "New Relation"}
              </button>
            </div>

            {showCreateRelation && (
              <form
                onSubmit={(e) => void handleCreateRelation(e)}
                className="space-y-2.5 rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-inset)] p-3.5"
              >
                <div className="grid gap-2.5 sm:grid-cols-2">
                  <input
                    type="text"
                    aria-label="Relation slug"
                    placeholder="slug (e.g. employee-count)"
                    value={newRelSlug}
                    onChange={(e) => setNewRelSlug(e.target.value)}
                    className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 font-mono text-xs text-[var(--nexa-text-heading)]"
                  />
                  <input
                    type="text"
                    aria-label="Relation name"
                    placeholder="Display name"
                    value={newRelName}
                    onChange={(e) => setNewRelName(e.target.value)}
                    className="rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                  />
                </div>
                <input
                  type="text"
                  aria-label="Relation description"
                  placeholder="Optional description"
                  value={newRelDesc}
                  onChange={(e) => setNewRelDesc(e.target.value)}
                  className="w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-2.5 py-1.5 text-xs text-[var(--nexa-text-heading)]"
                />
                <div className="flex justify-end">
                  <button
                    type="submit"
                    disabled={relSubmitting}
                    className="nexa-btn-primary px-3 py-1.5 text-xs"
                  >
                    {relSubmitting ? "Saving..." : "Create Relation"}
                  </button>
                </div>
              </form>
            )}

            {relationsLoading ? (
              <p className="py-6 text-center text-xs text-[var(--nexa-text-muted)]">
                Loading relations...
              </p>
            ) : relations.length === 0 ? (
              <p className="py-6 text-center text-xs text-[var(--nexa-text-muted)]">
                No relations found.
              </p>
            ) : (
              <ul className="space-y-2" data-testid="knowledge-relations-list">
                {relations.map((rel) => (
                  <li
                    key={rel.id}
                    className="flex items-start justify-between gap-2 rounded-xl border border-[var(--nexa-border)] bg-[var(--nexa-inset)] p-3"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-xs font-semibold text-[var(--nexa-text-heading)]">
                          {rel.name}
                        </span>
                        <span className="rounded bg-[var(--nexa-surface)] px-1.5 py-0.5 font-mono text-[10px] text-sky-700 dark:text-sky-300">
                          {rel.slug}
                        </span>
                        {rel.is_functional && (
                          <span className="rounded bg-indigo-100 dark:bg-indigo-950/60 px-1.5 py-0.5 text-[10px] text-indigo-700 dark:text-indigo-300">
                            functional
                          </span>
                        )}
                        {rel.is_symmetric && (
                          <span className="rounded bg-indigo-100 dark:bg-indigo-950/60 px-1.5 py-0.5 text-[10px] text-indigo-700 dark:text-indigo-300">
                            symmetric
                          </span>
                        )}
                        {rel.is_transitive && (
                          <span className="rounded bg-indigo-100 dark:bg-indigo-950/60 px-1.5 py-0.5 text-[10px] text-indigo-700 dark:text-indigo-300">
                            transitive
                          </span>
                        )}
                        <span className="text-[10px] text-slate-500">
                          {rel.scope}
                        </span>
                      </div>
                      {rel.description && (
                        <p className="mt-1 text-[11px] text-[var(--nexa-text-muted)]">
                          {rel.description}
                        </p>
                      )}
                    </div>
                    {rel.scope === "user" && (
                      <button
                        type="button"
                        disabled={busyRelId === rel.id}
                        onClick={() => void handleDeleteRelation(rel)}
                        className="rounded-md border border-rose-500/35 bg-rose-50 dark:bg-rose-950/30 px-2 py-1 text-[10px] text-rose-800 dark:text-rose-200 hover:bg-rose-100 dark:hover:bg-rose-950/60"
                      >
                        Delete
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}

            {relationsHasMore && (
              <button
                type="button"
                onClick={() => void loadRelations(true, relations.length)}
                className="w-full rounded-lg border border-[var(--nexa-border-strong)] bg-[var(--nexa-inset)] px-3 py-2 text-xs font-medium text-[var(--nexa-text)] hover:bg-[var(--nexa-surface-hover)]"
              >
                Load more relations
              </button>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
