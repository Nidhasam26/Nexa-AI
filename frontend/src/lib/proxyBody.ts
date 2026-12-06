export const MAX_PROXY_BODY_BYTES = 1_048_576; // 1 MiB (matches backend default)

export class PayloadTooLargeError extends Error {
  readonly maxBytes: number;

  constructor(maxBytes: number = MAX_PROXY_BODY_BYTES) {
    super(
      `Request body exceeds the maximum allowed size of ${maxBytes} bytes.`
    );
    this.name = "PayloadTooLargeError";
    this.maxBytes = maxBytes;
  }
}

/**
 * Read a request body with strict upper-bound enforcement on both declared
 * Content-Length and actual streamed/chunked bytes to prevent unbounded
 * memory buffering inside the Next.js proxy.
 */
export interface BoundedBodyRequestLike {
  headers: Pick<Headers, "get">;
  body: ReadableStream<Uint8Array> | null;
}

export async function readBoundedRequestBody(
  request: BoundedBodyRequestLike,
  maxBytes: number = MAX_PROXY_BODY_BYTES
): Promise<Uint8Array | undefined> {
  const rawContentLength = request.headers.get("content-length");
  if (rawContentLength !== null) {
    const trimmed = rawContentLength.trim();
    if (/^\d+$/.test(trimmed)) {
      const declaredLength = Number(trimmed);
      if (declaredLength > maxBytes) {
        if (request.body) {
          try {
            await request.body.cancel();
          } catch {
            // Ignore stream cancellation errors.
          }
        }
        throw new PayloadTooLargeError(maxBytes);
      }
    }
  }

  if (!request.body) {
    return undefined;
  }

  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let totalBytes = 0;

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        break;
      }
      if (!value || value.byteLength === 0) {
        continue;
      }
      totalBytes += value.byteLength;
      if (totalBytes > maxBytes) {
        try {
          await reader.cancel();
        } catch {
          // Ignore stream cancellation errors.
        }
        throw new PayloadTooLargeError(maxBytes);
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }

  if (totalBytes === 0) {
    return undefined;
  }
  if (chunks.length === 1) {
    return chunks[0];
  }

  const combined = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return combined;
}
