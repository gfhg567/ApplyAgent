import type { StreamStatus } from '../../shared/protocol';

const STATUS_META: Record<StreamStatus, { label: string; dot: string }> = {
  connecting: { label: '连接中', dot: 'busy' },
  connected: { label: '实时同步中', dot: 'ok' },
  reconnecting: { label: '重连中', dot: 'busy' },
  closed: { label: '已断开', dot: '' },
  error: { label: '连接异常', dot: 'err' },
};

export function StreamStatusPill({
  status,
  reconnects = 0,
}: {
  status: StreamStatus;
  reconnects?: number;
}) {
  const meta = STATUS_META[status] ?? STATUS_META.closed;
  return (
    <span className="ag-stream-pill">
      <span className={`ag-dot ${meta.dot}`} />
      {meta.label}
      {reconnects > 0 && status !== 'connected' ? ` · 重连 ${reconnects} 次` : ''}
    </span>
  );
}
