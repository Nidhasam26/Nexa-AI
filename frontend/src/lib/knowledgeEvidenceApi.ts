import {
  ApiHttpError,
  apiRequest,
  getInMemoryAccessToken,
  subscribeSessionSync,
} from "@/lib/api";
import { sanitizeDisplayString } from "@/lib/groundingMetadata";

export const MAX_RESOLVE_FACT_IDS = 12;
export const MAX_RESOLVE_SOURCE_IDS = 12;
const MAX_CACHE_ENTRIES = 200;
const CACHE_TTL_MS = 60_000;
const EVIDENCE_REQUEST_TIMEOUT_MS = 8_000;
const MAX_CONCURRENCY = 4;

const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export type EvidenceResolutionOutcome =
  | "resolved"
  | "unavailable"
  | "error"
  | "invalid";

export interface ResolvedFactEvidence {
  id: string;
  resolutionStatus: EvidenceResolutionOutcome;
  statement?: string;
  verificationStatus?: "verified" | "unverified" | "disputed" | "deprecated";
  polarity?: "affirmed" | "negated";
  confidence?: number;
  scope?: "system" | "user";
  archived?: boolean;
  sourceIds?: string[];
  hasTransientLabelError?: boolean;
  errorMessage?: string;
}

export interface ResolvedSourceEvidence {
  id: string;
  resolutionStatus: EvidenceResolutionOutcome;
  title?: string;
  sourceType?: string;
  uri?: string | null;
  scope?: "system" | "user";
  archived?: boolean;
  errorMessage?: string;
}

export interface ResolvedEvidenceBundle {
  facts: ResolvedFactEvidence[];
  sources: ResolvedSourceEvidence[];
  omittedFactCount: number;
  omittedSourceCount: number;
  hasTransientErrors: boolean;
}

interface CacheEntry<T> {
  value: T;
  expiresAt: number;
}

interface RawEntityLabel {
  id: string;
  label: string;
  archived: boolean;
}

interface RawRelationLabel {
  id: string;
  slug: string;
}

type LabelLookupResult<T> =
  | { status: "ok"; value: T }
  | { status: "unavailable"; value: null }
  | { status: "error"; value: null };

const factCache = new Map<string, CacheEntry<ResolvedFactEvidence>>();
const sourceCache = new Map<string, CacheEntry<ResolvedSourceEvidence>>();
const entityCache = new Map<string, CacheEntry<RawEntityLabel | null>>();
const relationCache = new Map<string, CacheEntry<RawRelationLabel | null>>();

const inflightFacts = new Map<string, Promise<ResolvedFactEvidence>>();
const inflightSources = new Map<string, Promise<ResolvedSourceEvidence>>();
const inflightEntities = new Map<
  string,
  Promise<LabelLookupResult<RawEntityLabel>>
>();
const inflightRelations = new Map<
  string,
  Promise<LabelLookupResult<RawRelationLabel>>
>();

let cacheEpoch = 0;
let lastSessionUserId: string | null = null;
let lastSeenToken: string | null = null;

export function clearKnowledgeEvidenceCache(): void {
  cacheEpoch += 1;
  factCache.clear();
  sourceCache.clear();
  entityCache.clear();
  relationCache.clear();
  inflightFacts.clear();
  inflightSources.clear();
  inflightEntities.clear();
  inflightRelations.clear();
}

// Automatically purge all cached evidence on logout or account switch.
subscribeSessionSync((session) => {
  const nextUserId = session?.user?.id ?? null;
  if (nextUserId === null || nextUserId !== lastSessionUserId) {
    clearKnowledgeEvidenceCache();
    lastSessionUserId = nextUserId;
    lastSeenToken = session?.access_token ?? null;
    return;
  }
  // Same-user silent JWT refresh: keep warm cache and track refreshed token.
  lastSeenToken = session?.access_token ?? null;
});

function ensureSessionCacheConsistency(): void {
  const currentToken = getInMemoryAccessToken();
  if (currentToken !== lastSeenToken) {
    clearKnowledgeEvidenceCache();
    lastSeenToken = currentToken;
  }
}

function getCached<T>(cache: Map<string, CacheEntry<T>>, key: string): T | undefined {
  const entry = cache.get(key);
  if (!entry) {
    return undefined;
  }
  if (Date.now() > entry.expiresAt) {
    cache.delete(key);
    return undefined;
  }
  return entry.value;
}

function setCached<T>(
  cache: Map<string, CacheEntry<T>>,
  key: string,
  value: T
): void {
  if (cache.size >= MAX_CACHE_ENTRIES && !cache.has(key)) {
    const oldestKey = cache.keys().next().value;
    if (oldestKey !== undefined) {
      cache.delete(oldestKey);
    }
  }
  cache.set(key, { value, expiresAt: Date.now() + CACHE_TTL_MS });
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function isValidUuid(value: string): boolean {
  return UUID_RE.test(value.trim());
}

const MAX_SAFE_URI_LENGTH = 2048;

export function sanitizeSafeHttpUri(value: unknown): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > MAX_SAFE_URI_LENGTH) {
    return null;
  }
  for (let i = 0; i < trimmed.length; i += 1) {
    const code = trimmed.charCodeAt(i);
    if ((code >= 0 && code <= 31) || code === 127) {
      return null;
    }
  }
  try {
    const parsed = new URL(trimmed);
    if (
      (parsed.protocol === "http:" || parsed.protocol === "https:") &&
      !parsed.username &&
      !parsed.password
    ) {
      const normalized = parsed.toString();
      return normalized.length <= MAX_SAFE_URI_LENGTH ? normalized : null;
    }
  } catch {
    return null;
  }
  return null;
}

function shortIdLabel(prefix: string, id: string): string {
  return `${prefix}:${id.slice(0, 8)}`;
}

async function fetchEntityLabel(
  entityId: string,
  epoch: number
): Promise<LabelLookupResult<RawEntityLabel>> {
  if (!isValidUuid(entityId)) {
    return { status: "unavailable", value: null };
  }
  if (epoch !== cacheEpoch) {
    return { status: "error", value: null };
  }
  const cached = getCached(entityCache, entityId);
  if (cached !== undefined) {
    return cached === null
      ? { status: "unavailable", value: null }
      : { status: "ok", value: cached };
  }
  const existing = inflightEntities.get(entityId);
  if (existing) {
    return existing;
  }

  const promise: Promise<LabelLookupResult<RawEntityLabel>> = (async () => {
    try {
      const raw = await apiRequest<unknown>(
        `/api/v1/knowledge/entities/${encodeURIComponent(entityId)}`,
        { auth: true, timeoutMs: EVIDENCE_REQUEST_TIMEOUT_MS }
      );
      if (epoch !== cacheEpoch) {
        return { status: "error", value: null };
      }
      if (!isPlainRecord(raw)) {
        return { status: "error", value: null };
      }
      const status = raw.status;
      if (status === "deleted") {
        if (epoch === cacheEpoch) {
          setCached(entityCache, entityId, null);
        }
        return { status: "unavailable", value: null };
      }
      const name = sanitizeDisplayString(raw.name, 80);
      const slug = sanitizeDisplayString(raw.slug, 80);
      if (!name && !slug) {
        return { status: "error", value: null };
      }
      const label =
        name && slug && name.toLowerCase() !== slug.toLowerCase()
          ? `${name} (${slug})`
          : (name ?? slug ?? shortIdLabel("entity", entityId));
      const resolved: RawEntityLabel = {
        id: entityId,
        label,
        archived: status === "archived",
      };
      if (epoch === cacheEpoch) {
        setCached(entityCache, entityId, resolved);
      }
      return { status: "ok", value: resolved };
    } catch (error) {
      if (
        error instanceof ApiHttpError &&
        (error.status === 404 || error.status === 403)
      ) {
        if (epoch === cacheEpoch) {
          setCached(entityCache, entityId, null);
        }
        return { status: "unavailable", value: null };
      }
      return { status: "error", value: null };
    }
  })();

  inflightEntities.set(entityId, promise);
  void promise.finally(() => {
    if (inflightEntities.get(entityId) === promise) {
      inflightEntities.delete(entityId);
    }
  });
  return promise;
}

async function fetchRelationLabel(
  relationId: string,
  epoch: number
): Promise<LabelLookupResult<RawRelationLabel>> {
  if (!isValidUuid(relationId)) {
    return { status: "unavailable", value: null };
  }
  if (epoch !== cacheEpoch) {
    return { status: "error", value: null };
  }
  const cached = getCached(relationCache, relationId);
  if (cached !== undefined) {
    return cached === null
      ? { status: "unavailable", value: null }
      : { status: "ok", value: cached };
  }
  const existing = inflightRelations.get(relationId);
  if (existing) {
    return existing;
  }

  const promise: Promise<LabelLookupResult<RawRelationLabel>> = (async () => {
    try {
      const raw = await apiRequest<unknown>(
        `/api/v1/knowledge/relations/${encodeURIComponent(relationId)}`,
        { auth: true, timeoutMs: EVIDENCE_REQUEST_TIMEOUT_MS }
      );
      if (epoch !== cacheEpoch) {
        return { status: "error", value: null };
      }
      if (!isPlainRecord(raw)) {
        return { status: "error", value: null };
      }
      if (raw.status === "deleted") {
        if (epoch === cacheEpoch) {
          setCached(relationCache, relationId, null);
        }
        return { status: "unavailable", value: null };
      }
      const slug =
        sanitizeDisplayString(raw.slug, 80) ??
        sanitizeDisplayString(raw.name, 80);
      if (!slug) {
        return { status: "error", value: null };
      }
      const resolved: RawRelationLabel = { id: relationId, slug };
      if (epoch === cacheEpoch) {
        setCached(relationCache, relationId, resolved);
      }
      return { status: "ok", value: resolved };
    } catch (error) {
      if (
        error instanceof ApiHttpError &&
        (error.status === 404 || error.status === 403)
      ) {
        if (epoch === cacheEpoch) {
          setCached(relationCache, relationId, null);
        }
        return { status: "unavailable", value: null };
      }
      return { status: "error", value: null };
    }
  })();

  inflightRelations.set(relationId, promise);
  void promise.finally(() => {
    if (inflightRelations.get(relationId) === promise) {
      inflightRelations.delete(relationId);
    }
  });
  return promise;
}

async function resolveSingleFact(
  factId: string,
  epoch: number
): Promise<ResolvedFactEvidence> {
  if (!isValidUuid(factId)) {
    return { id: factId, resolutionStatus: "invalid" };
  }
  if (epoch !== cacheEpoch) {
    return {
      id: factId,
      resolutionStatus: "error",
      errorMessage: "Session changed.",
    };
  }
  const cached = getCached(factCache, factId);
  if (cached) {
    return cached;
  }
  const existing = inflightFacts.get(factId);
  if (existing) {
    return existing;
  }

  const promise: Promise<ResolvedFactEvidence> = (async () => {
    try {
      const raw = await apiRequest<unknown>(
        `/api/v1/knowledge/facts/${encodeURIComponent(factId)}`,
        { auth: true, timeoutMs: EVIDENCE_REQUEST_TIMEOUT_MS }
      );
      if (epoch !== cacheEpoch) {
        return {
          id: factId,
          resolutionStatus: "error",
          errorMessage: "Session changed.",
        };
      }
      if (!isPlainRecord(raw)) {
        return {
          id: factId,
          resolutionStatus: "error",
          errorMessage: "Unexpected fact response format.",
        };
      }
      const status = raw.status;
      if (status === "deleted") {
        const deletedRes: ResolvedFactEvidence = {
          id: factId,
          resolutionStatus: "unavailable",
        };
        if (epoch === cacheEpoch) {
          setCached(factCache, factId, deletedRes);
        }
        return deletedRes;
      }
      if (status !== "active" && status !== "archived") {
        return {
          id: factId,
          resolutionStatus: "error",
          errorMessage: "Malformed fact status.",
        };
      }

      const subjectId =
        typeof raw.subject_entity_id === "string" &&
        isValidUuid(raw.subject_entity_id)
          ? raw.subject_entity_id
          : null;
      const relationId =
        typeof raw.relation_id === "string" && isValidUuid(raw.relation_id)
          ? raw.relation_id
          : null;
      if (!subjectId || !relationId) {
        return {
          id: factId,
          resolutionStatus: "error",
          errorMessage: "Malformed fact references.",
        };
      }

      const objectEntityId =
        typeof raw.object_entity_id === "string" &&
        isValidUuid(raw.object_entity_id)
          ? raw.object_entity_id
          : null;
      const objectValue = sanitizeDisplayString(raw.object_value, 160);
      if (!objectEntityId && !objectValue) {
        return {
          id: factId,
          resolutionStatus: "error",
          errorMessage: "Malformed fact object.",
        };
      }

      const verificationStatus =
        raw.verification_status === "verified" ||
        raw.verification_status === "unverified" ||
        raw.verification_status === "disputed" ||
        raw.verification_status === "deprecated"
          ? raw.verification_status
          : "unverified";

      const polarity: "affirmed" | "negated" =
        raw.polarity === "negated" ? "negated" : "affirmed";

      const confidence =
        typeof raw.confidence === "number" &&
        Number.isFinite(raw.confidence) &&
        raw.confidence >= 0 &&
        raw.confidence <= 1
          ? raw.confidence
          : undefined;

      const scope: "system" | "user" | undefined =
        raw.scope === "system" || raw.scope === "user" ? raw.scope : undefined;

      const sourceIds: string[] = [];
      if (Array.isArray(raw.evidence)) {
        const seen = new Set<string>();
        for (const ev of raw.evidence) {
          if (sourceIds.length >= 5) {
            break;
          }
          if (
            isPlainRecord(ev) &&
            typeof ev.source_id === "string" &&
            isValidUuid(ev.source_id) &&
            !seen.has(ev.source_id)
          ) {
            seen.add(ev.source_id);
            sourceIds.push(ev.source_id);
          }
        }
      }

      if (epoch !== cacheEpoch) {
        return {
          id: factId,
          resolutionStatus: "error",
          errorMessage: "Session changed.",
        };
      }

      const [subjectLookup, relationLookup, objectLookup] = await Promise.all([
        fetchEntityLabel(subjectId, epoch),
        fetchRelationLabel(relationId, epoch),
        objectEntityId
          ? fetchEntityLabel(objectEntityId, epoch)
          : Promise.resolve<LabelLookupResult<RawEntityLabel>>({
              status: "unavailable",
              value: null,
            }),
      ]);

      const hasTransientLabelError =
        subjectLookup.status === "error" ||
        relationLookup.status === "error" ||
        (objectEntityId !== null && objectLookup.status === "error");

      const subjText =
        subjectLookup.value?.label ?? shortIdLabel("entity", subjectId);
      const relText =
        relationLookup.value?.slug ?? shortIdLabel("relation", relationId);
      const objText = objectEntityId
        ? (objectLookup.value?.label ?? shortIdLabel("entity", objectEntityId))
        : (objectValue ?? "");
      const prefix = polarity === "negated" ? "NOT " : "";
      const statement = sanitizeDisplayString(
        `${prefix}${subjText} — ${relText} → ${objText}`,
        240
      );

      const resolved: ResolvedFactEvidence = {
        id: factId,
        resolutionStatus: "resolved",
        statement: statement ?? shortIdLabel("fact", factId),
        verificationStatus,
        polarity,
        ...(confidence !== undefined ? { confidence } : {}),
        ...(scope ? { scope } : {}),
        archived: status === "archived",
        ...(sourceIds.length > 0 ? { sourceIds } : {}),
        ...(hasTransientLabelError ? { hasTransientLabelError: true } : {}),
      };
      if (epoch === cacheEpoch && !hasTransientLabelError) {
        setCached(factCache, factId, resolved);
      }
      return resolved;
    } catch (error) {
      if (
        error instanceof ApiHttpError &&
        (error.status === 404 || error.status === 403)
      ) {
        const unavail: ResolvedFactEvidence = {
          id: factId,
          resolutionStatus: "unavailable",
        };
        if (epoch === cacheEpoch) {
          setCached(factCache, factId, unavail);
        }
        return unavail;
      }
      return {
        id: factId,
        resolutionStatus: "error",
        errorMessage: "Temporarily unavailable.",
      };
    }
  })();

  inflightFacts.set(factId, promise);
  void promise.finally(() => {
    if (inflightFacts.get(factId) === promise) {
      inflightFacts.delete(factId);
    }
  });
  return promise;
}

async function resolveSingleSource(
  sourceId: string,
  epoch: number
): Promise<ResolvedSourceEvidence> {
  if (!isValidUuid(sourceId)) {
    return { id: sourceId, resolutionStatus: "invalid" };
  }
  if (epoch !== cacheEpoch) {
    return {
      id: sourceId,
      resolutionStatus: "error",
      errorMessage: "Session changed.",
    };
  }
  const cached = getCached(sourceCache, sourceId);
  if (cached) {
    return cached;
  }
  const existing = inflightSources.get(sourceId);
  if (existing) {
    return existing;
  }

  const promise: Promise<ResolvedSourceEvidence> = (async () => {
    try {
      const raw = await apiRequest<unknown>(
        `/api/v1/knowledge/sources/${encodeURIComponent(sourceId)}`,
        { auth: true, timeoutMs: EVIDENCE_REQUEST_TIMEOUT_MS }
      );
      if (epoch !== cacheEpoch) {
        return {
          id: sourceId,
          resolutionStatus: "error",
          errorMessage: "Session changed.",
        };
      }
      if (!isPlainRecord(raw)) {
        return {
          id: sourceId,
          resolutionStatus: "error",
          errorMessage: "Unexpected source response format.",
        };
      }
      const status = raw.status;
      if (status === "deleted") {
        const deletedRes: ResolvedSourceEvidence = {
          id: sourceId,
          resolutionStatus: "unavailable",
        };
        if (epoch === cacheEpoch) {
          setCached(sourceCache, sourceId, deletedRes);
        }
        return deletedRes;
      }
      if (status !== "active" && status !== "archived") {
        return {
          id: sourceId,
          resolutionStatus: "error",
          errorMessage: "Malformed source status.",
        };
      }

      const title = sanitizeDisplayString(raw.title, 160);
      if (!title) {
        return {
          id: sourceId,
          resolutionStatus: "error",
          errorMessage: "Malformed source title.",
        };
      }
      const sourceType =
        sanitizeDisplayString(raw.source_type, 40) ?? undefined;
      const uri = sanitizeSafeHttpUri(raw.uri);
      const scope: "system" | "user" | undefined =
        raw.scope === "system" || raw.scope === "user" ? raw.scope : undefined;

      const resolved: ResolvedSourceEvidence = {
        id: sourceId,
        resolutionStatus: "resolved",
        title,
        ...(sourceType ? { sourceType } : {}),
        uri,
        ...(scope ? { scope } : {}),
        archived: status === "archived",
      };
      if (epoch === cacheEpoch) {
        setCached(sourceCache, sourceId, resolved);
      }
      return resolved;
    } catch (error) {
      if (
        error instanceof ApiHttpError &&
        (error.status === 404 || error.status === 403)
      ) {
        const unavail: ResolvedSourceEvidence = {
          id: sourceId,
          resolutionStatus: "unavailable",
        };
        if (epoch === cacheEpoch) {
          setCached(sourceCache, sourceId, unavail);
        }
        return unavail;
      }
      return {
        id: sourceId,
        resolutionStatus: "error",
        errorMessage: "Temporarily unavailable.",
      };
    }
  })();

  inflightSources.set(sourceId, promise);
  void promise.finally(() => {
    if (inflightSources.get(sourceId) === promise) {
      inflightSources.delete(sourceId);
    }
  });
  return promise;
}

async function runBoundedPool<T, R>(
  items: readonly T[],
  concurrency: number,
  worker: (item: T) => Promise<R>
): Promise<R[]> {
  const results = new Array<R>(items.length);
  let cursor = 0;

  async function next(): Promise<void> {
    while (cursor < items.length) {
      const idx = cursor;
      cursor += 1;
      results[idx] = await worker(items[idx]);
    }
  }

  const workerCount = Math.min(Math.max(1, concurrency), items.length);
  await Promise.all(Array.from({ length: workerCount }, () => next()));
  return results;
}

function dedupeIds(ids: readonly string[]): string[] {
  const unique: string[] = [];
  const seen = new Set<string>();
  for (const raw of ids) {
    const clean = sanitizeDisplayString(raw, 128);
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      unique.push(clean);
    }
  }
  return unique;
}

/**
 * Resolve bounded fact and source references into sanitized human-readable evidence
 * using existing authorized knowledge APIs with single-flight deduplication and caching.
 */
export async function resolveGroundingEvidence(params: {
  factIds: readonly string[];
  sourceIds: readonly string[];
}): Promise<ResolvedEvidenceBundle> {
  ensureSessionCacheConsistency();
  const epoch = cacheEpoch;

  const uniqueFactIds = dedupeIds(params.factIds);
  const uniqueSourceIds = dedupeIds(params.sourceIds);

  const boundedFactIds = uniqueFactIds.slice(0, MAX_RESOLVE_FACT_IDS);
  const boundedSourceIds = uniqueSourceIds.slice(0, MAX_RESOLVE_SOURCE_IDS);

  const [facts, sources] = await Promise.all([
    boundedFactIds.length > 0
      ? runBoundedPool(boundedFactIds, MAX_CONCURRENCY, (id) =>
          resolveSingleFact(id, epoch)
        )
      : Promise.resolve([]),
    boundedSourceIds.length > 0
      ? runBoundedPool(boundedSourceIds, MAX_CONCURRENCY, (id) =>
          resolveSingleSource(id, epoch)
        )
      : Promise.resolve([]),
  ]);

  const hasTransientErrors =
    facts.some(
      (f) => f.resolutionStatus === "error" || f.hasTransientLabelError === true
    ) || sources.some((s) => s.resolutionStatus === "error");

  return {
    facts,
    sources,
    omittedFactCount: Math.max(0, uniqueFactIds.length - boundedFactIds.length),
    omittedSourceCount: Math.max(
      0,
      uniqueSourceIds.length - boundedSourceIds.length
    ),
    hasTransientErrors,
  };
}
