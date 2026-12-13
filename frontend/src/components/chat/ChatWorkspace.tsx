"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  resolveDefaultAgentId,
  resolveNewConversationAgentId,
  resolvePreservedConversationSelection,
  shouldAwaitAgentLoadOnSubmit,
  shouldCommitAsyncLoad,
} from "@/components/agents/AgentSelector";
import { PrivateAgentManager } from "@/components/agents/PrivateAgentManager";
import { AuthForm } from "@/components/auth/AuthForm";
import { ConversationHeader } from "@/components/chat/ConversationHeader";
import { ConversationSidebar } from "@/components/chat/ConversationSidebar";
import { extractAssistantMetadata } from "@/components/chat/MessageBubble";
import { MessageComposer } from "@/components/chat/MessageComposer";
import {
  MessageList,
  type StreamingDraftState,
  type TurnErrorBanner,
} from "@/components/chat/MessageList";
import { useAuth } from "@/context/AuthProvider";
import { listAgents } from "@/lib/agentApi";
import { ApiHttpError } from "@/lib/api";
import {
  archiveConversation,
  cancelConversationTurn,
  createConversation,
  deleteConversation,
  getConversation,
  listConversationMessages,
  listConversations,
  unarchiveConversation,
  updateConversationAgent,
  updateConversationTitle,
} from "@/lib/chatApi";
import { streamConversationTurn } from "@/lib/sseClient";
import type { AgentResponse } from "@/types/agent";
import type {
  Conversation,
  ListableConversationStatus,
  Message,
  ProviderModelMeta,
} from "@/types/chat";

const CONVERSATION_PAGE_SIZE = 30;
const AGENT_PAGE_SIZE = 100;
const AGENT_MAX_PAGES = 10;
const MESSAGE_PAGE_SIZE = 100;
const DEFAULT_TITLE = "New conversation";

function deriveTitleFromPrompt(prompt: string): string {
  const firstLine = prompt.trim().split(/\r?\n/)[0]?.trim() ?? "";
  if (!firstLine) {
    return DEFAULT_TITLE;
  }
  return firstLine.length > 60 ? `${firstLine.slice(0, 57)}...` : firstLine;
}

function findLatestProviderModel(
  messages: Message[]
): ProviderModelMeta | null {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const msg = messages[i];
    if (msg.role === "assistant") {
      const meta = extractAssistantMetadata(msg);
      if (meta) {
        return { provider: meta.provider, model: meta.model };
      }
    }
  }
  return null;
}

export function ChatWorkspace() {
  const { status: authStatus, user } = useAuth();

  // Sidebar conversation state
  const [statusFilter, setStatusFilter] =
    useState<ListableConversationStatus>("active");
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [conversationsLoading, setConversationsLoading] = useState(false);
  const [conversationsLoadingMore, setConversationsLoadingMore] =
    useState(false);
  const [conversationsHasMore, setConversationsHasMore] = useState(false);
  const [conversationsError, setConversationsError] = useState<string | null>(
    null
  );
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);

  // Selected conversation & messages
  const [selectedConversationId, setSelectedConversationId] = useState<
    string | null
  >(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [optimisticMessageId, setOptimisticMessageId] = useState<string | null>(
    null
  );
  const [messagesLoading, setMessagesLoading] = useState(false);
  const [messagesLoadingMore, setMessagesLoadingMore] = useState(false);
  const [messagesHasMore, setMessagesHasMore] = useState(false);
  const [messagesOffset, setMessagesOffset] = useState(0);

  // Active streaming, composer, and turn status
  const [composerText, setComposerText] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [streamingConversationId, setStreamingConversationId] = useState<
    string | null
  >(null);
  const [streamingDraft, setStreamingDraft] =
    useState<StreamingDraftState | null>(null);
  const [liveProviderModel, setLiveProviderModel] =
    useState<ProviderModelMeta | null>(null);
  const [cancelledNotice, setCancelledNotice] = useState<string | null>(null);
  const [turnError, setTurnError] = useState<TurnErrorBanner | null>(null);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [lastSubmittedPrompt, setLastSubmittedPrompt] = useState<string | null>(
    null
  );
  const [unarchiving, setUnarchiving] = useState(false);

  // Agent selection & private agent management state
  const [agents, setAgents] = useState<AgentResponse[]>([]);
  const [agentsLoading, setAgentsLoading] = useState(false);
  const [agentsError, setAgentsError] = useState<string | null>(null);
  const [draftAgentId, setDraftAgentId] = useState<string | null>(null);
  const [updatingAgent, setUpdatingAgent] = useState(false);
  const [agentManagerOpen, setAgentManagerOpen] = useState(false);
  const hasUserSelectedDraftAgentRef = useRef(false);
  const draftAgentIdRef = useRef<string | null>(null);
  const agentsLoadedRef = useRef(false);
  const agentLoadSeqRef = useRef(0);
  const agentLoadAbortRef = useRef<AbortController | null>(null);
  const activeAgentLoadPromiseRef = useRef<Promise<AgentResponse[] | null> | null>(
    null
  );

  // Refs for cancellation & async safety
  const selectedConversationIdRef = useRef<string | null>(null);
  const abortControllerRef = useRef<AbortController | null>(null);
  const streamingConvIdRef = useRef<string | null>(null);
  const stopFallbackTimerRef = useRef<ReturnType<typeof setTimeout> | null>(
    null
  );
  const messageLoadSeqRef = useRef(0);

  const selectConversationId = useCallback((nextId: string | null) => {
    selectedConversationIdRef.current = nextId;
    setSelectedConversationId(nextId);
  }, []);

  const activeProviderModel = useMemo(
    () => liveProviderModel ?? findLatestProviderModel(messages),
    [liveProviderModel, messages]
  );

  const selectedConversation = useMemo(
    () =>
      conversations.find((item) => item.id === selectedConversationId) ?? null,
    [conversations, selectedConversationId]
  );

  const clearStopFallbackTimer = useCallback(() => {
    if (stopFallbackTimerRef.current !== null) {
      clearTimeout(stopFallbackTimerRef.current);
      stopFallbackTimerRef.current = null;
    }
  }, []);

  const abortActiveStreamImmediately = useCallback(
    (notifyBackend: boolean) => {
      clearStopFallbackTimer();
      const activeId = streamingConvIdRef.current;
      const controller = abortControllerRef.current;
      abortControllerRef.current = null;
      streamingConvIdRef.current = null;
      if (controller && !controller.signal.aborted) {
        controller.abort();
      }
      if (notifyBackend && activeId) {
        void cancelConversationTurn(activeId, { keepalive: true }).catch(
          () => undefined
        );
      }
      setStreamingConversationId(null);
      setStreamingDraft(null);
      setIsSubmitting(false);
    },
    [clearStopFallbackTimer]
  );

  // Cleanup active stream and in-flight agent load on unmount
  useEffect(() => {
    return () => {
      abortActiveStreamImmediately(true);
      agentLoadSeqRef.current += 1;
      agentLoadAbortRef.current?.abort();
      agentLoadAbortRef.current = null;
      activeAgentLoadPromiseRef.current = null;
    };
  }, [abortActiveStreamImmediately]);

  // Reset workspace state cleanly on logout or user switch
  useEffect(() => {
    agentLoadSeqRef.current += 1;
    agentLoadAbortRef.current?.abort();
    agentLoadAbortRef.current = null;
    activeAgentLoadPromiseRef.current = null;
    agentsLoadedRef.current = false;
    hasUserSelectedDraftAgentRef.current = false;

    if (authStatus !== "authenticated") {
      selectConversationId(null);
      abortActiveStreamImmediately(false);
      setConversations([]);
      setMessages([]);
      setOptimisticMessageId(null);
      setLiveProviderModel(null);
      setCancelledNotice(null);
      setTurnError(null);
      setMutationError(null);
      setComposerText("");
      setAgents([]);
      setAgentsLoading(false);
      setAgentsError(null);
      setDraftAgentId(null);
      draftAgentIdRef.current = null;
      setUpdatingAgent(false);
      setAgentManagerOpen(false);
    } else {
      setAgents([]);
      setAgentsError(null);
      setDraftAgentId(null);
      draftAgentIdRef.current = null;
    }
  }, [authStatus, user?.id, abortActiveStreamImmediately, selectConversationId]);

  const loadActiveAgents = useCallback(async (): Promise<AgentResponse[] | null> => {
    const seq = ++agentLoadSeqRef.current;
    agentLoadAbortRef.current?.abort();
    const controller = new AbortController();
    agentLoadAbortRef.current = controller;

    setAgentsLoading(true);
    setAgentsError(null);

    const run = (async (): Promise<AgentResponse[] | null> => {
      try {
        const collected: AgentResponse[] = [];
        let offset = 0;
        for (let pageIndex = 0; pageIndex < AGENT_MAX_PAGES; pageIndex += 1) {
          const page = await listAgents(
            {
              status: "active",
              limit: AGENT_PAGE_SIZE,
              offset,
            },
            controller.signal
          );
          if (!shouldCommitAsyncLoad(seq, agentLoadSeqRef.current, controller.signal.aborted)) {
            return null;
          }
          collected.push(...page.items);
          if (!page.has_more || page.items.length === 0) {
            break;
          }
          offset += page.items.length;
        }
        if (!shouldCommitAsyncLoad(seq, agentLoadSeqRef.current, controller.signal.aborted)) {
          return null;
        }
        agentsLoadedRef.current = true;
        setAgents(collected);
        setDraftAgentId((prev) => {
          const nextId =
            hasUserSelectedDraftAgentRef.current &&
            (prev === null || collected.some((agent) => agent.id === prev))
              ? prev
              : resolveDefaultAgentId(collected);
          if (nextId !== prev) {
            hasUserSelectedDraftAgentRef.current = false;
          }
          draftAgentIdRef.current = nextId;
          return nextId;
        });
        return collected;
      } catch (error) {
        if (!shouldCommitAsyncLoad(seq, agentLoadSeqRef.current, controller.signal.aborted)) {
          return null;
        }
        agentsLoadedRef.current = true;
        const message =
          error instanceof ApiHttpError
            ? error.message
            : "Unable to load available agents.";
        setAgentsError(message);
        return null;
      } finally {
        if (seq === agentLoadSeqRef.current) {
          setAgentsLoading(false);
          activeAgentLoadPromiseRef.current = null;
        }
      }
    })();

    activeAgentLoadPromiseRef.current = run;
    return run;
  }, []);

  const loadMessagesForConversation = useCallback(
    async (
      conversationId: string,
      reset = true,
      options: { preserveNotices?: boolean; silent?: boolean } = {}
    ) => {
      const { preserveNotices = false, silent = false } = options;
      const seq = ++messageLoadSeqRef.current;
      if (reset) {
        if (!silent) {
          setMessagesLoading(true);
        }
        if (!preserveNotices) {
          setTurnError(null);
          setCancelledNotice(null);
        }
      } else {
        setMessagesLoadingMore(true);
      }

      const nextOffset = reset ? 0 : messagesOffset;
      try {
        const page = await listConversationMessages(conversationId, {
          limit: MESSAGE_PAGE_SIZE,
          offset: nextOffset,
        });
        if (
          seq !== messageLoadSeqRef.current ||
          selectedConversationIdRef.current !== conversationId
        ) {
          return;
        }
        setMessages((prev) => (reset ? page.items : [...prev, ...page.items]));
        if (reset) {
          setLiveProviderModel(null);
        }
        setOptimisticMessageId(null);
        setMessagesOffset(nextOffset + page.items.length);
        setMessagesHasMore(page.has_more);
      } catch (error) {
        if (
          seq !== messageLoadSeqRef.current ||
          selectedConversationIdRef.current !== conversationId
        ) {
          return;
        }
        const message =
          error instanceof ApiHttpError
            ? error.message
            : "Failed to load conversation messages.";
        setTurnError({
          message,
          code: error instanceof ApiHttpError ? error.code : undefined,
          retryable: true,
          requestId:
            error instanceof ApiHttpError ? error.requestId : undefined,
          userMessagePreserved: false,
        });
      } finally {
        if (seq === messageLoadSeqRef.current) {
          if (!silent) {
            setMessagesLoading(false);
          }
          setMessagesLoadingMore(false);
        }
      }
    },
    [messagesOffset]
  );

  const loadConversations = useCallback(
    async (
      filter: ListableConversationStatus,
      append = false,
      preserveNullSelection = false
    ) => {
      if (append) {
        setConversationsLoadingMore(true);
      } else {
        setConversationsLoading(true);
        setConversationsError(null);
      }

      const offset = append ? conversations.length : 0;
      try {
        const page = await listConversations({
          status: filter,
          limit: CONVERSATION_PAGE_SIZE,
          offset,
        });
        setConversations((prev) =>
          append ? [...prev, ...page.items] : page.items
        );
        setConversationsHasMore(page.has_more);

        if (!append) {
          const nextId = resolvePreservedConversationSelection(
            page.items,
            selectedConversationIdRef.current,
            preserveNullSelection
          );
          selectConversationId(nextId);
        }
      } catch (error) {
        const message =
          error instanceof ApiHttpError
            ? error.message
            : "Unable to load conversations.";
        setConversationsError(message);
      } finally {
        setConversationsLoading(false);
        setConversationsLoadingMore(false);
      }
    },
    [conversations.length, selectConversationId]
  );

  // Initial conversation & agent load when authenticated or filter changes
  useEffect(() => {
    if (authStatus !== "authenticated") {
      return;
    }
    void loadConversations(statusFilter, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authStatus, statusFilter]);

  useEffect(() => {
    if (authStatus !== "authenticated") {
      return;
    }
    void loadActiveAgents();
  }, [authStatus, user?.id, loadActiveAgents]);

  // Load messages whenever selectedConversationId changes (unless we just created it for an active stream)
  const skipNextMessageLoadForIdRef = useRef<string | null>(null);
  useEffect(() => {
    if (authStatus !== "authenticated") {
      return;
    }
    if (!selectedConversationId) {
      setMessages([]);
      setOptimisticMessageId(null);
      setLiveProviderModel(null);
      setMessagesHasMore(false);
      setMessagesOffset(0);
      return;
    }
    if (skipNextMessageLoadForIdRef.current === selectedConversationId) {
      skipNextMessageLoadForIdRef.current = null;
      return;
    }
    void loadMessagesForConversation(selectedConversationId, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authStatus, selectedConversationId]);

  const handleFilterChange = (nextFilter: ListableConversationStatus) => {
    if (nextFilter === statusFilter) {
      return;
    }
    selectConversationId(null);
    if (streamingConvIdRef.current) {
      abortActiveStreamImmediately(true);
    }
    setMutationError(null);
    setStatusFilter(nextFilter);
  };

  const handleSelectConversation = (conversation: Conversation) => {
    if (conversation.id === selectedConversationId) {
      return;
    }
    selectConversationId(conversation.id);
    if (streamingConvIdRef.current) {
      abortActiveStreamImmediately(true);
    }
    setTurnError(null);
    setCancelledNotice(null);
    setMutationError(null);
  };

  const handleNewChat = () => {
    selectConversationId(null);
    if (streamingConvIdRef.current) {
      abortActiveStreamImmediately(true);
    }
    if (statusFilter !== "active") {
      setStatusFilter("active");
    }
    setMessages([]);
    setOptimisticMessageId(null);
    setLiveProviderModel(null);
    setTurnError(null);
    setCancelledNotice(null);
    setMutationError(null);
    setComposerText("");
    hasUserSelectedDraftAgentRef.current = false;
    const defaultId = resolveDefaultAgentId(agents);
    draftAgentIdRef.current = defaultId;
    setDraftAgentId(defaultId);
  };

  const formatMutationError = (error: unknown, fallback: string): string => {
    if (error instanceof ApiHttpError) {
      return error.requestId
        ? `${error.message} (request_id=${error.requestId})`
        : error.message;
    }
    return fallback;
  };

  const handleRenameConversation = async (
    conversationId: string,
    title: string
  ): Promise<boolean> => {
    setMutationError(null);
    try {
      const updated = await updateConversationTitle(conversationId, { title });
      setConversations((prev) =>
        prev.map((item) => (item.id === updated.id ? updated : item))
      );
      return true;
    } catch (error) {
      setMutationError(
        formatMutationError(
          error,
          "Unable to rename conversation. Please check connectivity and try again."
        )
      );
      return false;
    }
  };

  const handleArchiveConversation = async (
    conversationId: string
  ): Promise<boolean> => {
    setMutationError(null);
    try {
      await archiveConversation(conversationId);
      if (streamingConvIdRef.current === conversationId) {
        abortActiveStreamImmediately(true);
      }
      const remaining = conversations.filter(
        (item) => item.id !== conversationId
      );
      setConversations(remaining);
      if (selectedConversationIdRef.current === conversationId) {
        selectConversationId(remaining[0]?.id ?? null);
      }
      return true;
    } catch (error) {
      setMutationError(
        formatMutationError(
          error,
          "Unable to archive conversation. Please check connectivity and try again."
        )
      );
      return false;
    }
  };

  const handleUnarchiveConversation = async (
    conversationId: string
  ): Promise<boolean> => {
    setMutationError(null);
    setUnarchiving(true);
    try {
      const restored = await unarchiveConversation(conversationId);
      if (statusFilter === "archived") {
        setConversations((prev) =>
          prev.filter((item) => item.id !== conversationId)
        );
        selectConversationId(restored.id);
        setStatusFilter("active");
      } else {
        setConversations((prev) =>
          prev.map((item) => (item.id === restored.id ? restored : item))
        );
      }
      return true;
    } catch (error) {
      setMutationError(
        formatMutationError(
          error,
          "Unable to restore conversation. Please check connectivity and try again."
        )
      );
      return false;
    } finally {
      setUnarchiving(false);
    }
  };

  const handleDeleteConversation = async (
    conversationId: string
  ): Promise<boolean> => {
    setMutationError(null);
    try {
      await deleteConversation(conversationId);
      if (streamingConvIdRef.current === conversationId) {
        abortActiveStreamImmediately(true);
      }
      const remaining = conversations.filter(
        (item) => item.id !== conversationId
      );
      setConversations(remaining);
      if (selectedConversationIdRef.current === conversationId) {
        selectConversationId(remaining[0]?.id ?? null);
      }
      return true;
    } catch (error) {
      setMutationError(
        formatMutationError(
          error,
          "Unable to delete conversation. Please check connectivity and try again."
        )
      );
      return false;
    }
  };

  const handleChangeConversationAgent = useCallback(
    async (
      conversationId: string,
      nextAgentId: string | null
    ): Promise<boolean> => {
      if (streamingConvIdRef.current !== null || isSubmitting) {
        setMutationError(
          "Cannot change agent while a turn is active for this conversation."
        );
        return false;
      }
      setMutationError(null);
      setUpdatingAgent(true);
      try {
        const updated = await updateConversationAgent(conversationId, {
          agent_id: nextAgentId,
        });
        setConversations((prev) =>
          prev.map((item) => (item.id === updated.id ? updated : item))
        );
        return true;
      } catch (error) {
        setMutationError(
          formatMutationError(
            error,
            "Unable to update conversation agent. Please try again."
          )
        );
        if (
          error instanceof ApiHttpError &&
          (error.status === 404 || error.status === 409)
        ) {
          void loadActiveAgents();
          void getConversation(conversationId)
            .then((fresh) => {
              setConversations((prev) =>
                prev.map((item) => (item.id === fresh.id ? fresh : item))
              );
            })
            .catch(() => undefined);
        }
        return false;
      } finally {
        setUpdatingAgent(false);
      }
    },
    [isSubmitting, loadActiveAgents]
  );

  const handleAgentsChanged = useCallback(async () => {
    await loadActiveAgents();
    await loadConversations(statusFilter, false, true);
  }, [loadActiveAgents, loadConversations, statusFilter]);

  const handleCloseAgentManager = useCallback(() => {
    setAgentManagerOpen(false);
  }, []);

  const sendPrompt = useCallback(
    async (rawPrompt: string) => {
      const trimmed = rawPrompt.trim();
      if (!trimmed || isSubmitting || streamingConvIdRef.current !== null) {
        return;
      }

      setIsSubmitting(true);
      setTurnError(null);
      setCancelledNotice(null);
      setLastSubmittedPrompt(rawPrompt);

      let targetConversation = selectedConversation;
      let shouldAutoTitle = false;

      try {
        if (!targetConversation) {
          let effectiveAgentId = draftAgentIdRef.current;
          if (
            shouldAwaitAgentLoadOnSubmit({
              hasUserSelected: hasUserSelectedDraftAgentRef.current,
              agentsLoaded: agentsLoadedRef.current,
              hasInFlightLoad: activeAgentLoadPromiseRef.current !== null,
            })
          ) {
            const pendingLoad =
              activeAgentLoadPromiseRef.current ?? loadActiveAgents();
            const resolvedAgents = await pendingLoad;
            effectiveAgentId = resolveNewConversationAgentId({
              draftAgentId: draftAgentIdRef.current,
              hasUserSelected: hasUserSelectedDraftAgentRef.current,
              resolvedAgents,
            });
          }
          const derivedTitle = deriveTitleFromPrompt(rawPrompt);
          targetConversation = await createConversation({
            title: derivedTitle,
            agent_id: effectiveAgentId,
          });
          skipNextMessageLoadForIdRef.current = targetConversation.id;
          setConversations((prev) => [targetConversation!, ...prev]);
          selectConversationId(targetConversation.id);
        } else if (
          targetConversation.title === DEFAULT_TITLE &&
          messages.length === 0
        ) {
          shouldAutoTitle = true;
        }
      } catch (error) {
        setIsSubmitting(false);
        const msg =
          error instanceof ApiHttpError
            ? error.message
            : "Could not create a new conversation.";
        if (
          error instanceof ApiHttpError &&
          (error.status === 404 || error.code === "agent_unavailable")
        ) {
          void loadActiveAgents();
        }
        setTurnError({
          message: msg,
          code: error instanceof ApiHttpError ? error.code : undefined,
          retryable: !(
            error instanceof ApiHttpError &&
            (error.status === 404 || error.code === "agent_unavailable")
          ),
          requestId:
            error instanceof ApiHttpError ? error.requestId : undefined,
          userMessagePreserved: false,
        });
        return;
      }

      const conversationId = targetConversation.id;
      const isCurrentConversation = (): boolean =>
        selectedConversationIdRef.current === conversationId;
      const optimisticId = `optimistic-${Date.now()}`;
      const nowIso = new Date().toISOString();
      const optimisticUserMessage: Message = {
        id: optimisticId,
        conversation_id: conversationId,
        sender_user_id: user?.id ?? null,
        role: "user",
        content: rawPrompt,
        sequence_number:
          messages.length > 0
            ? messages[messages.length - 1].sequence_number + 1
            : 1,
        metadata: {},
        created_at: nowIso,
        updated_at: nowIso,
      };

      setComposerText("");
      setMessages((prev) => [...prev, optimisticUserMessage]);
      setOptimisticMessageId(optimisticId);
      setStreamingConversationId(conversationId);
      streamingConvIdRef.current = conversationId;
      setStreamingDraft({
        text: "",
        stopping: false,
        providerModel: activeProviderModel,
      });

      const controller = new AbortController();
      abortControllerRef.current = controller;

      let persistedUserMessageReceived = false;

      try {
        const result = await streamConversationTurn({
          conversationId,
          payload: { content: rawPrompt },
          signal: controller.signal,
          onEvent: (event) => {
            if (
              streamingConvIdRef.current !== conversationId ||
              !isCurrentConversation()
            ) {
              return;
            }

            switch (event.event) {
              case "turn.started": {
                persistedUserMessageReceived = true;
                const nextMeta: ProviderModelMeta = {
                  provider: event.provider,
                  model: event.model,
                };
                setLiveProviderModel(nextMeta);
                setStreamingDraft((prev) =>
                  prev
                    ? { ...prev, providerModel: nextMeta }
                    : { text: "", stopping: false, providerModel: nextMeta }
                );
                setMessages((prev) =>
                  prev.map((m) =>
                    m.id === optimisticId ? event.user_message : m
                  )
                );
                setOptimisticMessageId(null);
                setConversations((prev) => {
                  const updated = prev.map((c) =>
                    c.id === conversationId
                      ? {
                          ...c,
                          last_message_at: event.user_message.created_at,
                          updated_at: event.user_message.created_at,
                        }
                      : c
                  );
                  const target = updated.find((c) => c.id === conversationId);
                  return target
                    ? [
                        target,
                        ...updated.filter((c) => c.id !== conversationId),
                      ]
                    : updated;
                });

                if (shouldAutoTitle) {
                  const derived = deriveTitleFromPrompt(rawPrompt);
                  if (derived !== DEFAULT_TITLE) {
                    void updateConversationTitle(conversationId, {
                      title: derived,
                    })
                      .then((renamed) => {
                        setConversations((prev) =>
                          prev.map((c) => (c.id === renamed.id ? renamed : c))
                        );
                      })
                      .catch(() => undefined);
                  }
                }
                break;
              }

              case "message.delta": {
                if (event.delta) {
                  setStreamingDraft((prev) =>
                    prev
                      ? { ...prev, text: prev.text + event.delta }
                      : {
                          text: event.delta,
                          stopping: false,
                          providerModel: activeProviderModel,
                        }
                  );
                }
                break;
              }

              case "turn.completed": {
                const nextMeta: ProviderModelMeta = {
                  provider: event.provider,
                  model: event.model,
                };
                setLiveProviderModel(nextMeta);
                setMessages((prev) => {
                  const withoutOptimistic = prev.filter(
                    (m) =>
                      m.id !== optimisticId &&
                      m.id !== event.user_message.id &&
                      m.id !== event.assistant_message.id
                  );
                  return [
                    ...withoutOptimistic,
                    event.user_message,
                    event.assistant_message,
                  ];
                });
                setOptimisticMessageId(null);
                setStreamingDraft(null);
                setConversations((prev) =>
                  prev.map((c) =>
                    c.id === conversationId
                      ? {
                          ...c,
                          last_message_at: event.assistant_message.created_at,
                          updated_at: event.assistant_message.created_at,
                        }
                      : c
                  )
                );
                break;
              }

              case "turn.cancelled": {
                setStreamingDraft(null);
                setCancelledNotice(
                  event.reason === "server_shutdown"
                    ? "Generation stopped because the server is shutting down. Your message was saved; no partial reply was stored."
                    : "Generation stopped. Your message was saved; the incomplete reply was discarded."
                );
                break;
              }

              case "turn.error": {
                setStreamingDraft(null);
                setTurnError({
                  message: event.message,
                  code: event.code,
                  retryable: event.retryable,
                  requestId: event.request_id,
                  userMessagePreserved: true,
                });
                break;
              }

              case "heartbeat":
                break;
            }
          },
        });

        // Stream closed cleanly without a terminal event (unexpected upstream drop).
        if (
          result.terminalEvent === null &&
          !controller.signal.aborted &&
          isCurrentConversation()
        ) {
          setStreamingDraft(null);
          setTurnError({
            message:
              "Connection closed before the response finished. Syncing conversation state...",
            code: "stream_interrupted",
            retryable: true,
            userMessagePreserved: persistedUserMessageReceived,
          });
          void loadMessagesForConversation(conversationId, true, {
            preserveNotices: true,
            silent: true,
          });
        }
      } catch (error) {
        // Ignore stale stream errors/aborts if the user has already switched away.
        if (!isCurrentConversation()) {
          return;
        }

        const isAbort =
          controller.signal.aborted ||
          (error instanceof Error && error.name === "AbortError");

        if (isAbort) {
          setStreamingDraft(null);
          if (persistedUserMessageReceived) {
            setCancelledNotice(
              "Generation stopped. Syncing conversation with server state."
            );
            void loadMessagesForConversation(conversationId, true, {
              preserveNotices: true,
              silent: true,
            });
          } else {
            setMessages((prev) => prev.filter((m) => m.id !== optimisticId));
            setOptimisticMessageId(null);
          }
        } else if (error instanceof ApiHttpError) {
          setStreamingDraft(null);
          if (!persistedUserMessageReceived) {
            // Pre-stream rejection (401/404/409/422/503): Tx A did NOT persist user message.
            setMessages((prev) => prev.filter((m) => m.id !== optimisticId));
            setOptimisticMessageId(null);
            setComposerText(rawPrompt);
          }
          const friendlyMessage =
            error.status === 503 &&
            error.message.toLowerCase().includes("not configured")
              ? "AI inference provider is not configured on the backend (NEXA_INFERENCE_PROVIDER=none)."
              : error.message;
          if (error.status === 404 || error.code === "agent_unavailable") {
            void loadActiveAgents();
            void getConversation(conversationId)
              .then((fresh) => {
                setConversations((prev) =>
                  prev.map((item) => (item.id === fresh.id ? fresh : item))
                );
              })
              .catch(() => undefined);
          }
          setTurnError({
            message: friendlyMessage,
            code: error.code,
            retryable: error.status >= 500 || error.status === 429,
            requestId: error.requestId,
            userMessagePreserved: persistedUserMessageReceived,
          });
        } else {
          setStreamingDraft(null);
          if (!persistedUserMessageReceived) {
            setMessages((prev) => prev.filter((m) => m.id !== optimisticId));
            setOptimisticMessageId(null);
            setComposerText(rawPrompt);
          }
          setTurnError({
            message:
              "Network error while streaming response. Please check connectivity and try again.",
            code: "network_error",
            retryable: true,
            userMessagePreserved: persistedUserMessageReceived,
          });
        }
      } finally {
        const isActiveController = abortControllerRef.current === controller;
        if (isActiveController) {
          clearStopFallbackTimer();
          abortControllerRef.current = null;
        }
        if (streamingConvIdRef.current === conversationId) {
          streamingConvIdRef.current = null;
          setStreamingConversationId(null);
        }
        if (isActiveController || isCurrentConversation()) {
          setStreamingDraft(null);
          setIsSubmitting(false);
        }
      }
    },
    [
      isSubmitting,
      selectedConversation,
      messages,
      user?.id,
      activeProviderModel,
      clearStopFallbackTimer,
      loadActiveAgents,
      loadMessagesForConversation,
      selectConversationId,
    ]
  );

  const handleStopGeneration = useCallback(() => {
    const activeId = streamingConvIdRef.current;
    if (!activeId) {
      return;
    }

    setStreamingDraft((prev) => (prev ? { ...prev, stopping: true } : prev));

    // Request authoritative backend cancellation first so either `turn.cancelled`
    // or an already-persisting `turn.completed` arrives cleanly without split-brain.
    void cancelConversationTurn(activeId).catch(() => undefined);

    clearStopFallbackTimer();
    stopFallbackTimerRef.current = setTimeout(() => {
      if (streamingConvIdRef.current === activeId) {
        abortControllerRef.current?.abort();
      }
    }, 1800);
  }, [clearStopFallbackTimer]);

  if (authStatus === "loading") {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 px-6 text-sm text-slate-400">
        <span className="h-6 w-6 animate-spin rounded-full border-2 border-slate-700 border-t-sky-400" />
        <span>Restoring your session...</span>
      </div>
    );
  }

  if (authStatus === "unauthenticated") {
    return (
      <div className="flex flex-1 flex-col items-center justify-center overflow-y-auto px-4 py-8">
        <div className="mb-6 text-center">
          <h1 className="text-2xl font-bold tracking-tight text-white">
            Conversational Workspace
          </h1>
          <p className="mt-1.5 text-sm text-slate-400">
            Sign in or create an account to access your private streaming AI
            workspace.
          </p>
        </div>
        <AuthForm />
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-1 overflow-hidden">
      <ConversationSidebar
        conversations={conversations}
        selectedConversationId={selectedConversationId}
        streamingConversationId={streamingConversationId}
        statusFilter={statusFilter}
        loading={conversationsLoading}
        loadingMore={conversationsLoadingMore}
        hasMore={conversationsHasMore}
        error={conversationsError}
        mobileOpen={mobileSidebarOpen}
        onCloseMobile={() => setMobileSidebarOpen(false)}
        onChangeFilter={handleFilterChange}
        onNewChat={handleNewChat}
        onSelectConversation={handleSelectConversation}
        onRenameConversation={handleRenameConversation}
        onArchiveConversation={handleArchiveConversation}
        onUnarchiveConversation={handleUnarchiveConversation}
        onDeleteConversation={handleDeleteConversation}
        onLoadMore={() => void loadConversations(statusFilter, true)}
        onRetryLoad={() => void loadConversations(statusFilter, false)}
        onOpenAgentManager={() => setAgentManagerOpen(true)}
      />

      <section
        aria-label="Active conversation"
        className="flex min-w-0 flex-1 flex-col bg-slate-950"
      >
        <ConversationHeader
          conversation={selectedConversation}
          providerModel={activeProviderModel}
          isStreaming={streamingConversationId !== null}
          agents={agents}
          agentsLoading={agentsLoading}
          agentsError={agentsError}
          updatingAgent={updatingAgent}
          onOpenMobileSidebar={() => setMobileSidebarOpen(true)}
          onRename={handleRenameConversation}
          onChangeAgent={handleChangeConversationAgent}
          onRetryLoadAgents={() => void loadActiveAgents()}
        />

        {mutationError && (
          <div
            role="alert"
            data-testid="conversation-mutation-error"
            className="flex items-center justify-between gap-3 border-b border-rose-500/35 bg-rose-950/35 px-4 py-2.5 text-xs text-rose-200 sm:px-6"
          >
            <span>{mutationError}</span>
            <button
              type="button"
              onClick={() => setMutationError(null)}
              className="shrink-0 font-semibold text-rose-300 underline-offset-2 hover:underline"
            >
              Dismiss
            </button>
          </div>
        )}

        <MessageList
          messages={messages}
          optimisticMessageId={optimisticMessageId}
          loading={messagesLoading}
          loadingOlder={messagesLoadingMore}
          hasMoreMessages={messagesHasMore}
          onLoadOlder={() => {
            if (selectedConversationId) {
              void loadMessagesForConversation(selectedConversationId, false);
            }
          }}
          streamingDraft={streamingDraft}
          cancelledNotice={cancelledNotice}
          onDismissCancelled={() => setCancelledNotice(null)}
          turnError={turnError}
          onDismissError={() => setTurnError(null)}
          onRetryLastPrompt={
            lastSubmittedPrompt
              ? () => void sendPrompt(lastSubmittedPrompt)
              : undefined
          }
          onRefreshMessages={() => {
            if (selectedConversationId) {
              void loadMessagesForConversation(selectedConversationId, true);
            }
          }}
          onSelectStarterPrompt={(prompt) => {
            if (!isSubmitting && streamingConversationId === null) {
              void sendPrompt(prompt);
            }
          }}
          agents={agents}
          agentsLoading={agentsLoading}
          agentsError={agentsError}
          selectedAgentId={draftAgentId}
          agentSelectorDisabled={isSubmitting}
          onSelectAgent={(nextId) => {
            hasUserSelectedDraftAgentRef.current = true;
            draftAgentIdRef.current = nextId;
            setDraftAgentId(nextId);
          }}
          onRetryLoadAgents={() => void loadActiveAgents()}
        />

        <MessageComposer
          value={composerText}
          onChange={setComposerText}
          onSubmit={() => void sendPrompt(composerText)}
          onStop={handleStopGeneration}
          isStreaming={streamingConversationId !== null}
          isStopping={streamingDraft?.stopping ?? false}
          isSubmitting={isSubmitting}
          isArchived={selectedConversation?.status === "archived"}
          unarchiving={unarchiving}
          onUnarchive={() => {
            if (selectedConversation) {
              void handleUnarchiveConversation(selectedConversation.id);
            }
          }}
        />
      </section>

      <PrivateAgentManager
        open={agentManagerOpen}
        onClose={handleCloseAgentManager}
        onAgentsChanged={handleAgentsChanged}
      />
    </div>
  );
}
