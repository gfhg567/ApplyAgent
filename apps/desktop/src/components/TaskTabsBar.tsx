import { useMemo } from 'react';
import {
  jobHeadline,
  useHealth,
  useJobsMap,
  useTasksOverview,
} from '../api/hooks';
import { useFocusTask } from '../state/focusTask';
import { navigate, useAppRoute } from '../state/route';
import { StateTag } from './StateTag';

const TRACKED_STATES = new Set([
  'queued',
  'running',
  'waiting_human',
  'paused',
  'review',
  'submitting',
  'verifying',
]);

/**
 * Multi-task switch bar: every active / attention task stays one click away while
 * concurrent tasks run in separate tabs of the shared visible browser window.
 */
export function TaskTabsBar() {
  const route = useAppRoute();
  const { focusTaskId, setFocusTaskId } = useFocusTask();
  const overview = useTasksOverview();
  const jobsMap = useJobsMap();
  const health = useHealth();

  const tracked = useMemo(
    () => (overview.data?.items ?? []).filter((task) => TRACKED_STATES.has(task.state)).slice(0, 8),
    [overview.data],
  );

  if (tracked.length === 0) return null;

  const activeTaskId =
    route.page === 'tasks' ? route.taskId : route.page === 'human' ? focusTaskId : null;
  const healthData = health.data;
  const maxConcurrent = healthData?.max_concurrent_tasks ?? 0;
  const activeCount = healthData?.active_task_count ?? 0;
  const pendingCount = healthData?.pending_task_count ?? 0;

  return (
    <div className="ag-task-tabs" data-testid="task-tabs-bar">
      <div className="ag-task-tabs-list" role="tablist" aria-label="进行中的任务">
        {tracked.map((task) => {
          const headline = jobHeadline(jobsMap.get(task.job_ref), task.job_ref);
          const selected = activeTaskId === task.task_id;
          return (
            <button
              key={task.task_id}
              type="button"
              role="tab"
              aria-selected={selected}
              className={`ag-task-tab${selected ? ' selected' : ''}`}
              title={`${headline.company} · ${headline.title} · ${task.task_id}`}
              onClick={() => {
                setFocusTaskId(task.task_id);
                navigate(`tasks/${task.task_id}`);
              }}
            >
              <span className="ag-task-tab-title">{headline.title}</span>
              <StateTag state={task.state} />
              {task.waiting_for_slot ? (
                <span className="ag-task-tab-flag">排队中</span>
              ) : null}
              {task.state === 'waiting_human' ? (
                <span className="ag-task-tab-flag alert">需你处理</span>
              ) : null}
            </button>
          );
        })}
      </div>
      {maxConcurrent > 0 ? (
        <span
          className="ag-task-tabs-meta"
          title="当前同时执行的任务数 / 最大并发任务数"
        >
          {pendingCount > 0
            ? `同时执行 ${activeCount}/${maxConcurrent} · 排队 ${pendingCount}`
            : `同时执行 ${activeCount}/${maxConcurrent}`}
        </span>
      ) : null}
    </div>
  );
}
