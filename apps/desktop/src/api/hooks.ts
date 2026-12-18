import { useEffect, useMemo } from 'react';
import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from '@tanstack/react-query';
import type { Job } from '../../shared/protocol';
import { call, getBridge } from './bridge';
import type { TaskControlAction } from './taskActions';
import { performTaskAction } from './taskActions';
import {
  restartTaskStream,
  useTaskStream,
  type TaskStreamSnapshot,
} from '../state/taskStreamStore';

export const queryKeys = {
  env: ['env'] as const,
  health: ['health'] as const,
  jobs: ['jobs', 'recent-100'] as const,
  resumes: ['resumes'] as const,
  profileFields: ['profile-fields'] as const,
  profileAttachments: ['profile-attachments'] as const,
  applications: ['applications', 'recent-100'] as const,
  memoriesOverview: ['memories', 'overview-100'] as const,
  tasksOverview: ['tasks', 'overview-100'] as const,
  humanInbox: ['human-inbox'] as const,
  llmSettings: ['llm-settings'] as const,
  authorizedSites: ['authorized-sites'] as const,
  tasksList: (state: string, cursor: string | null) =>
    ['tasks', 'list', state || 'all', cursor ?? 'first'] as const,
  applicationLists: ['application-lists', 'list'] as const,
  applicationList: (listId: string | null) =>
    ['application-lists', 'detail', listId] as const,
};

export function useEnvironment() {
  return useQuery({
    queryKey: queryKeys.env,
    queryFn: () => getBridge().getEnvironment(),
    staleTime: Infinity,
  });
}

export function useHealth() {
  return useQuery({
    queryKey: queryKeys.health,
    queryFn: () => call((b) => b.health()),
    refetchInterval: 8000,
  });
}

export function useLlmSettings(enabled = true) {
  return useQuery({
    queryKey: queryKeys.llmSettings,
    queryFn: () => call((b) => b.getLlmSettings()),
    enabled,
    staleTime: 5000,
  });
}

export function useAuthorizedSites(enabled = true) {
  return useQuery({
    queryKey: queryKeys.authorizedSites,
    queryFn: () => call((b) => b.getAuthorizedSites()),
    enabled,
  });
}

export function useTasksOverview() {
  return useQuery({
    queryKey: queryKeys.tasksOverview,
    queryFn: () => call((b) => b.listTasks({ limit: 100 })),
    refetchInterval: 5000,
  });
}

export function useTasksList(state: string, cursor: string | null) {
  return useQuery({
    queryKey: queryKeys.tasksList(state, cursor),
    queryFn: () =>
      call((b) =>
        b.listTasks({
          state: state || undefined,
          cursor: cursor ?? undefined,
          limit: 20,
        }),
      ),
    placeholderData: keepPreviousData,
    refetchInterval: 4000,
  });
}

export function useHumanInbox() {
  return useQuery({
    queryKey: queryKeys.humanInbox,
    queryFn: () => call((b) => b.getHumanInbox()),
    refetchInterval: 4000,
  });
}

export function useTask(taskId: string | null) {
  return useQuery({
    queryKey: ['task', taskId] as const,
    queryFn: () => call((b) => b.getTask(taskId as string)),
    enabled: Boolean(taskId),
  });
}

export function useTaskRequests(taskId: string | null, status: 'pending' | 'resolved' | 'all' = 'all') {
  return useQuery({
    queryKey: ['task-requests', taskId, status] as const,
    queryFn: () => call((b) => b.listTaskRequests(taskId as string, status)),
    enabled: Boolean(taskId),
  });
}

export function useTaskChat(taskId: string | null) {
  return useQuery({
    queryKey: ['task-chat', taskId] as const,
    queryFn: () => call((b) => b.getTaskChat(taskId as string)),
    enabled: Boolean(taskId),
    refetchInterval: 4000,
  });
}

export function useTaskReview(taskId: string | null, enabled: boolean) {
  return useQuery({
    queryKey: ['task-review', taskId] as const,
    queryFn: () => call((b) => b.getTaskReview(taskId as string)),
    enabled: Boolean(taskId) && enabled,
  });
}

export function useJobs() {
  return useQuery({
    queryKey: queryKeys.jobs,
    queryFn: () => call((b) => b.listJobs({ limit: 100 })),
    staleTime: 5000,
  });
}

export function useJobsMap(): Map<string, Job> {
  const jobs = useJobs();
  return useMemo(() => {
    const map = new Map<string, Job>();
    for (const job of jobs.data?.items ?? []) {
      map.set(job.id, job);
    }
    return map;
  }, [jobs.data]);
}

export function useResumes() {
  return useQuery({
    queryKey: queryKeys.resumes,
    queryFn: () => call((b) => b.listResumes(100)),
  });
}

export function useProfileFields() {
  return useQuery({
    queryKey: queryKeys.profileFields,
    queryFn: () => call((b) => b.listProfileFields()),
  });
}

export function useProfileAttachments() {
  return useQuery({
    queryKey: queryKeys.profileAttachments,
    queryFn: () => call((b) => b.listProfileAttachments()),
  });
}

export function useApplications() {
  return useQuery({
    queryKey: queryKeys.applications,
    queryFn: () => call((b) => b.listApplications({ limit: 100 })),
  });
}

export function useMemoriesOverview() {
  return useQuery({
    queryKey: queryKeys.memoriesOverview,
    queryFn: () => call((b) => b.listMemories({ limit: 100 })),
  });
}

export function useControlTaskMutation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (vars: { taskId: string; action: TaskControlAction; expectedRevision: number }) =>
      performTaskAction(getBridge(), vars.action, vars.taskId, vars.expectedRevision),
    onSuccess: (result, vars) => {
      if (result.ok) {
        restartTaskStream(vars.taskId);
      }
      void qc.invalidateQueries({ queryKey: ['task', vars.taskId] });
      void qc.invalidateQueries({ queryKey: ['task-requests', vars.taskId] });
      void qc.invalidateQueries({ queryKey: ['task-review', vars.taskId] });
      void qc.invalidateQueries({ queryKey: ['tasks'] });
      void qc.invalidateQueries({ queryKey: ['human-inbox'] });
      void qc.invalidateQueries({ queryKey: ['applications'] });
    },
  });
}

/**
 * Subscribes to the shared task stream and invalidates related queries whenever new
 * events arrive, so every view reflects backend state transitions in near real time.
 */
export function useTaskStreamAutoRefresh(taskId: string | null): TaskStreamSnapshot {
  const stream = useTaskStream(taskId);
  const qc = useQueryClient();
  useEffect(() => {
    if (!taskId || stream.lastEventId <= 0) return;
    const timer = window.setTimeout(() => {
      void qc.invalidateQueries({ queryKey: ['task', taskId] });
      void qc.invalidateQueries({ queryKey: ['task-requests', taskId] });
      void qc.invalidateQueries({ queryKey: ['task-review', taskId] });
      void qc.invalidateQueries({ queryKey: ['tasks'] });
      void qc.invalidateQueries({ queryKey: ['human-inbox'] });
      void qc.invalidateQueries({ queryKey: ['applications'] });
    }, 120);
    return () => window.clearTimeout(timer);
  }, [taskId, stream.lastEventId, qc]);
  return stream;
}

export function jobHeadline(job: Job | undefined, fallback: string): { title: string; company: string } {
  if (!job) return { title: fallback, company: '未知企业' };
  return { title: job.title, company: job.company_name };
}

// --- Gate C query hooks & invalidation helpers ---

export function useCompaniesList(params: {
  q?: string;
  category?: string;
  industry?: string;
  validity_status?: string;
  limit?: number;
  cursor?: string | null;
}) {
  return useQuery({
    queryKey: ['companies', 'list', params] as const,
    queryFn: () => call((b) => b.listCompanies(params)),
    placeholderData: keepPreviousData,
  });
}

export function useJobsList(params: { company_id?: string; limit?: number; cursor?: string | null }) {
  return useQuery({
    queryKey: ['jobs', 'list', params] as const,
    queryFn: () => call((b) => b.listJobs(params)),
    placeholderData: keepPreviousData,
  });
}

export function useResumeDetail(resumeId: string | null) {
  return useQuery({
    queryKey: ['resume', resumeId] as const,
    queryFn: () => call((b) => b.getResume(resumeId as string)),
    enabled: Boolean(resumeId),
  });
}

export function useMemoriesList(params: {
  kind?: string;
  status?: string;
  q?: string;
  limit?: number;
  cursor?: string | null;
}) {
  return useQuery({
    queryKey: ['memories', 'list', params] as const,
    queryFn: () => call((b) => b.listMemories(params)),
    placeholderData: keepPreviousData,
  });
}

export function useApplicationsList(params: { limit?: number; cursor?: string | null }) {
  return useQuery({
    queryKey: ['applications', 'list', params] as const,
    queryFn: () => call((b) => b.listApplications(params)),
    placeholderData: keepPreviousData,
  });
}

export function useApplicationLists() {
  return useQuery({
    queryKey: queryKeys.applicationLists,
    queryFn: () => call((b) => b.listApplicationLists({ limit: 30 })),
    refetchInterval: (query) =>
      (query.state.data?.items ?? []).some((item) => item.status === 'running') ? 3000 : false,
  });
}

export function useApplicationList(listId: string | null) {
  return useQuery({
    queryKey: queryKeys.applicationList(listId),
    queryFn: () => call((b) => b.getApplicationList(listId as string)),
    enabled: Boolean(listId),
    refetchInterval: (query) => (query.state.data?.status === 'running' ? 2500 : false),
  });
}

export function invalidateApplicationListQueries(qc: QueryClient): void {
  void qc.invalidateQueries({ queryKey: ['application-lists'] });
}

export function invalidateTaskQueries(qc: QueryClient, taskId?: string | null): void {
  if (taskId) {
    void qc.invalidateQueries({ queryKey: ['task', taskId] });
    void qc.invalidateQueries({ queryKey: ['task-requests', taskId] });
    void qc.invalidateQueries({ queryKey: ['task-review', taskId] });
  }
  void qc.invalidateQueries({ queryKey: ['tasks'] });
  void qc.invalidateQueries({ queryKey: ['human-inbox'] });
  void qc.invalidateQueries({ queryKey: ['applications'] });
}

export function invalidateMemoryQueries(qc: QueryClient): void {
  void qc.invalidateQueries({ queryKey: ['memories'] });
  void qc.invalidateQueries({ queryKey: ['profile-fields'] });
}

export function invalidateResumeQueries(qc: QueryClient): void {
  void qc.invalidateQueries({ queryKey: ['resumes'] });
  void qc.invalidateQueries({ queryKey: ['profile-fields'] });
  void qc.invalidateQueries({ queryKey: ['profile-attachments'] });
}

export function invalidateRegistryQueries(qc: QueryClient): void {
  void qc.invalidateQueries({ queryKey: ['companies'] });
  void qc.invalidateQueries({ queryKey: ['jobs'] });
}

// --- Job discovery (找工作) ---

export function useDiscoverySources() {
  return useQuery({
    queryKey: ['discovery', 'sources'] as const,
    queryFn: () => call((b) => b.listDiscoverySources()),
    staleTime: 60000,
  });
}

export function useDiscoveredJobs(limit = 50) {
  return useQuery({
    queryKey: ['discovery', 'jobs', limit] as const,
    queryFn: () => call((b) => b.listDiscoveredJobs({ limit })),
    staleTime: 3000,
  });
}
