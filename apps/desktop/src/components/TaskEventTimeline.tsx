import { useEffect, useRef } from 'react';
import type { TaskEventFrame } from '../../shared/protocol';
import {
  describeEvent,
  eventLabel,
  eventTone,
  formatClock,
  formatDateTime,
} from '../utils/format';

export function TaskEventTimeline({
  events,
  compact = false,
  autoScroll = false,
  emptyText = '暂无事件',
}: {
  events: TaskEventFrame[];
  compact?: boolean;
  autoScroll?: boolean;
  emptyText?: string;
}) {
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (autoScroll) {
      bottomRef.current?.scrollIntoView({ block: 'end' });
    }
  }, [events.length, autoScroll]);

  if (events.length === 0) {
    return <div className="ag-empty-inline">{emptyText}</div>;
  }

  return (
    <div className={`ag-timeline${compact ? ' compact' : ''}`}>
      {events.map((frame) => {
        const tone = eventTone(frame.event);
        return (
          <div className="ag-event" key={frame.id} data-event-id={frame.id}>
            <div className="ag-event-time" title={formatDateTime(frame.data.timestamp)}>
              {formatClock(frame.data.timestamp)}
            </div>
            <div className="ag-event-rail">
              <span className={`ag-event-dot ${tone}`} />
            </div>
            <div className="ag-event-body">
              <div className="ag-event-head">
                <span className="ag-event-type">{eventLabel(frame.event)}</span>
                <span className="ag-event-rev">
                  #{frame.id} · r{frame.data.revision}
                </span>
              </div>
              <div className="ag-event-summary">{describeEvent(frame)}</div>
              {!compact ? (
                <details className="ag-event-raw">
                  <summary>查看脱敏载荷</summary>
                  <pre>{JSON.stringify({ event: frame.event, ...frame.data }, null, 2)}</pre>
                </details>
              ) : null}
            </div>
          </div>
        );
      })}
      <div ref={bottomRef} />
    </div>
  );
}
