import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { extractAutonomousAcquisition } from "../../src/lib/groundingMetadata.ts";
import type { Message } from "../../src/types/chat";

function makeAssistant(metadata: Record<string, unknown>): Message {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    conversation_id: "00000000-0000-0000-0000-000000000010",
    sender_user_id: null,
    role: "assistant",
    content: "Acquisition summary.",
    sequence_number: 2,
    metadata,
    created_at: "2026-12-26T10:00:00Z",
    updated_at: "2026-12-26T10:00:00Z",
  };
}

describe("Autonomous knowledge acquisition metadata parser", () => {
  it("extracts full autonomous acquisition summary cleanly", () => {
    const msg = makeAssistant({
      provider: "mock",
      model: "nexa-mock-v1",
      autonomous_acquisition: {
        intent: "attached_document_review",
        proposal_id: "11111111-1111-1111-1111-111111111111",
        version: 1,
        source_id: "22222222-2222-2222-2222-222222222222",
        title: "College Attendance Policy",
        original_format: "docx",
        lifecycle_stage: "conflict_detected",
        deduplicated: false,
        action_required: true,
        counts: {
          facts_extracted: 2,
          facts_persisted: 0,
          rules_identified: 2,
          rules_activated: 0,
          conflicts: 1,
          ambiguities: 0,
          segments: 1,
        },
        epistemic_summary: { extracted: 2, conflicting: 1 },
        fact_summaries: ["attendance-policy --[min-attendance-requirement]--> 85 (conflicting)"],
        rule_summaries: ["Attendance Examination Eligible (conflicting)"],
        conflict_summaries: ["Existing threshold is 75, new is 85"],
        injection_warnings: ["Quarantined directive-like text"],
        archived_facts: ["Zorvan -> Attendance: 68 [33333333-3333-3333-3333-333333333333]"],
        summary_text: "Detected 1 conflict(s).",
      },
    });

    const parsed = extractAutonomousAcquisition(msg);
    assert.ok(parsed);
    assert.equal(parsed.title, "College Attendance Policy");
    assert.equal(parsed.originalFormat, "docx");
    assert.equal(parsed.lifecycleStage, "conflict_detected");
    assert.equal(parsed.actionRequired, true);
    assert.equal(parsed.counts.conflicts, 1);
    assert.equal(parsed.conflictSummaries.length, 1);
    assert.equal(parsed.injectionWarnings.length, 1);
    assert.equal(parsed.archivedFacts?.length, 1);
  });

  it("ignores user messages and malformed autonomous_acquisition metadata", () => {
    const userMsg: Message = {
      ...makeAssistant({ autonomous_acquisition: { title: "Bad" } }),
      role: "user",
    };
    assert.equal(extractAutonomousAcquisition(userMsg), null);
    assert.equal(extractAutonomousAcquisition(makeAssistant({})), null);
  });
});
