import test from "node:test";
import assert from "node:assert/strict";

import {
  buildReplyReference,
  extractMessageEdited,
  extractMessageFeedback,
  extractReplyTo,
  formatConversationForShare,
  formatResponseForShare,
  stripMarkdownForSpeech,
} from "../../src/lib/messageActions.ts";
import type { Message } from "../../src/types/chat.ts";

function makeMessage(overrides: Partial<Message> = {}): Message {
  return {
    id: "msg-1",
    conversation_id: "conv-1",
    sender_user_id: null,
    role: "assistant",
    content: "Hello **world**\n\n```ts\nconst x = 1;\n```\n\nSee [docs](https://example.com).",
    sequence_number: 1,
    metadata: {},
    created_at: "2026-12-28T10:00:00Z",
    updated_at: "2026-12-28T10:00:00Z",
    ...overrides,
  };
}

test("extractReplyTo parses valid reply_to metadata and rejects invalid objects", () => {
  const withReply = makeMessage({
    role: "user",
    metadata: {
      reply_to: {
        message_id: "msg-42",
        role: "assistant",
        excerpt: "Eligibility requires 75% attendance.",
      },
    },
  });
  const parsed = extractReplyTo(withReply);
  assert.deepEqual(parsed, {
    message_id: "msg-42",
    role: "assistant",
    excerpt: "Eligibility requires 75% attendance.",
  });

  const malformed = makeMessage({
    metadata: {
      reply_to: { message_id: "x", role: "invalid", excerpt: "hi" },
    },
  });
  assert.equal(extractReplyTo(malformed), null);
});

test("extractMessageFeedback parses like/dislike ratings cleanly", () => {
  const liked = makeMessage({
    metadata: {
      feedback: {
        rating: "like",
        reason: "Clear explanation",
        updated_at: "2026-12-28T10:05:00Z",
      },
    },
  });
  assert.deepEqual(extractMessageFeedback(liked), {
    rating: "like",
    reason: "Clear explanation",
    updated_at: "2026-12-28T10:05:00Z",
  });

  const bad = makeMessage({
    metadata: { feedback: { rating: "unknown" } },
  });
  assert.equal(extractMessageFeedback(bad), null);
});

test("extractMessageEdited reads edited boolean and timestamp", () => {
  const edited = makeMessage({
    role: "user",
    metadata: { edited: true, edited_at: "2026-12-28T10:06:00Z" },
  });
  assert.deepEqual(extractMessageEdited(edited), {
    edited: true,
    editedAt: "2026-12-28T10:06:00Z",
  });
  assert.deepEqual(extractMessageEdited(makeMessage()), {
    edited: false,
    editedAt: null,
  });
});

test("buildReplyReference truncates cleanly and handles whitespace", () => {
  const ref = buildReplyReference(
    makeMessage({
      id: "msg-99",
      role: "assistant",
      content: "  Line one\n\n  Line two  ",
    }),
    50
  );
  assert.equal(ref.message_id, "msg-99");
  assert.equal(ref.role, "assistant");
  assert.equal(ref.excerpt, "Line one Line two");
});

test("formatResponseForShare and formatConversationForShare produce clean markdown", () => {
  const m1 = makeMessage({ role: "user", content: "What is the policy?" });
  const m2 = makeMessage({
    role: "assistant",
    content: "Minimum attendance is 75%.",
  });
  const single = formatResponseForShare(m2, "Attendance Policy");
  assert.match(single, /# Attendance Policy/);
  assert.match(single, /\*\*NEXA-AI:\*\*/);
  assert.match(single, /Minimum attendance is 75%\./);

  const thread = formatConversationForShare("Attendance Policy", [m1, m2]);
  assert.match(thread, /### You/);
  assert.match(thread, /### NEXA-AI/);
});

test("stripMarkdownForSpeech removes markdown syntax and summarizes code blocks", () => {
  const msg = makeMessage();
  const spoken = stripMarkdownForSpeech(msg.content);
  assert.equal(spoken, "Hello world code snippet omitted See docs.");
});
