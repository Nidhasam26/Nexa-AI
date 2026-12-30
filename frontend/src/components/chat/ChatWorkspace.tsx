"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { NexaMascot } from "@/components/brand/NexaMascot";
import { AuthForm } from "@/components/auth/AuthForm";
import { AgentContextDrawer } from "@/components/chat/AgentContextDrawer";
import { ConversationHeader } from "@/components/chat/ConversationHeader";
import { ConversationSidebar } from "@/components/chat/ConversationSidebar";
import { extractAssistantMetadata } from "@/components/chat/MessageBubble";
import { MessageComposer } from "@/components/chat/MessageComposer";
import {
  MessageList,
  type StreamingDraftState,
  type TurnErrorBanner,
} from "@/components/chat/MessageList";
import { ShareDialog } from "@/components/chat/ShareDialog";
import { useAuth } from "@/context/AuthProvider";
import { ApiHttpError } from "@/lib/api";
import {
  archiveConversation,
  cancelConversationTurn,
  createConversation,
  deleteConversation,
  deleteConversationMessage,
  getConversation,
  listConversationMessages,
  listConversations,
  setMessageFeedback,
  unarchiveConversation,
  updateConversationTitle,
  updateUserMessage,
} from "@/lib/chatApi";
import {
  buildReplyReference,
  extractReplyTo,
  formatConversationForShare,
  formatResponseForShare,
} from "@/lib/messageActions";
import { streamConversationTurn } from "@/lib/sseClient";
import {
  CANCELLED_SETTLE_MS,
  deriveChatMascotState,
  type MascotStatusTone,
  SUCCESS_DISPLAY_MS,
  TYPING_IDLE_DELAY_MS,
  WELCOME_GREETING_MS,
} from "@/lib/mascotState";
import type {
  Conversation,
  ListableConversationStatus,
  Message,
  MessageFeedbackRating,
  MessageReplyReference,
  ProviderModelMeta,
} from "@/types/chat";

const CONVERSATION_PAGE_SIZE = 30;
const MESSAGE_PAGE_SIZE = 100;
const DEFAULT_TITLE = "New conversation";

const COMPANION_TONE_CLASSES: Readonly<
  Record<MascotStatusTone, { dot: string; badge: string }>
> = {
  cyan: {
    dot: "bg-sky-500 dark:bg-cyan-400",
    badge:
      "border-sky-500/25 bg-sky-500/10 text-sky-800 dark:border-cyan-400/25 dark:bg-cyan-400/10 dark:text-cyan-200",
  },
  emerald: {
    dot: "bg-emerald-500 dark:bg-emerald-400",
    badge:
      "border-emerald-500/30 bg-emerald-500/10 text-emerald-800 dark:border-emerald-400/30 dark:text-emerald-200",
  },
  indigo: {
    dot: "bg-indigo-500 dark:bg-indigo-400",
    badge:
      "border-indigo-500/30 bg-indigo-500/10 text-indigo-800 dark:border-indigo-400/30 dark:text-indigo-200",
  },
  amber: {
    dot: "bg-amber-500 dark:bg-amber-400",
    badge:
      "border-amber-500/35 bg-amber-500/10 text-amber-800 dark:border-amber-400/35 dark:text-amber-200",
  },
  slate: {
    dot: "bg-slate-400",
    badge:
      "border-[var(--nexa-border)] bg-[var(--nexa-surface)] text-[var(--nexa-text-secondary)]",
  },
};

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

function resolvePreservedConversationSelection(
  items: Conversation[],
  currentSelectedId: string | null,
  preserveNullSelection: boolean
): string | null {
  if (currentSelectedId && items.some((c) => c.id === currentSelectedId)) {
    return currentSelectedId;
  }
  if (preserveNullSelection && currentSelectedId === null) {
    return null;
  }
  return items[0]?.id ?? null;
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
  const [desktopSidebarCollapsed, setDesktopSidebarCollapsed] = useState(false);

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
  const [contextPanelOpen, setContextPanelOpen] = useState(false);
  const [attachmentResetSeq, setAttachmentResetSeq] = useState(0);
  const [replyTo, setReplyTo] = useState<MessageReplyReference | null>(null);
  const [highlightedMessageId, setHighlightedMessageId] = useState<string | null>(
    null
  );
  const [shareDialogState, setShareDialogState] = useState<{
    title: string;
    markdownContent: string;
    fileNameBase: string;
  } | null>(null);
  const composerTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const highlightTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Interactive mascot companion state
  const [welcomeActive, setWelcomeActive] = useState(true);
  const [isTyping, setIsTyping] = useState(false);
  const [typingCursorRatio, setTypingCursorRatio] = useState(0.5);
  const [attachingKnowledgeFile, setAttachingKnowledgeFile] = useState(false);
  const [activeToolName, setActiveToolName] = useState<string | null>(null);
  const [hasAttachedSourcesDuringTurn, setHasAttachedSourcesDuringTurn] =
    useState(false);
  const [transientOutcome, setTransientOutcome] = useState<
    "success" | "cancelled" | null
  >(null);

  // Refs for cancellation & async safety
  const selectedConversationIdRef = useRef<string | null>(null);
  const abortControllerRef = useRef<AbortController | null>(null);
  const streamingConvIdRef = useRef<string | null>(null);
  const submitLockRef = useRef(false);
  const stopFallbackTimerRef = useRef<ReturnType<typeof setTimeout> | null>(
    null
  );
  const welcomeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const typingTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const outcomeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const messageLoadSeqRef = useRef(0);
  const conversationLoadSeqRef = useRef(0);
  const pendingAttachedSourceIdsRef = useRef<string[]>([]);
  const pendingAttachedProposalIdsRef = useRef<string[]>([]);
  const pendingSourceProposalMapRef = useRef<Map<string, string | undefined>>(
    new Map()
  );

  const clearMascotTimers = useCallback(() => {
    if (welcomeTimerRef.current !== null) {
      clearTimeout(welcomeTimerRef.current);
      welcomeTimerRef.current = null;
    }
    if (typingTimerRef.current !== null) {
      clearTimeout(typingTimerRef.current);
      typingTimerRef.current = null;
    }
    if (outcomeTimerRef.current !== null) {
      clearTimeout(outcomeTimerRef.current);
      outcomeTimerRef.current = null;
    }
  }, []);

  const triggerWelcomeGreeting = useCallback(() => {
    if (welcomeTimerRef.current !== null) {
      clearTimeout(welcomeTimerRef.current);
      welcomeTimerRef.current = null;
    }
    setWelcomeActive(true);
    welcomeTimerRef.current = setTimeout(() => {
      welcomeTimerRef.current = null;
      setWelcomeActive(false);
    }, WELCOME_GREETING_MS);
  }, []);

  const triggerTransientOutcome = useCallback(
    (outcome: "success" | "cancelled") => {
      if (outcomeTimerRef.current !== null) {
        clearTimeout(outcomeTimerRef.current);
        outcomeTimerRef.current = null;
      }
      setTransientOutcome(outcome);
      outcomeTimerRef.current = setTimeout(
        () => {
          outcomeTimerRef.current = null;
          setTransientOutcome(null);
        },
        outcome === "success" ? SUCCESS_DISPLAY_MS : CANCELLED_SETTLE_MS
      );
    },
    []
  );

  const handleTypingActivity = useCallback((typing: boolean, ratio: number) => {
    if (typingTimerRef.current !== null) {
      clearTimeout(typingTimerRef.current);
      typingTimerRef.current = null;
    }
    if (!typing) {
      setIsTyping(false);
      return;
    }
    setIsTyping(true);
    setTypingCursorRatio(ratio);
    typingTimerRef.current = setTimeout(() => {
      typingTimerRef.current = null;
      setIsTyping(false);
    }, TYPING_IDLE_DELAY_MS);
  }, []);

  const handleToolActivityChange = useCallback(
    (activity: { toolName: string | null; outcome?: "success" | "error" | null }) => {
      setActiveToolName(activity.toolName);
      if (!activity.toolName && activity.outcome === "success") {
        triggerTransientOutcome("success");
      }
    },
    [triggerTransientOutcome]
  );

  const resetPendingAttachments = useCallback(() => {
    pendingAttachedSourceIdsRef.current = [];
    pendingAttachedProposalIdsRef.current = [];
    setAttachmentResetSeq((seq) => seq + 1);
  }, []);

  const userExplicitlyClearedRef = useRef(false);
  const deepLinkConvIdRef = useRef<string | null>(null);

  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    const convParam = new URLSearchParams(window.location.search).get(
      "conversation"
    );
    if (convParam && convParam.trim().length > 0) {
      deepLinkConvIdRef.current = convParam.trim();
    }
  }, []);

  const selectConversationId = useCallback((nextId: string | null) => {
    if (nextId !== null) {
      userExplicitlyClearedRef.current = false;
    }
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
      submitLockRef.current = false;
      setStreamingConversationId(null);
      setStreamingDraft(null);
      setHasAttachedSourcesDuringTurn(false);
      setIsSubmitting(false);
    },
    [clearStopFallbackTimer]
  );

  // Cleanup active stream and mascot timers on unmount
  useEffect(() => {
    triggerWelcomeGreeting();
    return () => {
      clearMascotTimers();
      abortActiveStreamImmediately(true);
    };
  }, [abortActiveStreamImmediately, clearMascotTimers, triggerWelcomeGreeting]);

  // Reset workspace state cleanly on logout or user switch
  useEffect(() => {
    clearMascotTimers();
    userExplicitlyClearedRef.current = false;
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
    setLastSubmittedPrompt(null);
    setStatusFilter("active");
    setUnarchiving(false);
    setContextPanelOpen(false);
    setIsTyping(false);
    setAttachingKnowledgeFile(false);
    setActiveToolName(null);
    setHasAttachedSourcesDuringTurn(false);
    setTransientOutcome(null);
    triggerWelcomeGreeting();
    pendingSourceProposalMapRef.current.clear();
    pendingAttachedSourceIdsRef.current = [];
    pendingAttachedProposalIdsRef.current = [];
    setAttachmentResetSeq((seq) => seq + 1);
  }, [
    authStatus,
    user?.id,
    abortActiveStreamImmediately,
    selectConversationId,
    clearMascotTimers,
    triggerWelcomeGreeting,
  ]);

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
      const convLoadSeq = ++conversationLoadSeqRef.current;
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
        if (convLoadSeq !== conversationLoadSeqRef.current) {
          return;
        }
        setConversations((prev) =>
          append ? [...prev, ...page.items] : page.items
        );
        setConversationsHasMore(page.has_more);

        if (!append) {
          let itemsForSelection = page.items;
          const requestedDeepLink = deepLinkConvIdRef.current;
          if (requestedDeepLink) {
            deepLinkConvIdRef.current = null;
            if (itemsForSelection.some((c) => c.id === requestedDeepLink)) {
              selectConversationId(requestedDeepLink);
              return;
            }
            try {
              const linked = await getConversation(requestedDeepLink);
              if (convLoadSeq !== conversationLoadSeqRef.current) {
                return;
              }
              if (linked.status === filter) {
                itemsForSelection = [linked, ...itemsForSelection];
                setConversations(itemsForSelection);
                selectConversationId(linked.id);
                return;
              }
              if (linked.status === "archived" && filter !== "archived") {
                deepLinkConvIdRef.current = linked.id;
                setStatusFilter("archived");
                return;
              }
            } catch {
              // Ignore inaccessible or invalid deep-linked conversation ID.
            }
          }
          const nextId = resolvePreservedConversationSelection(
            itemsForSelection,
            selectedConversationIdRef.current,
            preserveNullSelection || userExplicitlyClearedRef.current
          );
          selectConversationId(nextId);
        }
      } catch (error) {
        if (convLoadSeq !== conversationLoadSeqRef.current) {
          return;
        }
        const message =
          error instanceof ApiHttpError
            ? error.message
            : "Unable to load conversations.";
        setConversationsError(message);
      } finally {
        if (convLoadSeq === conversationLoadSeqRef.current) {
          setConversationsLoading(false);
          setConversationsLoadingMore(false);
        }
      }
    },
    [conversations.length, selectConversationId]
  );

  useEffect(() => {
    if (authStatus !== "authenticated") {
      return;
    }
    void loadConversations(statusFilter, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authStatus, user?.id, statusFilter]);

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
    setLastSubmittedPrompt(null);
    resetPendingAttachments();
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
    setLastSubmittedPrompt(null);
    setReplyTo(null);
    setTransientOutcome(null);
    setIsTyping(false);
    pendingSourceProposalMapRef.current.clear();
    pendingAttachedSourceIdsRef.current = [];
    pendingAttachedProposalIdsRef.current = [];
    setAttachmentResetSeq((seq) => seq + 1);
  };

  const handleNewChat = useCallback(() => {
    userExplicitlyClearedRef.current = true;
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
    setLastSubmittedPrompt(null);
    setComposerText("");
    setReplyTo(null);
    setTransientOutcome(null);
    setIsTyping(false);
    triggerWelcomeGreeting();
    pendingSourceProposalMapRef.current.clear();
    pendingAttachedSourceIdsRef.current = [];
    pendingAttachedProposalIdsRef.current = [];
    setAttachmentResetSeq((seq) => seq + 1);
  }, [
    abortActiveStreamImmediately,
    selectConversationId,
    statusFilter,
    triggerWelcomeGreeting,
  ]);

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
        resetPendingAttachments();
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
        resetPendingAttachments();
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

  const sendPrompt = useCallback(
    async (
      rawPrompt: string,
      options: {
        baseMessages?: Message[];
        preserveDraftAndAttachments?: boolean;
        replyToOverride?: MessageReplyReference | null;
        alreadyLocked?: boolean;
      } = {}
    ): Promise<boolean> => {
      const trimmed = rawPrompt.trim();
      if (!trimmed || streamingConvIdRef.current !== null) {
        return false;
      }
      if (!options.alreadyLocked) {
        if (submitLockRef.current || isSubmitting) {
          return false;
        }
        submitLockRef.current = true;
        setIsSubmitting(true);
      }

      setTurnError(null);
      setCancelledNotice(null);
      setTransientOutcome(null);
      setIsTyping(false);
      if (typingTimerRef.current !== null) {
        clearTimeout(typingTimerRef.current);
        typingTimerRef.current = null;
      }
      setLastSubmittedPrompt(rawPrompt);

      let targetConversation = selectedConversation;
      let shouldAutoTitle = false;

      try {
        if (!targetConversation) {
          const derivedTitle = deriveTitleFromPrompt(rawPrompt);
          targetConversation = await createConversation({
            title: derivedTitle,
            metadata: { unified_assistant: true },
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
        submitLockRef.current = false;
        setIsSubmitting(false);
        const msg =
          error instanceof ApiHttpError
            ? error.message
            : "Could not create a new conversation.";
        setTurnError({
          message: msg,
          code: error instanceof ApiHttpError ? error.code : undefined,
          retryable: true,
          requestId:
            error instanceof ApiHttpError ? error.requestId : undefined,
          userMessagePreserved: false,
        });
        return false;
      }

      const conversationId = targetConversation.id;
      const isCurrentConversation = (): boolean =>
        selectedConversationIdRef.current === conversationId;
      const optimisticId = `optimistic-${Date.now()}`;
      const nowIso = new Date().toISOString();
      const preserveUiDraft = options.preserveDraftAndAttachments === true;
      const attachedSourceIds = preserveUiDraft
        ? []
        : pendingAttachedSourceIdsRef.current.slice(0, 3);
      const attachedProposalIds = preserveUiDraft
        ? []
        : pendingAttachedProposalIdsRef.current.slice(0, 3);
      const activeReplyTo =
        options.replyToOverride !== undefined
          ? options.replyToOverride
          : preserveUiDraft
            ? null
            : replyTo;
      const effectiveBaseMessages = options.baseMessages ?? messages;
      const userTurnMetadata: Record<string, unknown> = {
        ...(attachedSourceIds.length > 0 ? { attached_source_ids: attachedSourceIds } : {}),
        ...(attachedProposalIds.length > 0 ? { attached_proposal_ids: attachedProposalIds } : {}),
        ...(activeReplyTo ? { reply_to: activeReplyTo } : {}),
      };
      const hasTurnMeta =
        attachedSourceIds.length > 0 ||
        attachedProposalIds.length > 0 ||
        activeReplyTo !== null;
      const optimisticUserMessage: Message = {
        id: optimisticId,
        conversation_id: conversationId,
        sender_user_id: user?.id ?? null,
        role: "user",
        content: rawPrompt,
        sequence_number:
          effectiveBaseMessages.length > 0
            ? effectiveBaseMessages[effectiveBaseMessages.length - 1].sequence_number + 1
            : 1,
        metadata: userTurnMetadata,
        created_at: nowIso,
        updated_at: nowIso,
      };

      if (!preserveUiDraft) {
        setComposerText("");
        setReplyTo(null);
      }
      setHasAttachedSourcesDuringTurn(hasTurnMeta);
      setMessages([...effectiveBaseMessages, optimisticUserMessage]);
      setOptimisticMessageId(optimisticId);
      setStreamingConversationId(conversationId);
      streamingConvIdRef.current = conversationId;
      setStreamingDraft({
        text: "",
        stopping: false,
        phase: "connecting",
        providerModel: activeProviderModel,
      });

      const controller = new AbortController();
      abortControllerRef.current = controller;

      let persistedUserMessageReceived = false;
      let turnSucceededOrAccepted = false;

      try {
        const result = await streamConversationTurn({
          conversationId,
          payload: hasTurnMeta
            ? { content: rawPrompt, metadata: userTurnMetadata }
            : { content: rawPrompt },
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
                turnSucceededOrAccepted = true;
                if (!preserveUiDraft) {
                  pendingAttachedSourceIdsRef.current = [];
                  pendingAttachedProposalIdsRef.current = [];
                  setAttachmentResetSeq((seq) => seq + 1);
                }
                const nextMeta: ProviderModelMeta = {
                  provider: event.provider,
                  model: event.model,
                };
                setLiveProviderModel(nextMeta);
                setStreamingDraft((prev) =>
                  prev
                    ? {
                        ...prev,
                        phase: prev.stopping
                          ? "stopping"
                          : prev.text
                            ? "generating"
                            : "orchestrating",
                        providerModel: nextMeta,
                      }
                    : {
                        text: "",
                        stopping: false,
                        phase: "orchestrating",
                        providerModel: nextMeta,
                      }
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
                      ? {
                          ...prev,
                          phase: prev.stopping ? "stopping" : "generating",
                          text: prev.text + event.delta,
                        }
                      : {
                          text: event.delta,
                          stopping: false,
                          phase: "generating",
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
                triggerTransientOutcome("success");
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
                triggerTransientOutcome("cancelled");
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
        if (!isCurrentConversation()) {
          return false;
        }

        const isAbort =
          controller.signal.aborted ||
          (error instanceof Error && error.name === "AbortError");

        if (isAbort) {
          setStreamingDraft(null);
          triggerTransientOutcome("cancelled");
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
            setMessages((prev) => prev.filter((m) => m.id !== optimisticId));
            setOptimisticMessageId(null);
            if (!preserveUiDraft) {
              setComposerText(rawPrompt);
              if (attachedSourceIds.length > 0) {
                pendingAttachedSourceIdsRef.current = attachedSourceIds;
              }
              if (attachedProposalIds.length > 0) {
                pendingAttachedProposalIdsRef.current = attachedProposalIds;
              }
            }
          }
          const friendlyMessage =
            error.status === 503 &&
            error.message.toLowerCase().includes("not configured")
              ? "AI inference provider is not configured on the server. Please contact an administrator."
              : error.message;
          if (error.status === 404 || error.status === 409) {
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
            if (!preserveUiDraft) {
              setComposerText(rawPrompt);
            }
          }
          setTurnError({
            message:
              "Network error while streaming response. Please check connectivity and try again.",
            code: "network_error",
            retryable: true,
            userMessagePreserved: persistedUserMessageReceived,
          });
        }
        return false;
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
          submitLockRef.current = false;
          setStreamingDraft(null);
          setHasAttachedSourcesDuringTurn(false);
          setIsSubmitting(false);
        }
        submitLockRef.current = false;
      }
      return turnSucceededOrAccepted;
    },
    [
      isSubmitting,
      selectedConversation,
      messages,
      replyTo,
      user?.id,
      activeProviderModel,
      clearStopFallbackTimer,
      loadMessagesForConversation,
      selectConversationId,
      triggerTransientOutcome,
    ]
  );

  const handleStopGeneration = useCallback(() => {
    const activeId = streamingConvIdRef.current;
    if (!activeId) {
      return;
    }

    setStreamingDraft((prev) =>
      prev ? { ...prev, stopping: true, phase: "stopping" } : prev
    );
    void cancelConversationTurn(activeId).catch(() => undefined);

    clearStopFallbackTimer();
    stopFallbackTimerRef.current = setTimeout(() => {
      if (streamingConvIdRef.current === activeId) {
        abortControllerRef.current?.abort();
      }
    }, 1800);
  }, [clearStopFallbackTimer]);

  const handleReplyToMessage = useCallback((target: Message) => {
    setReplyTo(buildReplyReference(target));
    setTimeout(() => composerTextareaRef.current?.focus(), 0);
  }, []);

  const handleJumpToMessage = useCallback((messageId: string) => {
    const el = document.getElementById(`msg-${messageId}`);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    if (highlightTimerRef.current !== null) {
      clearTimeout(highlightTimerRef.current);
    }
    setHighlightedMessageId(messageId);
    highlightTimerRef.current = setTimeout(() => {
      highlightTimerRef.current = null;
      setHighlightedMessageId(null);
    }, 2000);
  }, []);

  useEffect(() => {
    return () => {
      if (highlightTimerRef.current !== null) {
        clearTimeout(highlightTimerRef.current);
      }
    };
  }, []);

  const handleSetMessageFeedback = useCallback(
    async (
      messageId: string,
      rating: MessageFeedbackRating | null
    ): Promise<boolean> => {
      const conversationId = selectedConversationIdRef.current;
      if (!conversationId) {
        return false;
      }
      try {
        const updated = await setMessageFeedback(conversationId, messageId, {
          rating,
        });
        setMessages((prev) =>
          prev.map((m) => (m.id === updated.id ? updated : m))
        );
        return true;
      } catch (error) {
        setMutationError(
          formatMutationError(error, "Unable to save message rating.")
        );
        return false;
      }
    },
    []
  );

  const handleEditUserMessage = useCallback(
    async (messageId: string, content: string): Promise<boolean> => {
      const conversationId = selectedConversationIdRef.current;
      if (!conversationId) {
        return false;
      }
      try {
        const updated = await updateUserMessage(conversationId, messageId, {
          content,
        });
        setMessages((prev) =>
          prev.map((m) => (m.id === updated.id ? updated : m))
        );
        return true;
      } catch (error) {
        setMutationError(
          formatMutationError(error, "Unable to update message.")
        );
        return false;
      }
    },
    []
  );

  const handleDeleteSingleMessage = useCallback(
    async (messageId: string): Promise<boolean> => {
      const conversationId = selectedConversationIdRef.current;
      if (!conversationId) {
        return false;
      }
      try {
        await deleteConversationMessage(conversationId, messageId, {
          truncateFollowing: false,
        });
        setMessages((prev) => prev.filter((m) => m.id !== messageId));
        return true;
      } catch (error) {
        setMutationError(
          formatMutationError(error, "Unable to delete message.")
        );
        return false;
      }
    },
    []
  );

  const handleEditAndResubmit = useCallback(
    async (messageId: string, nextContent: string): Promise<boolean> => {
      const conversationId = selectedConversationIdRef.current;
      if (
        !conversationId ||
        submitLockRef.current ||
        isSubmitting ||
        streamingConvIdRef.current !== null
      ) {
        return false;
      }
      submitLockRef.current = true;
      setIsSubmitting(true);

      const targetMsg = messages.find((m) => m.id === messageId);
      const preserved =
        targetMsg !== undefined
          ? messages.filter((m) => m.sequence_number < targetMsg.sequence_number)
          : messages;
      const originalReplyTo = targetMsg ? extractReplyTo(targetMsg) : null;

      try {
        await deleteConversationMessage(conversationId, messageId, {
          truncateFollowing: true,
        });
        if (selectedConversationIdRef.current !== conversationId) {
          submitLockRef.current = false;
          setIsSubmitting(false);
          return false;
        }
        setMessages(preserved);
      } catch (error) {
        submitLockRef.current = false;
        setIsSubmitting(false);
        setMutationError(
          formatMutationError(
            error,
            "Unable to regenerate branch from edited message."
          )
        );
        return false;
      }

      return await sendPrompt(nextContent, {
        baseMessages: preserved,
        preserveDraftAndAttachments: true,
        replyToOverride: originalReplyTo,
        alreadyLocked: true,
      });
    },
    [isSubmitting, messages, sendPrompt]
  );

  const handleShareSingleMessage = useCallback(
    (target: Message) => {
      const convTitle = selectedConversation?.title ?? "NEXA-AI Response";
      setShareDialogState({
        title: "Share response",
        markdownContent: formatResponseForShare(target, convTitle),
        fileNameBase: convTitle,
      });
    },
    [selectedConversation?.title]
  );

  const handleShareConversation = useCallback(() => {
    const convTitle = selectedConversation?.title ?? "NEXA-AI Conversation";
    setShareDialogState({
      title: "Share conversation",
      markdownContent: formatConversationForShare(convTitle, messages),
      fileNameBase: convTitle,
    });
  }, [messages, selectedConversation?.title]);

  useEffect(() => {
    if (authStatus !== "authenticated") {
      return;
    }
    const handleGlobalShortcuts = (event: globalThis.KeyboardEvent) => {
      if (event.defaultPrevented) {
        return;
      }
      if (
        (event.ctrlKey || event.metaKey) &&
        event.shiftKey &&
        event.key.toLowerCase() === "o"
      ) {
        if (!isSubmitting && streamingConvIdRef.current === null) {
          event.preventDefault();
          handleNewChat();
          setTimeout(() => composerTextareaRef.current?.focus(), 0);
        }
        return;
      }

      if (event.key === "Escape") {
        if (shareDialogState) {
          return;
        }
        const active = document.activeElement as HTMLElement | null;
        if (
          active?.closest('[role="menu"]') ||
          active?.closest('[data-testid="user-edit-form"]')
        ) {
          return;
        }
        if (streamingConvIdRef.current !== null) {
          event.preventDefault();
          handleStopGeneration();
          return;
        }
        if (replyTo) {
          event.preventDefault();
          setReplyTo(null);
        }
        return;
      }

      if (
        event.key === "/" &&
        !event.ctrlKey &&
        !event.metaKey &&
        !event.altKey &&
        !shareDialogState
      ) {
        const active = document.activeElement as HTMLElement | null;
        const tag = active?.tagName.toLowerCase();
        const isEditable =
          tag === "input" ||
          tag === "textarea" ||
          tag === "select" ||
          Boolean(active?.isContentEditable);
        if (!isEditable) {
          event.preventDefault();
          composerTextareaRef.current?.focus();
        }
      }
    };
    window.addEventListener("keydown", handleGlobalShortcuts);
    return () => window.removeEventListener("keydown", handleGlobalShortcuts);
  }, [
    authStatus,
    handleNewChat,
    handleStopGeneration,
    isSubmitting,
    replyTo,
    shareDialogState,
  ]);

  const isUnifiedMode =
    !selectedConversation ||
    selectedConversation.metadata?.unified_assistant === true;
  const isConversationEmpty = messages.length === 0 && !streamingDraft;
  const companionState = useMemo(
    () =>
      deriveChatMascotState({
        isEmptyConversation: isConversationEmpty,
        welcomeActive,
        isTyping,
        typingCursorRatio,
        streamingPhase: streamingDraft
          ? streamingDraft.stopping
            ? "stopping"
            : streamingDraft.phase
          : null,
        hasAttachedSourcesDuringTurn,
        activeToolName,
        attachingKnowledgeFile,
        hasTurnError: turnError !== null,
        transientOutcome,
      }),
    [
      isConversationEmpty,
      welcomeActive,
      isTyping,
      typingCursorRatio,
      streamingDraft,
      hasAttachedSourcesDuringTurn,
      activeToolName,
      attachingKnowledgeFile,
      turnError,
      transientOutcome,
    ]
  );
  const companionTone = COMPANION_TONE_CLASSES[companionState.tone];

  if (authStatus === "loading") {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 px-6 text-sm text-[var(--nexa-text-muted)]">
        <span className="h-6 w-6 animate-spin rounded-full border-2 border-slate-300 border-t-[var(--nexa-accent)] dark:border-slate-700" />
        <span>Restoring your session...</span>
      </div>
    );
  }

  if (authStatus === "unauthenticated") {
    return (
      <div className="flex flex-1 flex-col items-center justify-center overflow-y-auto px-4 py-8">
        <div className="mb-6 text-center">
          <h1 className="text-2xl font-bold tracking-tight text-[var(--nexa-text-heading)]">
            Conversational Workspace
          </h1>
          <p className="mt-1.5 text-sm text-[var(--nexa-text-muted)]">
            Sign in or create an account to chat with Nexa-AI.
          </p>
        </div>
        <AuthForm />
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-1 overflow-hidden">
      <ConversationSidebar
        user={user}
        conversations={conversations}
        selectedConversationId={selectedConversationId}
        streamingConversationId={streamingConversationId}
        statusFilter={statusFilter}
        loading={conversationsLoading}
        loadingMore={conversationsLoadingMore}
        hasMore={conversationsHasMore}
        error={conversationsError}
        mobileOpen={mobileSidebarOpen}
        desktopCollapsed={desktopSidebarCollapsed}
        onToggleDesktopCollapse={() =>
          setDesktopSidebarCollapsed((prev) => !prev)
        }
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
      />

      <section
        aria-label="Active conversation"
        className="flex min-w-0 flex-1 flex-col bg-[var(--nexa-canvas)]"
      >
        <ConversationHeader
          conversation={selectedConversation}
          providerModel={activeProviderModel}
          isStreaming={streamingConversationId !== null}
          unifiedMode={isUnifiedMode}
          contextPanelOpen={contextPanelOpen}
          canShare={messages.length > 0}
          desktopSidebarCollapsed={desktopSidebarCollapsed}
          onExpandDesktopSidebar={() => setDesktopSidebarCollapsed(false)}
          onToggleContextPanel={() => setContextPanelOpen((prev) => !prev)}
          onShareConversation={handleShareConversation}
          onOpenMobileSidebar={() => setMobileSidebarOpen(true)}
          onRename={handleRenameConversation}
        />

        {mutationError && (
          <div
            role="alert"
            data-testid="conversation-mutation-error"
            className="flex items-center justify-between gap-3 border-b border-rose-300 bg-rose-50 px-4 py-2.5 text-xs text-rose-800 dark:border-rose-500/35 dark:bg-rose-950/35 dark:text-rose-200 sm:px-6"
          >
            <span>{mutationError}</span>
            <button
              type="button"
              onClick={() => setMutationError(null)}
              className="shrink-0 font-semibold text-rose-700 underline-offset-2 hover:underline dark:text-rose-300"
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
          onRegeneratePrompt={(prompt) => {
            if (!isSubmitting && streamingConversationId === null) {
              void sendPrompt(prompt);
            }
          }}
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
          isArchived={selectedConversation?.status === "archived"}
          groundingEnabled={isUnifiedMode}
          toolsEnabled={isUnifiedMode}
          welcomeMascotMood={companionState.mood}
          streamingMascotMood={companionState.mood}
          typingGazeHint={companionState.gazeHint}
          highlightedMessageId={highlightedMessageId}
          onReplyMessage={handleReplyToMessage}
          onShareMessage={handleShareSingleMessage}
          onSetFeedback={handleSetMessageFeedback}
          onEditMessage={handleEditUserMessage}
          onEditAndResubmit={handleEditAndResubmit}
          onDeleteMessage={handleDeleteSingleMessage}
          onJumpToMessage={handleJumpToMessage}
        />

        {!isConversationEmpty && (
          <div
            data-testid="nexa-companion-dock"
            className="border-t border-[var(--nexa-border)] bg-[var(--nexa-header-bg)] px-4 py-1.5 backdrop-blur-sm sm:px-6"
          >
            <div className="mx-auto flex max-w-3xl items-center justify-between gap-3">
              <div className="flex min-w-0 items-center gap-2.5">
                <NexaMascot
                  size="companion"
                  mood={companionState.mood}
                  floating={companionState.mood === "idle"}
                  gazeHint={companionState.gazeHint}
                  animate={true}
                  className="shrink-0"
                />
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <span className="text-[11px] font-semibold tracking-tight text-[var(--nexa-text-secondary)]">
                    NEXA-AI
                  </span>
                  <span
                    data-testid="nexa-companion-status"
                    className={`inline-flex max-w-full items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${companionTone.badge}`}
                  >
                    <span
                      aria-hidden="true"
                      className={`h-1.5 w-1.5 shrink-0 rounded-full ${companionTone.dot}`}
                    />
                    <span className="truncate">{companionState.label}</span>
                  </span>
                </div>
              </div>
            </div>
          </div>
        )}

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
          unifiedMode={isUnifiedMode}
          legacyAgentName={selectedConversation?.agent?.name ?? null}
          replyTo={replyTo}
          onCancelReply={() => setReplyTo(null)}
          composerRef={composerTextareaRef}
          attachmentResetSeq={attachmentResetSeq}
          onTypingActivity={handleTypingActivity}
          onAttachmentBusyChange={setAttachingKnowledgeFile}
          onAttachedSource={(source) => {
            pendingSourceProposalMapRef.current.set(source.id, source.proposalId);
            const nextSources = [
              source.id,
              ...pendingAttachedSourceIdsRef.current.filter((id) => id !== source.id),
            ].slice(0, 3);
            pendingAttachedSourceIdsRef.current = nextSources;
            if (source.proposalId) {
              const nextProposals = [
                source.proposalId,
                ...pendingAttachedProposalIdsRef.current.filter(
                  (id) => id !== source.proposalId
                ),
              ].slice(0, 3);
              pendingAttachedProposalIdsRef.current = nextProposals;
            }
          }}
          onRemoveAttachedSource={(sourceId) => {
            const linkedProposalId = pendingSourceProposalMapRef.current.get(sourceId);
            pendingSourceProposalMapRef.current.delete(sourceId);
            pendingAttachedSourceIdsRef.current =
              pendingAttachedSourceIdsRef.current.filter((id) => id !== sourceId);
            if (linkedProposalId) {
              pendingAttachedProposalIdsRef.current =
                pendingAttachedProposalIdsRef.current.filter(
                  (id) => id !== linkedProposalId
                );
            }
          }}
          onClearAttachedSources={() => {
            pendingSourceProposalMapRef.current.clear();
            pendingAttachedSourceIdsRef.current = [];
            pendingAttachedProposalIdsRef.current = [];
          }}
          onUnarchive={() => {
            if (selectedConversation) {
              void handleUnarchiveConversation(selectedConversation.id);
            }
          }}
        />
      </section>

      <ShareDialog
        open={shareDialogState !== null}
        title={shareDialogState?.title ?? "Share"}
        markdownContent={shareDialogState?.markdownContent ?? ""}
        fileNameBase={shareDialogState?.fileNameBase ?? "nexa-ai-export"}
        onClose={() => setShareDialogState(null)}
      />

      <AgentContextDrawer
        open={contextPanelOpen}
        userId={user?.id ?? null}
        unifiedMode={isUnifiedMode}
        legacyAgentSummary={selectedConversation?.agent ?? null}
        messages={messages}
        onClose={() => setContextPanelOpen(false)}
        onToolActivityChange={handleToolActivityChange}
      />
    </div>
  );
}
