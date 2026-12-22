/**
 * Sandboxed preload: exposes ONLY explicit business-level methods on window.applyAgent.
 * No generic HTTP / IPC forwarding is ever exposed, and the backend session token
 * stays in the main process (ADR-009).
 *
 * NOTE: with `sandbox: true` this script cannot require local modules, so channel
 * names are inlined here and must match shared/protocol.ts IPC constants.
 */

import { contextBridge, ipcRenderer } from 'electron';
import type {
  ApiResult,
  ApplyAgentBridge,
  StreamStatusEvent,
  TaskEventFrame,
} from '../shared/protocol';

const CH = {
  env: 'ag:env',
  health: 'ag:health',
  settingsGetLlm: 'ag:settings.getLlm',
  settingsUpdateLlm: 'ag:settings.updateLlm',
  settingsTestLlm: 'ag:settings.testLlm',
  sitesListAuthorized: 'ag:sites.listAuthorized',
  sitesRevokeAuthorized: 'ag:sites.revokeAuthorized',
  dataListBackups: 'ag:data.listBackups',
  dataCreateBackup: 'ag:data.createBackup',
  dataExportBackup: 'ag:data.exportBackup',
  dataRestoreBackup: 'ag:data.restoreBackup',
  dataExportDiagnostics: 'ag:data.exportDiagnostics',
  dataClearBrowserProfiles: 'ag:data.clearBrowserProfiles',
  chatListConversations: 'ag:chat.listConversations',
  chatGetConversation: 'ag:chat.getConversation',
  chatSendMessage: 'ag:chat.sendMessage',
  chatDeleteConversation: 'ag:chat.deleteConversation',
  careerMatch: 'ag:career.match',
  careerOptimizeResume: 'ag:career.optimizeResume',
  careerJobRecommendations: 'ag:career.jobRecommendations',
  discoveryListSources: 'ag:discovery.listSources',
  discoverySearch: 'ag:discovery.search',
  discoveryListJobs: 'ag:discovery.listJobs',
  discoveryImportDoc: 'ag:discovery.importDoc',
  discoveryImportFile: 'ag:discovery.importFile',
  shellOpenExternal: 'ag:shell.openExternal',
  companiesList: 'ag:companies.list',
  companiesCreate: 'ag:companies.create',
  jobsList: 'ag:jobs.list',
  jobsImport: 'ag:jobs.import',
  resumesList: 'ag:resumes.list',
  resumesUpload: 'ag:resumes.upload',
  resumesGet: 'ag:resumes.get',
  resumesAiReparse: 'ag:resumes.aiReparse',
  profileConfirmRevision: 'ag:profile.confirmRevision',
  profileListFields: 'ag:profile.listFields',
  profilePatchField: 'ag:profile.patchField',
  profileUpsertField: 'ag:profile.upsertField',
  profileUploadPhoto: 'ag:profile.uploadPhoto',
  profileDeleteEntity: 'ag:profile.deleteEntity',
  profileListAttachments: 'ag:profile.listAttachments',
  profileUploadAttachment: 'ag:profile.uploadAttachment',
  profileDeleteAttachment: 'ag:profile.deleteAttachment',
  memoriesList: 'ag:memories.list',
  memoriesCreate: 'ag:memories.create',
  memoriesGet: 'ag:memories.get',
  memoriesPatch: 'ag:memories.patch',
  memoriesDelete: 'ag:memories.delete',
  tasksCreate: 'ag:tasks.create',
  tasksList: 'ag:tasks.list',
  tasksHumanInbox: 'ag:tasks.humanInbox',
  tasksGet: 'ag:tasks.get',
  tasksGetChat: 'ag:tasks.getChat',
  tasksStart: 'ag:tasks.start',
  tasksPause: 'ag:tasks.pause',
  tasksResume: 'ag:tasks.resume',
  tasksCancel: 'ag:tasks.cancel',
  tasksRetry: 'ag:tasks.retry',
  tasksVerify: 'ag:tasks.verify',
  tasksListRequests: 'ag:tasks.listRequests',
  tasksAnswer: 'ag:tasks.answer',
  tasksTakeoverContinue: 'ag:tasks.takeoverContinue',
  tasksSubmitVerification: 'ag:tasks.submitVerification',
  tasksSendVerification: 'ag:tasks.sendVerification',
  tasksTakeoverOpen: 'ag:tasks.takeoverOpen',
  takeoverClearSession: 'ag:takeover.clearSession',
  tasksGetReview: 'ag:tasks.getReview',
  tasksApprove: 'ag:tasks.approve',
  applicationsList: 'ag:applications.list',
  applicationListsList: 'ag:applicationLists.list',
  applicationListsGet: 'ag:applicationLists.get',
  applicationListsCreate: 'ag:applicationLists.create',
  applicationListsAppendItems: 'ag:applicationLists.appendItems',
  applicationListsStart: 'ag:applicationLists.start',
  applicationListsPause: 'ag:applicationLists.pause',
  applicationListsSkipItem: 'ag:applicationLists.skipItem',
  applicationListsRetryItem: 'ag:applicationLists.retryItem',
  applicationListsReorder: 'ag:applicationLists.reorder',
  eventsSubscribe: 'ag:events.subscribe',
  eventsUnsubscribe: 'ag:events.unsubscribe',
  eventsFrame: 'ag:events.frame',
  eventsStatus: 'ag:events.status',
  notificationSelectTask: 'ag:notification.selectTask',
} as const;

type FrameCallback = (frame: TaskEventFrame) => void;
type StatusCallback = (status: StreamStatusEvent) => void;

const subscriptions = new Map<string, { onFrame: FrameCallback; onStatus: StatusCallback }>();

ipcRenderer.on(CH.eventsFrame, (_event, payload: unknown) => {
  if (typeof payload !== 'object' || payload === null) return;
  const rec = payload as { subscriptionId?: unknown; frame?: unknown };
  if (typeof rec.subscriptionId !== 'string' || rec.frame === undefined) return;
  const entry = subscriptions.get(rec.subscriptionId);
  if (entry) entry.onFrame(rec.frame as TaskEventFrame);
});

ipcRenderer.on(CH.eventsStatus, (_event, payload: unknown) => {
  if (typeof payload !== 'object' || payload === null) return;
  const rec = payload as { subscriptionId?: unknown };
  if (typeof rec.subscriptionId !== 'string') return;
  const entry = subscriptions.get(rec.subscriptionId);
  if (entry) entry.onStatus(payload as StreamStatusEvent);
});

const invoke = <T>(channel: string, ...args: unknown[]): Promise<T> =>
  ipcRenderer.invoke(channel, ...args) as Promise<T>;

const api: ApplyAgentBridge = {
  getEnvironment: () => invoke(CH.env),
  health: () => invoke(CH.health),

  getLlmSettings: () => invoke(CH.settingsGetLlm),
  updateLlmSettings: (input) => invoke(CH.settingsUpdateLlm, input),
  testLlmConnection: (input) => invoke(CH.settingsTestLlm, input),
  getAuthorizedSites: () => invoke(CH.sitesListAuthorized),
  revokeAuthorizedSite: (origin) => invoke(CH.sitesRevokeAuthorized, origin),

  listBackups: () => invoke(CH.dataListBackups),
  createBackup: () => invoke(CH.dataCreateBackup),
  exportBackup: (backupId) => invoke(CH.dataExportBackup, backupId),
  restoreBackup: () => invoke(CH.dataRestoreBackup),
  exportDiagnostics: () => invoke(CH.dataExportDiagnostics),
  clearBrowserProfiles: () => invoke(CH.dataClearBrowserProfiles),

  listChatConversations: (params) => invoke(CH.chatListConversations, params ?? {}),
  getChatConversation: (conversationId) => invoke(CH.chatGetConversation, conversationId),
  sendChatMessage: (input) => invoke(CH.chatSendMessage, input),
  deleteChatConversation: (conversationId) =>
    invoke(CH.chatDeleteConversation, conversationId),

  matchCareerJob: (input) => invoke(CH.careerMatch, input),
  optimizeResume: (input) => invoke(CH.careerOptimizeResume, input),
  listCareerJobRecommendations: (params) =>
    invoke(CH.careerJobRecommendations, params ?? {}),

  listDiscoverySources: () => invoke(CH.discoveryListSources),
  searchDiscoveryJobs: (input) => invoke(CH.discoverySearch, input),
  listDiscoveredJobs: (params) => invoke(CH.discoveryListJobs, params ?? {}),
  importDiscoveryDoc: (input) => invoke(CH.discoveryImportDoc, input),
  importDiscoveryFile: (input) => invoke(CH.discoveryImportFile, input ?? {}),
  openExternalLink: (url) => invoke(CH.shellOpenExternal, url),

  listCompanies: (params) => invoke(CH.companiesList, params ?? {}),
  createCompany: (input) => invoke(CH.companiesCreate, input),
  listJobs: (params) => invoke(CH.jobsList, params ?? {}),
  importJob: (input) => invoke(CH.jobsImport, input),

  listResumes: (limit) => invoke(CH.resumesList, limit),
  uploadResume: (input) => invoke(CH.resumesUpload, input),
  getResume: (resumeId) => invoke(CH.resumesGet, resumeId),
  aiReparseResume: () => invoke(CH.resumesAiReparse),
  confirmProfileRevision: (revisionId) => invoke(CH.profileConfirmRevision, revisionId),
  listProfileFields: (scope) => invoke(CH.profileListFields, scope),
  patchProfileField: (fieldId, input) => invoke(CH.profilePatchField, fieldId, input),
  upsertProfileField: (input) => invoke(CH.profileUpsertField, input),
  uploadProfilePhoto: (input) => invoke(CH.profileUploadPhoto, input),
  deleteProfileEntity: (entityKey) => invoke(CH.profileDeleteEntity, entityKey),
  listProfileAttachments: () => invoke(CH.profileListAttachments),
  uploadProfileAttachment: (input) => invoke(CH.profileUploadAttachment, input),
  deleteProfileAttachment: (attachmentId) => invoke(CH.profileDeleteAttachment, attachmentId),

  listMemories: (params) => invoke(CH.memoriesList, params ?? {}),
  createMemory: (input) => invoke(CH.memoriesCreate, input),
  getMemory: (memoryId) => invoke(CH.memoriesGet, memoryId),
  patchMemory: (memoryId, input) => invoke(CH.memoriesPatch, memoryId, input),
  deleteMemory: (memoryId) => invoke(CH.memoriesDelete, memoryId),

  createTask: (input, idempotencyKey) => invoke(CH.tasksCreate, input, idempotencyKey),
  listTasks: (params) => invoke(CH.tasksList, params ?? {}),
  getHumanInbox: () => invoke(CH.tasksHumanInbox),
  getTask: (taskId) => invoke(CH.tasksGet, taskId),
  getTaskChat: (taskId) => invoke(CH.tasksGetChat, taskId),
  startTask: (taskId, input) => invoke(CH.tasksStart, taskId, input),
  pauseTask: (taskId, input) => invoke(CH.tasksPause, taskId, input),
  resumeTask: (taskId, input) => invoke(CH.tasksResume, taskId, input),
  cancelTask: (taskId, input) => invoke(CH.tasksCancel, taskId, input),
  retryTask: (taskId, input) => invoke(CH.tasksRetry, taskId, input),
  verifyTask: (taskId, input) => invoke(CH.tasksVerify, taskId, input),
  listTaskRequests: (taskId, status) => invoke(CH.tasksListRequests, taskId, status),
  answerTask: (taskId, input, idempotencyKey) =>
    invoke(CH.tasksAnswer, taskId, input, idempotencyKey),
  continueTakeover: (taskId, input) => invoke(CH.tasksTakeoverContinue, taskId, input),
  submitVerificationCode: (taskId, input) =>
    invoke(CH.tasksSubmitVerification, taskId, input),
  sendVerificationCode: (taskId, input) =>
    invoke(CH.tasksSendVerification, taskId, input),
  openTakeoverWindow: (taskId) => invoke(CH.tasksTakeoverOpen, taskId),
  clearTakeoverSession: (profile) => invoke(CH.takeoverClearSession, profile),
  getTaskReview: (taskId) => invoke(CH.tasksGetReview, taskId),
  approveTask: (taskId, input, idempotencyKey) =>
    invoke(CH.tasksApprove, taskId, input, idempotencyKey),
  listApplications: (params) => invoke(CH.applicationsList, params ?? {}),

  listApplicationLists: (params) => invoke(CH.applicationListsList, params ?? {}),
  getApplicationList: (listId) => invoke(CH.applicationListsGet, listId),
  createApplicationList: (input) => invoke(CH.applicationListsCreate, input),
  appendApplicationListItems: (listId, input) =>
    invoke(CH.applicationListsAppendItems, listId, input),
  startApplicationList: (listId, input) => invoke(CH.applicationListsStart, listId, input),
  pauseApplicationList: (listId, input) => invoke(CH.applicationListsPause, listId, input),
  skipApplicationListItem: (listId, itemId, input) =>
    invoke(CH.applicationListsSkipItem, listId, itemId, input),
  retryApplicationListItem: (listId, itemId, input) =>
    invoke(CH.applicationListsRetryItem, listId, itemId, input),
  reorderApplicationListItems: (listId, input) => invoke(CH.applicationListsReorder, listId, input),

  startTaskEvents: (taskId, subscriptionId, lastEventId, onFrame, onStatus) => {
    subscriptions.set(subscriptionId, { onFrame, onStatus });
    return invoke<ApiResult<{ subscriptionId: string }>>(CH.eventsSubscribe, {
      taskId,
      subscriptionId,
      lastEventId,
    }).then((res) => {
      if (!res.ok) subscriptions.delete(subscriptionId);
      return res;
    });
  },
  stopTaskEvents: (subscriptionId) => {
    subscriptions.delete(subscriptionId);
    void invoke(CH.eventsUnsubscribe, { subscriptionId });
  },
  onNotificationSelectTask: (cb) => {
    const listener = (_event: unknown, payload: unknown) => {
      if (typeof payload === 'object' && payload !== null) {
        const taskId = (payload as { taskId?: unknown }).taskId;
        if (typeof taskId === 'string' && taskId) cb(taskId);
      }
    };
    ipcRenderer.on(CH.notificationSelectTask, listener);
    return () => {
      ipcRenderer.removeListener(CH.notificationSelectTask, listener);
    };
  },
};

contextBridge.exposeInMainWorld('applyAgent', api);
