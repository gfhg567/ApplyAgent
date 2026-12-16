import { Tag } from 'antd';
import type { TaskState } from '../../shared/protocol';
import { TASK_STATE_META } from '../utils/format';

export function StateTag({ state }: { state: TaskState | string }) {
  const meta = TASK_STATE_META[state as TaskState];
  return (
    <Tag
      color={meta?.color}
      bordered={false}
      style={{ marginInlineEnd: 0, fontWeight: 500, lineHeight: '20px' }}
    >
      {meta?.label ?? state}
    </Tag>
  );
}
