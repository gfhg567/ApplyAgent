// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { parseSseChunk } from '../shared/sse';
import { selectNewTaskFrames } from '../electron/streamManager';

function frameText(id: number, event = 'task.state_changed', taskId = 'task-1'): string {
  return (
    `id: ${id}\n` +
    `event: ${event}\n` +
    `data: ${JSON.stringify({
      task_id: taskId,
      revision: id,
      timestamp: '2026-12-16T10:00:00+00:00',
      payload: { from_state: 'queued', to_state: 'running' },
    })}\n\n`
  );
}

describe('parseSseChunk', () => {
  it('parses complete frames, strips heartbeat comments, and keeps partial tails', () => {
    const first = parseSseChunk('', `: heartbeat\n\n${frameText(1)}id: 2\nevent: task.crea`);
    expect(first.frames).toHaveLength(1);
    expect(first.frames[0]).toMatchObject({ id: 1, event: 'task.state_changed' });
    expect(first.rest).toContain('id: 2');
    const second = parseSseChunk(first.rest, `ted\ndata: ${JSON.stringify({ task_id: 'task-1', revision: 0, timestamp: 't', payload: {} })}\n\n`);
    expect(second.frames).toHaveLength(1);
    expect(second.frames[0]).toMatchObject({ id: 2, event: 'task.created' });
    expect(second.rest).toBe('');
  });

  it('handles CRLF framing and split multibyte data across chunks', () => {
    const raw = frameText(5).replace(/\n/g, '\r\n');
    const cut = Math.floor(raw.length / 2);
    const a = parseSseChunk('', raw.slice(0, cut));
    const b = parseSseChunk(a.rest, raw.slice(cut));
    expect(a.frames.length + b.frames.length).toBe(1);
    expect(b.frames[0]?.id).toBe(5);
  });

  it('drops malformed frames with non-numeric ids or invalid JSON', () => {
    const badId = 'id: nope\nevent: x\ndata: {}\n\n';
    const badJson = 'id: 3\nevent: x\ndata: not-json\n\n';
    const parsed = parseSseChunk('', badId + badJson);
    expect(parsed.frames).toHaveLength(0);
  });
});

describe('selectNewTaskFrames', () => {
  it('drops events at or below the cursor (Last-Event-ID replay dedup) and malformed payloads', () => {
    const frames = [
      { id: 1, event: 'task.created', data: { task_id: 'task-1', revision: 0, timestamp: 't', payload: {} } },
      { id: 2, event: 'task.state_changed', data: { task_id: 'task-1', revision: 1, timestamp: 't', payload: {} } },
      { id: 3, event: 'broken', data: { task_id: 'task-1', revision: 'x' } },
      { id: 4, event: 'human.requested', data: { task_id: 'task-1', revision: 2, timestamp: 't', payload: { field_key: 'x' } } },
    ];
    const selected = selectNewTaskFrames(frames, 2);
    expect(selected.frames.map((f) => f.id)).toEqual([4]);
    expect(selected.lastEventId).toBe(4);
  });
});
