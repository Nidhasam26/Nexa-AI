import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  MAX_PROXY_BODY_BYTES,
  PayloadTooLargeError,
  readBoundedRequestBody,
} from "../../src/lib/proxyBody.ts";
import {
  createSingleFlightRunner,
  readCookieValue,
  readCsrfToken,
} from "../../src/lib/sessionHelpers.ts";
import {
  consumeSseReader,
  createSseBufferParser,
  parseSseFrame,
} from "../../src/lib/sseParser.ts";
import type { TurnStreamEvent } from "../../src/types/chat";

function makeStreamReader(chunks: Uint8Array[]): ReadableStreamDefaultReader<Uint8Array> {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk);
      }
      controller.close();
    },
  });
  return stream.getReader();
}

describe("SSE frame & stream parser", () => {
  it("parses complete turn.started -> delta -> heartbeat -> turn.completed sequence", async () => {
    const encoder = new TextEncoder();
    const ssePayload = [
      'event: turn.started\ndata: {"turn_id":"t1","conversation_id":"c1","user_message":{"id":"u1","conversation_id":"c1","sender_user_id":"s1","role":"user","content":"Hi","sequence_number":1,"metadata":{},"created_at":"2026-01-01T00:00:00Z","updated_at":"2026-01-01T00:00:00Z"},"provider":"mock","model":"nexa-mock-v1","request_id":"req-1"}\n\n',
      'event: message.delta\ndata: {"turn_id":"t1","conversation_id":"c1","index":0,"delta":"Hello "}\n\n',
      ": heartbeat\n\n",
      'event: message.delta\ndata: {"turn_id":"t1","conversation_id":"c1","index":1,"delta":"world!"}\n\n',
      'event: turn.completed\ndata: {"turn_id":"t1","conversation_id":"c1","user_message":{"id":"u1","conversation_id":"c1","sender_user_id":"s1","role":"user","content":"Hi","sequence_number":1,"metadata":{},"created_at":"2026-01-01T00:00:00Z","updated_at":"2026-01-01T00:00:00Z"},"assistant_message":{"id":"a1","conversation_id":"c1","sender_user_id":null,"role":"assistant","content":"Hello world!","sequence_number":2,"metadata":{"provider":"mock","model":"nexa-mock-v1"},"created_at":"2026-01-01T00:00:01Z","updated_at":"2026-01-01T00:00:01Z"},"provider":"mock","model":"nexa-mock-v1","finish_reason":"stop","usage":{"prompt_tokens":5,"completion_tokens":3,"total_tokens":8},"latency_ms":12.5,"request_id":"req-1"}\n\n',
    ].join("");

    const bytes = encoder.encode(ssePayload);
    // Slice into arbitrary small chunks to stress boundary reassembly.
    const chunks: Uint8Array[] = [];
    for (let offset = 0; offset < bytes.length; offset += 17) {
      chunks.push(bytes.subarray(offset, offset + 17));
    }

    const events: TurnStreamEvent[] = [];
    const result = await consumeSseReader(makeStreamReader(chunks), (ev) =>
      events.push(ev)
    );

    assert.equal(result.terminalEvent, "completed");
    assert.deepEqual(
      events.map((e) => e.event),
      [
        "turn.started",
        "message.delta",
        "heartbeat",
        "message.delta",
        "turn.completed",
      ]
    );
    const deltas = events
      .filter((e) => e.event === "message.delta")
      .map((e) => e.delta)
      .join("");
    assert.equal(deltas, "Hello world!");
  });

  it("reassembles multi-byte UTF-8 characters split across chunks and CRLF boundaries", async () => {
    const encoder = new TextEncoder();
    const frame =
      'event: message.delta\r\ndata: {"turn_id":"t1","conversation_id":"c1","index":0,"delta":"Rocket 🚀 & café"}\r\n\r\n';
    const raw = encoder.encode(frame);
    // Split directly inside the 4-byte rocket emoji and between \r and \n.
    const rocketIdx = raw.indexOf(0xf0);
    const crlfIdx = raw.indexOf(0x0d);
    const chunks = [
      raw.subarray(0, crlfIdx + 1),
      raw.subarray(crlfIdx + 1, rocketIdx + 2),
      raw.subarray(rocketIdx + 2),
    ];

    const events: TurnStreamEvent[] = [];
    const result = await consumeSseReader(makeStreamReader(chunks), (ev) =>
      events.push(ev)
    );

    assert.equal(result.terminalEvent, null);
    assert.equal(events.length, 1);
    assert.equal(events[0].event, "message.delta");
    if (events[0].event === "message.delta") {
      assert.equal(events[0].delta, "Rocket 🚀 & café");
    }
  });

  it("handles turn.cancelled, turn.error, and safely ignores malformed JSON or unknown events", () => {
    const events: TurnStreamEvent[] = [];
    const parser = createSseBufferParser((ev) => events.push(ev));

    parser.push("event: message.delta\ndata: {not-valid-json}\n\n");
    parser.push('event: unknown.event\ndata: {"foo":"bar"}\n\n');
    parser.push(
      'event: turn.cancelled\ndata: {"turn_id":"t2","conversation_id":"c1","user_message_id":"u2","reason":"user_cancelled","request_id":"req-2"}\n\n'
    );
    parser.push(
      'event: turn.error\ndata: {"turn_id":"t3","conversation_id":"c1","code":"inference_timeout","message":"Timed out","retryable":true,"user_message_id":"u3","details":{"provider":"gemini"},"request_id":"req-3"}\n\n'
    );
    parser.flush();

    assert.equal(events.length, 2);
    assert.equal(events[0].event, "turn.cancelled");
    assert.equal(events[1].event, "turn.error");
    if (events[1].event === "turn.error") {
      assert.equal(events[1].retryable, true);
      assert.equal(events[1].code, "inference_timeout");
      assert.equal(events[1].request_id, "req-3");
    }
  });

  it("parses multi-line data frames cleanly", () => {
    const parsed = parseSseFrame(
      'event: turn.cancelled\ndata: {"turn_id":"t9",\ndata: "conversation_id":"c9","user_message_id":"u9","reason":"server_shutdown","request_id":null}'
    );
    assert.ok(parsed);
    assert.equal(parsed.event, "turn.cancelled");
    if (parsed.event === "turn.cancelled") {
      assert.equal(parsed.reason, "server_shutdown");
    }
  });
});

describe("CSRF cookie reader & single-flight refresh runner", () => {
  it("extracts nexa_csrf_token cleanly from document cookie strings", () => {
    assert.equal(
      readCsrfToken("theme=dark; nexa_csrf_token=abc%2B123_xyz; foo=bar"),
      "abc+123_xyz"
    );
    assert.equal(readCsrfToken("other=value"), null);
    assert.equal(readCookieValue("empty", "empty="), null);
  });

  it("coalesces concurrent refresh invocations into a single in-flight promise", async () => {
    let callCount = 0;
    const singleFlight = createSingleFlightRunner(async () => {
      callCount += 1;
      await new Promise((resolve) => setTimeout(resolve, 25));
      return `token-${callCount}`;
    });

    const results = await Promise.all([
      singleFlight(),
      singleFlight(),
      singleFlight(),
      singleFlight(),
      singleFlight(),
    ]);

    assert.equal(callCount, 1);
    assert.deepEqual(results, [
      "token-1",
      "token-1",
      "token-1",
      "token-1",
      "token-1",
    ]);

    // Subsequent call after completion triggers a fresh execution.
    const nextToken = await singleFlight();
    assert.equal(callCount, 2);
    assert.equal(nextToken, "token-2");
  });

  it("resets cleanly if an in-flight refresh rejects", async () => {
    let attempt = 0;
    const singleFlight = createSingleFlightRunner(async () => {
      attempt += 1;
      if (attempt === 1) {
        throw new Error("transient failure");
      }
      return "recovered";
    });

    await assert.rejects(
      () => Promise.all([singleFlight(), singleFlight()]),
      /transient failure/
    );
    assert.equal(attempt, 1);
    assert.equal(await singleFlight(), "recovered");
    assert.equal(attempt, 2);
  });
});

describe("Next.js proxy bounded request body reader (M3)", () => {
  it("reads normal multi-chunk request bodies within the 1 MiB limit", async () => {
    const encoder = new TextEncoder();
    const part1 = encoder.encode('{"content":"hello ');
    const part2 = encoder.encode('world"}');
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(part1);
        controller.enqueue(part2);
        controller.close();
      },
    });

    const bytes = await readBoundedRequestBody(
      {
        headers: new Headers({
          "content-length": String(part1.byteLength + part2.byteLength),
        }),
        body: stream,
      },
      MAX_PROXY_BODY_BYTES
    );

    assert.ok(bytes);
    assert.equal(new TextDecoder().decode(bytes), '{"content":"hello world"}');
  });

  it("rejects oversized Content-Length immediately without reading body chunks", async () => {
    let chunksPulled = 0;
    let cancelled = false;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        chunksPulled += 1;
        controller.enqueue(new Uint8Array(64));
      },
      cancel() {
        cancelled = true;
      },
    });

    await assert.rejects(
      () =>
        readBoundedRequestBody(
          {
            headers: new Headers({
              "content-length": String(MAX_PROXY_BODY_BYTES + 1),
            }),
            body: stream,
          },
          MAX_PROXY_BODY_BYTES
        ),
      (err: unknown) =>
        err instanceof PayloadTooLargeError &&
        err.maxBytes === MAX_PROXY_BODY_BYTES
    );
    assert.equal(chunksPulled, 0);
    assert.equal(cancelled, true);
  });

  it("rejects oversized chunked/streamed bodies without Content-Length and stops reading early", async () => {
    const maxBytes = 1024;
    let chunksPulled = 0;
    let cancelled = false;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        chunksPulled += 1;
        // Stream 10 chunks of 512 bytes (5 KiB total) if not aborted early.
        if (chunksPulled <= 10) {
          controller.enqueue(new Uint8Array(512));
        } else {
          controller.close();
        }
      },
      cancel() {
        cancelled = true;
      },
    });

    await assert.rejects(
      () =>
        readBoundedRequestBody(
          {
            headers: new Headers(),
            body: stream,
          },
          maxBytes
        ),
      (err: unknown) =>
        err instanceof PayloadTooLargeError && err.maxBytes === maxBytes
    );
    // Must stop on the 3rd chunk (1536 > 1024) rather than buffering all 10 chunks.
    assert.ok(chunksPulled <= 4, `expected early abort, got ${chunksPulled} pulls`);
    assert.equal(cancelled, true);
  });
});
