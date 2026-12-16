/** Incremental Server-Sent Events parser (pure, shared by main-process stream manager + tests). */

export interface ParsedSseFrame {
  id: number;
  event: string;
  data: unknown;
}

export interface SseParseResult {
  frames: ParsedSseFrame[];
  rest: string;
}

function parseBlock(block: string): ParsedSseFrame | null {
  let id: number | null = null;
  let event = 'message';
  const dataLines: string[] = [];

  for (const rawLine of block.split('\n')) {
    if (rawLine === '' || rawLine.startsWith(':')) {
      // Empty line or heartbeat comment (`: heartbeat`)
      continue;
    }
    const colon = rawLine.indexOf(':');
    const field = colon === -1 ? rawLine : rawLine.slice(0, colon);
    let value = colon === -1 ? '' : rawLine.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);

    if (field === 'id') {
      if (!/^\d+$/.test(value)) return null;
      id = Number(value);
    } else if (field === 'event') {
      event = value;
    } else if (field === 'data') {
      dataLines.push(value);
    }
  }

  if (id === null || dataLines.length === 0) return null;
  try {
    const data: unknown = JSON.parse(dataLines.join('\n'));
    return { id, event, data };
  } catch {
    return null;
  }
}

/**
 * Consume a decoded text chunk plus buffered remainder and return complete frames.
 * The returned `rest` must be passed into the next call.
 */
export function parseSseChunk(previousRest: string, chunk: string): SseParseResult {
  const buffer = (previousRest + chunk).replace(/\r\n/g, '\n');
  const parts = buffer.split('\n\n');
  const rest = parts.pop() ?? '';
  const frames: ParsedSseFrame[] = [];
  for (const part of parts) {
    const frame = parseBlock(part);
    if (frame) frames.push(frame);
  }
  return { frames, rest };
}
