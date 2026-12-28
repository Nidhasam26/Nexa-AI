import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { describe, it } from "node:test";
import vm from "node:vm";
import ts from "typescript";

const require = createRequire(import.meta.url);

function loadTsModule(relPath: string) {
  const fullPath = path.resolve(process.cwd(), relPath);
  const source = fs.readFileSync(fullPath, "utf8");
  const transpiled = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} as Record<string, unknown> };
  const fn = new vm.Script(
    `(function(exports, require, module, __filename, __dirname) { ${transpiled.outputText} \n})`,
    { filename: fullPath }
  ).runInThisContext();
  fn(mod.exports, require, mod, fullPath, path.dirname(fullPath));
  return mod.exports;
}

const mascotState = loadTsModule("src/lib/mascotState.ts") as {
  normalizeTypingGazeHint: (ratio: number | undefined) => number;
  classifyToolMascotMood: (
    toolName: string
  ) => "retrieving" | "reasoning" | "thinking";
  deriveChatMascotState: (input: {
    isEmptyConversation: boolean;
    welcomeActive: boolean;
    isTyping: boolean;
    typingCursorRatio?: number;
    streamingPhase: "connecting" | "orchestrating" | "generating" | "stopping" | null;
    hasAttachedSourcesDuringTurn?: boolean;
    activeToolName?: string | null;
    attachingKnowledgeFile?: boolean;
    hasTurnError: boolean;
    transientOutcome: "success" | "cancelled" | null;
  }) => {
    mood: string;
    label: string;
    tone: string;
    gazeHint: number;
  };
};

describe("NEXA-AI Living Robot Mascot State Derivation", () => {
  it("normalizes typing cursor ratio strictly within [-1, 1]", () => {
    assert.equal(mascotState.normalizeTypingGazeHint(undefined), 0);
    assert.equal(mascotState.normalizeTypingGazeHint(Number.NaN), 0);
    assert.equal(mascotState.normalizeTypingGazeHint(Number.POSITIVE_INFINITY), 0);
    assert.equal(mascotState.normalizeTypingGazeHint(Number.NEGATIVE_INFINITY), 0);
    assert.equal(mascotState.normalizeTypingGazeHint(-0.5), -1);
    assert.equal(mascotState.normalizeTypingGazeHint(0), -1);
    assert.equal(mascotState.normalizeTypingGazeHint(0.5), 0);
    assert.equal(mascotState.normalizeTypingGazeHint(1), 1);
    assert.equal(mascotState.normalizeTypingGazeHint(3), 1);
  });

  it("maps controlled tool names accurately without fabricating reasoning or retrieval", () => {
    assert.equal(
      mascotState.classifyToolMascotMood("knowledge.retrieve_documents"),
      "retrieving"
    );
    assert.equal(
      mascotState.classifyToolMascotMood("knowledge.search_entities"),
      "retrieving"
    );
    assert.equal(
      mascotState.classifyToolMascotMood("knowledge.lookup_record"),
      "retrieving"
    );
    assert.equal(
      mascotState.classifyToolMascotMood("knowledge.run_inference"),
      "reasoning"
    );
    assert.equal(
      mascotState.classifyToolMascotMood("math.evaluate_expression"),
      "thinking"
    );
  });

  it("derives welcome and idle states cleanly for empty vs settled workspace", () => {
    const welcome = mascotState.deriveChatMascotState({
      isEmptyConversation: true,
      welcomeActive: true,
      isTyping: false,
      streamingPhase: null,
      hasTurnError: false,
      transientOutcome: null,
    });
    assert.equal(welcome.mood, "welcome");

    const idle = mascotState.deriveChatMascotState({
      isEmptyConversation: true,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: null,
      hasTurnError: false,
      transientOutcome: null,
    });
    assert.equal(idle.mood, "idle");
  });

  it("follows typing activity and overrides welcome greeting while typing", () => {
    const typing = mascotState.deriveChatMascotState({
      isEmptyConversation: true,
      welcomeActive: true,
      isTyping: true,
      typingCursorRatio: 0.75,
      streamingPhase: null,
      hasTurnError: false,
      transientOutcome: null,
    });
    assert.equal(typing.mood, "typing");
    assert.equal(typing.gazeHint, 0.5);
  });

  it("distinguishes thinking, attached retrieval, generating, stopping, error, and outcome states", () => {
    const orchestrating = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: "orchestrating",
      hasAttachedSourcesDuringTurn: false,
      hasTurnError: false,
      transientOutcome: null,
    });
    assert.equal(orchestrating.mood, "thinking");

    const orchestratingWithAttachment = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: "orchestrating",
      hasAttachedSourcesDuringTurn: true,
      hasTurnError: false,
      transientOutcome: null,
    });
    assert.equal(orchestratingWithAttachment.mood, "retrieving");

    const generating = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: "generating",
      hasTurnError: false,
      transientOutcome: null,
    });
    assert.equal(generating.mood, "generating");

    const stopping = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: "stopping",
      hasTurnError: false,
      transientOutcome: null,
    });
    assert.equal(stopping.mood, "cancelled");

    const success = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: null,
      hasTurnError: false,
      transientOutcome: "success",
    });
    assert.equal(success.mood, "success");

    const cancelled = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: null,
      hasTurnError: false,
      transientOutcome: "cancelled",
    });
    assert.equal(cancelled.mood, "cancelled");

    const errorState = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: null,
      hasTurnError: true,
      transientOutcome: "success",
    });
    assert.equal(errorState.mood, "error");
  });

  it("activates retrieving and reasoning accurately during drawer tool execution and file indexing", () => {
    const retrieving = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: null,
      activeToolName: "knowledge.retrieve_documents",
      hasTurnError: false,
      transientOutcome: null,
    });
    assert.equal(retrieving.mood, "retrieving");

    const reasoning = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: null,
      activeToolName: "knowledge.run_inference",
      hasTurnError: false,
      transientOutcome: null,
    });
    assert.equal(reasoning.mood, "reasoning");

    const indexing = mascotState.deriveChatMascotState({
      isEmptyConversation: true,
      welcomeActive: false,
      isTyping: false,
      streamingPhase: null,
      attachingKnowledgeFile: true,
      hasTurnError: false,
      transientOutcome: null,
    });
    assert.equal(indexing.mood, "retrieving");
  });

  it("enforces deterministic priority across overlapping streaming, tool, error, and typing flags", () => {
    const streamWinsOverToolAndError = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: true,
      isTyping: true,
      streamingPhase: "generating",
      activeToolName: "knowledge.run_inference",
      attachingKnowledgeFile: true,
      hasTurnError: true,
      transientOutcome: "cancelled",
    });
    assert.equal(streamWinsOverToolAndError.mood, "generating");

    const toolWinsOverErrorAndTyping = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: true,
      streamingPhase: null,
      activeToolName: "knowledge.run_inference",
      attachingKnowledgeFile: false,
      hasTurnError: true,
      transientOutcome: "success",
    });
    assert.equal(toolWinsOverErrorAndTyping.mood, "reasoning");

    const errorWinsOverTypingAndOutcome = mascotState.deriveChatMascotState({
      isEmptyConversation: false,
      welcomeActive: false,
      isTyping: true,
      streamingPhase: null,
      activeToolName: null,
      attachingKnowledgeFile: false,
      hasTurnError: true,
      transientOutcome: "success",
    });
    assert.equal(errorWinsOverTypingAndOutcome.mood, "error");
  });
});
