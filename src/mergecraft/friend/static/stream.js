/**
 * The server-sent-events parser behind the dry-run output. Pure data in, pure
 * data out: `createParser()` returns `push(chunkText) -> events[]`, holding a
 * partial line until the next chunk completes it.
 *
 * The stream is read with `fetch` and a stream reader, never `EventSource`, so
 * the session token travels in the request header and never in a URL.
 */

function parseBlock(block, events) {
  for (const line of block.split("\n")) {
    if (!line.startsWith("data:")) {
      continue;
    }
    const payload = line.slice("data:".length).trim();
    try {
      events.push(JSON.parse(payload));
    } catch {
      events.push({ error: "the stream sent an event that is not JSON" });
    }
  }
}

export function createParser() {
  let buffer = "";
  return {
    push(chunk) {
      buffer = `${buffer}${typeof chunk === "string" ? chunk : ""}`.replaceAll("\r\n", "\n");
      const events = [];
      let boundary = buffer.indexOf("\n\n");
      while (boundary !== -1) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + "\n\n".length);
        parseBlock(block, events);
        boundary = buffer.indexOf("\n\n");
      }
      return events;
    },
  };
}
