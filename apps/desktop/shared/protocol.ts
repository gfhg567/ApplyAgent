/**
 * Shared business-level IPC protocol between Electron main, preload and renderer (ADR-009).
 *
 * The renderer never receives the backend session token and cannot issue arbitrary HTTP
 * requests: preload exposes only the explicit business methods below, and each one maps
 * to a fixed local FastAPI route inside the main process.
 */

export type SensitivityLevel = 'public' | 'private' | 'secret';
export type RememberScope = 'task_only' | 'job_scope' | 'profile';
export type FormType = 'standard' | 'dynamic' | 'multistep';
export type TaskState =
  | 'queued'
  | 'running'
  | 'waiting_human'
  | 'paused'
  | 'review'
  | 'submitting'
  | 'verifying'
  | 'succeeded'
  | 'failed'
  | 'cancelled';

export interface ErrorDetail {
  code: string;
  message: string;
  retryable: boolean;
  trace_id: string;
  details?: Record<string, unknown>;
}

export type ApiResult<T> =
  | { ok: true; status: number; data: T }
  | { ok: false; status: number; error: ErrorDetail };

export interface Paginated<T> {
  items: T[];
  next_cursor: string | null;
}

export interface HealthInfo {
  status: string;
  worker_running: boolean;
  worker_id: string;
  max_concurrent_tasks?: number;
  active_task_count?: number;
  pending_task_count?: number;
  active_tasks?: Array<{ task_id: string; kind: string }>;
}

// --- Model Settings ---

export type LLMMode = 'off' | 'local' | 'cloud' | 'hybrid';
export type LLMTarget = 'local' | 'cloud';

export interface LLMConnectionTestRecord {
  target: LLMTarget;
  ok: boolean;
  model: string;
  message: string;
  tested_at: string;
}

export interface LLMSettings {
  mode: LLMMode;
  local_base_url: string;
  local_model: string;
  cloud_base_url: string;
  cloud_model: string;
  has_cloud_api_key: boolean;
  updated_at: string | null;
  local_ready: boolean;
  cloud_ready: boolean;
  ready: boolean;
  last_test: LLMConnectionTestRecord | null;
}

export interface LLMSettingsUpdateInput {
  mode: LLMMode;
  local_base_url: string;
  local_model: string;
  cloud_base_url: string;
  cloud_model: string;
  cloud_api_key?: string | null;
  clear_cloud_api_key?: boolean;
}

export interface LLMConnectionTestInput {
  target: LLMTarget;
  base_url: string;
  model: string;
  api_key?: string | null;
}

export interface LLMConnectionTestResult {
  ok: boolean;
  target: LLMTarget;
  provider_name: string;
  model: string;
  message: string;
  latency_ms: number;
}

// --- Authorized real sites (explicit per-origin consent) ---

export interface AuthorizedSite {
  origin: string;
  host: string;
  source: string;
  authorized_at: string;
  last_used_at: string;
}

export interface AuthorizedSiteList {
  items: AuthorizedSite[];
}

export interface AuthorizedSiteRevokeResult {
  origin: string;
  revoked: boolean;
}

// --- Local maintenance (diagnostics, backup/restore, data cleanup) ---

export interface BackupMeta {
  backup_id: string;
  file_name: string;
  size_bytes: number;
  created_at: string;
}

export interface BackupListResult {
  items: BackupMeta[];
}

export interface CreateBackupResult {
  backup: BackupMeta;
  items: BackupMeta[];
}

export interface FileExportResult {
  saved: boolean;
  cancelled?: boolean;
  file_name: string | null;
}

export interface RestoreBackupResult {
  restored: boolean;
  cancelled?: boolean;
  needs_restart?: boolean;
  restored_at?: string;
  files_restored?: string[];
  safety_backup?: BackupMeta;
}

export interface ClearBrowserProfilesResult {
  queued: string[];
  failed: string[];
  count: number;
}

// --- AI Assistant Chat ---

export interface ChatConversation {
  id: string;
  title: string;
  task_id?: string | null;
  created_at: string;
  updated_at: string;
  message_count?: number;
  last_message_preview?: string;
}

export interface ChatMessage {
  id: string;
  conversation_id: string;
  role: 'user' | 'assistant';
  content: string;
  created_at: string;
}

export interface ChatConversationDetail {
  conversation: ChatConversation;
  messages: ChatMessage[];
}

export interface SendChatMessageInput {
  content: string;
  conversation_id?: string | null;
  task_id?: string | null;
}

export interface ChatCommandResult {
  command: string;
  ok: boolean;
  message: string;
  task_id: string | null;
  state: string | null;
  revision: number | null;
  blocked?: boolean;
}

export interface SendChatMessageResult {
  conversation: ChatConversation;
  user_message: ChatMessage;
  assistant_message: ChatMessage;
  provider_name: string;
  tools_used?: string[];
  command_result?: ChatCommandResult | null;
}

export interface AgentActivityStep {
  id: string;
  at: string;
  event?: string;
  tone: string;
  text: string;
}

export interface TaskChatResult {
  conversation: ChatConversation | null;
  messages: ChatMessage[];
  steps: AgentActivityStep[];
}

export interface AppEnvironment {
  appVersion: string;
  mode: 'production' | 'local-mock';
  mockAtsBaseUrl: string | null;
  visibleBrowser?: boolean;
  realSitePilot?: boolean;
}

// --- Companies & Jobs ---

export interface Company {
  id: string;
  name: string;
  group_name: string | null;
  category: string;
  industry: string;
  career_url: string;
  ats_hint: string | null;
  source: string;
  validity_status: string;
  verified_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CompanyCreateInput {
  name: string;
  category: string;
  industry: string;
  career_url: string;
  source?: string;
  group_name?: string | null;
  ats_hint?: string | null;
}

export interface CompanyListParams {
  q?: string;
  category?: string;
  industry?: string;
  validity_status?: string;
  limit?: number;
  cursor?: string | null;
}

export interface Job {
  id: string;
  company_id: string;
  company_name: string;
  external_id: string | null;
  title: string;
  batch_name: string | null;
  apply_url: string;
  canonical_key: string;
  location: string | null;
  source: string;
  observed_at: string;
}

export interface JobListParams {
  company_id?: string;
  limit?: number;
  cursor?: string | null;
}

export interface JobImportInput {
  company_name: string;
  title: string;
  apply_url: string;
  company_id?: string | null;
  external_id?: string | null;
  batch_name?: string | null;
  location?: string | null;
  source?: string;
}

export interface DuplicateWarning {
  code: string;
  existing_job_id: string | null;
  existing_task_id: string | null;
  existing_result: string | null;
  message: string;
}

export interface JobImportResult {
  job: Job;
  is_existing_job: boolean;
  duplicate_warning: DuplicateWarning | null;
}

// --- Resumes & Profile ---

export interface ResumeVersionSummary {
  resume_id: string;
  attachment_id: string;
  display_name: string;
  parse_status: string;
  page_count: number | null;
  size_bytes: number;
  pending_count: number;
  created_at: string;
}

export interface ResumeDiff {
  field_key: string;
  entity_key: string;
  existing_masked: string | null;
  incoming_masked: string | null;
  pending_revision_id: string | null;
}

export interface UploadResumeResult {
  resume_id: string;
  attachment_id: string;
  vault_ref: string;
  parse_status: string;
  page_count: number;
  pending_revision_ids: string[];
  skipped_identical: string[];
  diffs: ResumeDiff[];
}

export interface UploadResumeInput {
  fileName: string;
  mimeType: string;
  bytes: Uint8Array;
}

export interface PendingProfileField {
  revision_id: string;
  field_id: string;
  field_key: string;
  entity_key: string;
  version: number;
  masked_value: string;
  sensitivity: string;
  source_ref: string;
  status: string;
}

export interface ResumeDetail {
  resume_id: string;
  attachment_id: string;
  vault_ref: string;
  display_name: string;
  sha256: string;
  size_bytes: number;
  parse_status: string;
  created_at: string;
  pending_fields: PendingProfileField[];
}

export interface ResumeAiReparseResult {
  ok: boolean;
  updated_count: number;
  sections?: Record<string, number>;
  message?: string;
  error?: string;
}

export interface ConfirmRevisionResult {
  revision_id: string;
  field_id: string;
  field_key: string;
  entity_key: string;
  version: number;
  status: string;
  sensitivity: string;
}

export interface ProfileField {
  field_id: string;
  field_key: string;
  entity_key: string;
  current_revision_id: string | null;
  version: number;
  masked_value: string | null;
  sensitivity: string;
  status: string;
  updated_at: string | null;
  expires_at: string | null;
}

export interface PatchFieldInput {
  value: string;
  expected_revision: number;
  sensitivity?: SensitivityLevel | null;
  expires_at?: string | null;
}

export interface PatchFieldResult {
  field_id: string;
  revision_id: string;
  field_key: string;
  entity_key: string;
  version: number;
  status: string;
  sensitivity: string;
}

export interface UpsertFieldInput {
  field_key: string;
  entity_key?: string;
  value: string;
  sensitivity?: SensitivityLevel;
  expires_at?: string | null;
}

export interface UploadProfilePhotoResult extends PatchFieldResult {
  display_name: string;
  mime: string;
  size_bytes: number;
}

export type ProfileAttachmentCategory = 'transcript' | 'certificate' | 'portfolio' | 'other';

export interface ProfileAttachment {
  attachment_id: string;
  display_name: string;
  mime: string;
  size_bytes: number;
  category: string;
  created_at: string;
}

export interface UploadProfileAttachmentInput {
  fileName: string;
  mimeType: string;
  bytes: Uint8Array;
  category: ProfileAttachmentCategory;
}

// --- Memories ---

export interface MemoryEntry {
  id: string;
  mem_key: string;
  kind: string;
  masked_value: string;
  scope_type: string;
  scope_id: string;
  source_ref: string;
  sensitivity: string;
  status: string;
  version: number;
  expires_at: string | null;
  updated_at: string;
}

export interface MemoryListParams {
  kind?: string;
  status?: string;
  q?: string;
  limit?: number;
  cursor?: string | null;
}

export interface MemoryCreateInput {
  mem_key: string;
  kind?: 'profile' | 'private' | 'preference' | 'semantic' | 'episodic';
  value: string;
  scope_type?: RememberScope;
  scope_id?: string;
  sensitivity?: SensitivityLevel;
  expires_at?: string | null;
}

export interface MemoryPatchInput {
  expected_revision: number;
  value?: string | null;
  accept_conflict?: boolean | null;
  expires_at?: string | null;
}

// --- Tasks / Human Requests / Reviews ---

export interface TaskSummary {
  task_id: string;
  job_ref: string;
  resume_version_id: string;
  allowed_origin: string;
  form_type: string;
  application_key: string;
  state: TaskState;
  revision: number;
  thread_id: string;
  control_request: string | null;
  error_code: string | null;
  checkpoint_ref: string | null;
  last_event_id: number;
  created_at: string;
  updated_at: string;
  waiting_for_slot?: boolean;
}

export interface TaskDetail extends TaskSummary {
  pending_request_count: number;
  latest_review_id: string | null;
  latest_review_status: string | null;
}

export interface CreateTaskInput {
  apply_url: string;
  company_name?: string;
  title?: string;
  resume_version_id?: string | null;
  form_type?: FormType;
  application_key?: string | null;
  company_id?: string | null;
  external_id?: string | null;
  batch_name?: string | null;
  confirm_duplicate?: boolean;
  site_authorized?: boolean;
}

export interface CreateTaskResult {
  task_id: string;
  job_id: string;
  state: TaskState;
  revision: number;
  duplicate_warning: string | null;
}

export interface TaskListParams {
  state?: string;
  limit?: number;
  cursor?: string | null;
}

export interface ExpectedRevisionInput {
  expected_revision: number;
}

export interface VerifyTaskInput extends ExpectedRevisionInput {
  manual_outcome?: 'succeeded' | 'failed';
}

export interface HumanRequest {
  request_id: string;
  kind: string;
  field_key: string;
  field_label: string;
  required: boolean;
  status: string;
  remember_scope: string | null;
  created_at: string;
  resolved_at: string | null;
  interaction?: string;
  question?: string;
  suggested_answer?: string;
  sms_controls?: {
    can_send: boolean;
    send_label?: string | null;
    has_phone_input?: boolean;
  } | null;
}

export interface SubmitVerificationCodeInput {
  code: string;
  request_id?: string | null;
  expected_revision: number;
}

export interface SubmitVerificationCodeResult {
  task_id: string;
  state: TaskState;
  revision: number;
  request_id: string;
  request_status: string;
}

export interface SendVerificationCodeInput {
  request_id?: string | null;
  expected_revision?: number;
}

export interface SendVerificationCodeResult {
  task_id: string;
  request_id: string;
  sent: boolean;
  message: string;
}

export interface HumanInboxItem extends TaskDetail {
  pending_requests: HumanRequest[];
}

export interface HumanInbox {
  items: HumanInboxItem[];
  total_pending_requests: number;
}

export interface AnswerHumanInput {
  request_id: string;
  answer: string;
  remember_scope?: RememberScope;
  sensitivity?: SensitivityLevel;
  expires_at?: string | null;
  expected_revision: number;
}

export interface AnswerHumanResult {
  request_id: string;
  request_status: string;
  task_id: string;
  state: TaskState;
  revision: number;
}

export interface TakeoverContinueResult {
  task_id: string;
  state: TaskState;
  revision: number;
  request_id: string;
  request_status: string;
  note: string;
}

export interface TakeoverOpenResult {
  task_id: string;
  state: TaskState;
  open_requested: boolean;
}

export interface TakeoverClearResult {
  profile: string;
  clear_queued: boolean;
}

export interface ReviewSnapshot {
  review_id: string;
  task_id: string;
  review_revision: number;
  target_origin: string;
  digest: string;
  status: string;
  expires_at: string | null;
  manifest: Record<string, unknown>;
}

export interface ReviewApproveInput {
  review_id: string;
  digest: string;
  expected_revision: number;
}

export interface ApproveResult {
  review_id: string;
  status: string;
  accepted: boolean;
  note: string;
}

export interface VerifyResult {
  task_id: string;
  state: TaskState;
  revision: number;
  verification_queued: boolean;
}

export interface ApplicationRecord {
  id: string;
  task_id: string;
  job_ref: string;
  application_key: string;
  result: string;
  receipt_id: string | null;
  submitted_at: string;
  evidence: Record<string, unknown>;
}

// --- Application Lists (batch applications) ---

export type ApplicationListStatus = 'draft' | 'running' | 'paused' | 'completed';

export type ApplicationListItemState =
  | 'pending'
  | 'queued'
  | 'running'
  | 'waiting_human'
  | 'paused'
  | 'review'
  | 'submitting'
  | 'verifying'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'invalid';

export interface ApplicationListItem {
  item_id: string;
  position: number;
  apply_url: string;
  company_name: string | null;
  title: string | null;
  resume_version_id: string | null;
  job_ref: string | null;
  task_id: string | null;
  state: ApplicationListItemState;
  blocked_reason: string | null;
  error_code: string | null;
  error_message: string | null;
}

export interface ApplicationListSummary {
  list_id: string;
  name: string;
  status: ApplicationListStatus;
  revision: number;
  total_count: number;
  succeeded_count: number;
  active_count: number;
  waiting_count: number;
  failed_count: number;
  created_at: string;
  updated_at: string;
}

export interface ApplicationListDetail extends ApplicationListSummary {
  items: ApplicationListItem[];
}

export interface ApplicationListCreateItemInput {
  apply_url: string;
  company_name?: string | null;
  title?: string | null;
  resume_version_id?: string | null;
  batch_name?: string | null;
  external_id?: string | null;
  confirm_duplicate?: boolean;
}

export interface CreateApplicationListInput {
  name?: string | null;
  site_authorized: boolean;
  auto_start: boolean;
  items: ApplicationListCreateItemInput[];
}

export interface AppendApplicationListItemsInput {
  expected_revision: number;
  site_authorized: boolean;
  auto_start: boolean;
  items: ApplicationListCreateItemInput[];
}

export interface ApplicationListListParams {
  limit?: number;
}

export interface ReorderApplicationListItemsInput {
  expected_revision: number;
  item_ids: string[];
}

// --- SSE ---

export interface TaskEventFrame {
  id: number;
  event: string;
  data: {
    task_id: string;
    revision: number;
    timestamp: string;
    payload: Record<string, unknown>;
  };
}

export type StreamStatus = 'connecting' | 'connected' | 'reconnecting' | 'closed' | 'error';

export interface StreamStatusEvent {
  subscriptionId: string;
  status: StreamStatus;
  lastEventId: number;
  message?: string;
  retryInMs?: number;
}

// --- Career analysis (resume/JD match, resume optimization, job recommendations) ---

export interface CareerAnalysisInput {
  job_id?: string | null;
  task_id?: string | null;
  jd_text?: string | null;
}

export interface CareerTarget {
  task_id: string | null;
  job_id: string | null;
  company: string;
  title: string;
  location?: string | null;
  batch_name?: string | null;
  apply_url?: string | null;
  source: string;
  has_jd?: boolean;
}

export interface CareerKeyword {
  keyword: string;
  category: string;
  evidence?: string[];
  suggestion?: string;
}

export interface CareerDimension {
  key: string;
  label: string;
  score: number | null;
  applicable: boolean;
  detail: string;
}

export interface CareerMatchResult {
  ok: boolean;
  target: CareerTarget;
  score: number;
  level: 'high' | 'medium' | 'low';
  level_label: string;
  score_note: string;
  dimensions: CareerDimension[];
  matched_keywords: CareerKeyword[];
  missing_keywords: CareerKeyword[];
  education: { required: string | null; candidate: string | null; match: boolean | null };
  location: { preferred_city: string | null; job_location: string | null; match: boolean | null };
  strengths: string[];
  gaps: string[];
  suggestions: string[];
  disclaimer: string;
  generated_at: string;
}

export interface CareerSectionCheck {
  key: string;
  label: string;
  status: 'good' | 'todo' | 'missing';
  detail: string;
  advice: string;
}

export interface CareerSuggestionItem {
  priority: string;
  title: string;
  detail: string;
}

export interface CareerResumeBullet {
  field_key: string;
  label: string;
  preview: string;
  advice: string;
}

export interface CareerOptimizeResult {
  ok: boolean;
  target: CareerTarget | null;
  readiness: { score: number; level: string; level_label: string } | null;
  matched_keywords: CareerKeyword[];
  missing_keywords: CareerKeyword[];
  section_checks: CareerSectionCheck[];
  strengths: string[];
  suggestions: CareerSuggestionItem[];
  bullets: CareerResumeBullet[];
  draft_summary: string | null;
  draft_summary_source_fields: string[];
  disclaimer: string;
  generated_at: string;
}

export interface CareerJobRecommendation {
  job_id: string;
  company_id: string;
  company_name: string;
  title: string;
  location: string | null;
  batch_name: string | null;
  apply_url: string;
  source: string;
  observed_at: string;
  score: number;
  level: string;
  level_label: string;
  reasons: string[];
  gaps: string[];
  matched_keywords: string[];
  already_task_id: string | null;
  already_task_state: string | null;
}

export interface CareerJobRecommendationResult {
  ok: boolean;
  items: CareerJobRecommendation[];
  evaluated_count: number;
  profile_basis: {
    preferred_city: string | null;
    track: string | null;
    subtrack: string | null;
    skills: string[];
  };
  search_keywords: string[];
  guidance: string;
  disclaimer: string;
  generated_at: string;
}

// --- Job discovery (找工作：多渠道网申岗位只读检索) ---

export type DiscoverySourceGroup = 'public' | 'login' | 'ats';
export type DiscoveryAccessMode = 'http' | 'browser';
export type DiscoveryLoginRequirement = 'none' | 'optional' | 'required';

export interface DiscoverySource {
  id: string;
  name: string;
  group: DiscoverySourceGroup;
  group_label: string;
  access_mode: DiscoveryAccessMode;
  login_requirement: DiscoveryLoginRequirement;
  homepage: string;
  searchable: boolean;
  verified: boolean;
  notes: string;
  default_selected: boolean;
}

export interface DiscoverySourceList {
  items: DiscoverySource[];
}

export interface DiscoveryJobCard {
  id: string;
  source_id: string;
  source_name: string;
  source_group: DiscoverySourceGroup;
  company_name: string;
  title: string;
  location: string | null;
  batch_name: string | null;
  external_id: string | null;
  apply_url: string;
  job_id: string | null;
  login_required: boolean;
  observed_at: string;
}

export type DiscoverySourceStatus =
  | 'ok'
  | 'empty'
  | 'login_required'
  | 'captcha_required'
  | 'manual'
  | 'error'
  | 'skipped';

export interface DiscoverySourceResult {
  source_id: string;
  source_name: string;
  group: DiscoverySourceGroup;
  status: DiscoverySourceStatus;
  message: string;
  count: number;
}

export interface DiscoverySearchInput {
  keyword?: string;
  city?: string;
  source_ids?: string[];
  limit?: number;
}

export interface DiscoverySearchResult {
  query: { keyword: string; city: string };
  items: DiscoveryJobCard[];
  sources: DiscoverySourceResult[];
  total: number;
  saved_count: number;
  generated_at: string;
}

export interface DiscoveredJobList {
  items: DiscoveryJobCard[];
}

export interface DiscoveryImportDocInput {
  url: string;
  keyword?: string;
  city?: string;
  limit?: number;
}

export interface DiscoveryImportFileInput {
  keyword?: string;
  city?: string;
  limit?: number;
}

export interface ImportedDocJobItem {
  job_id: string;
  company_name: string;
  title: string;
  location: string;
  batch_name: string;
  apply_url: string;
  referral_code: string;
  is_new: boolean;
}

export interface DiscoveryImportResult {
  status: string;
  message: string;
  source?: string;
  cancelled?: boolean;
  total_found: number;
  matched_count: number;
  newly_imported: number;
  skipped_existing: number;
  referral_codes_saved: number;
  items: ImportedDocJobItem[];
}

export interface OpenExternalResult {
  url: string;
  opened: boolean;
}

// --- Bridge surface exposed through preload (contextBridge -> window.applyAgent) ---

export interface ApplyAgentBridge {
  getEnvironment(): Promise<AppEnvironment>;
  health(): Promise<ApiResult<HealthInfo>>;

  getLlmSettings(): Promise<ApiResult<LLMSettings>>;
  updateLlmSettings(input: LLMSettingsUpdateInput): Promise<ApiResult<LLMSettings>>;
  testLlmConnection(input: LLMConnectionTestInput): Promise<ApiResult<LLMConnectionTestResult>>;
  getAuthorizedSites(): Promise<ApiResult<AuthorizedSiteList>>;
  revokeAuthorizedSite(origin: string): Promise<ApiResult<AuthorizedSiteRevokeResult>>;

  listBackups(): Promise<ApiResult<BackupListResult>>;
  createBackup(): Promise<ApiResult<CreateBackupResult>>;
  exportBackup(backupId: string): Promise<ApiResult<FileExportResult>>;
  restoreBackup(): Promise<ApiResult<RestoreBackupResult>>;
  exportDiagnostics(): Promise<ApiResult<FileExportResult>>;
  clearBrowserProfiles(): Promise<ApiResult<ClearBrowserProfilesResult>>;

  listChatConversations(params?: { limit?: number }): Promise<ApiResult<{ items: ChatConversation[] }>>;
  getChatConversation(conversationId: string): Promise<ApiResult<ChatConversationDetail>>;
  sendChatMessage(input: SendChatMessageInput): Promise<ApiResult<SendChatMessageResult>>;
  deleteChatConversation(
    conversationId: string,
  ): Promise<ApiResult<{ deleted: boolean; conversation_id: string }>>;

  matchCareerJob(input: CareerAnalysisInput): Promise<ApiResult<CareerMatchResult>>;
  optimizeResume(input: CareerAnalysisInput): Promise<ApiResult<CareerOptimizeResult>>;
  listCareerJobRecommendations(params?: {
    limit?: number;
  }): Promise<ApiResult<CareerJobRecommendationResult>>;

  listDiscoverySources(): Promise<ApiResult<DiscoverySourceList>>;
  searchDiscoveryJobs(input: DiscoverySearchInput): Promise<ApiResult<DiscoverySearchResult>>;
  listDiscoveredJobs(params?: { limit?: number }): Promise<ApiResult<DiscoveredJobList>>;
  importDiscoveryDoc(input: DiscoveryImportDocInput): Promise<ApiResult<DiscoveryImportResult>>;
  importDiscoveryFile(input?: DiscoveryImportFileInput): Promise<ApiResult<DiscoveryImportResult>>;
  openExternalLink(url: string): Promise<ApiResult<OpenExternalResult>>;

  listCompanies(params?: CompanyListParams): Promise<ApiResult<Paginated<Company>>>;
  createCompany(input: CompanyCreateInput): Promise<ApiResult<Company>>;
  listJobs(params?: JobListParams): Promise<ApiResult<Paginated<Job>>>;
  importJob(input: JobImportInput): Promise<ApiResult<JobImportResult>>;

  listResumes(limit?: number): Promise<ApiResult<{ items: ResumeVersionSummary[] }>>;
  uploadResume(input: UploadResumeInput): Promise<ApiResult<UploadResumeResult>>;
  getResume(resumeId: string): Promise<ApiResult<ResumeDetail>>;
  aiReparseResume(): Promise<ApiResult<ResumeAiReparseResult>>;
  confirmProfileRevision(revisionId: string): Promise<ApiResult<ConfirmRevisionResult>>;
  listProfileFields(scope?: string): Promise<ApiResult<{ items: ProfileField[] }>>;
  patchProfileField(fieldId: string, input: PatchFieldInput): Promise<ApiResult<PatchFieldResult>>;
  upsertProfileField(input: UpsertFieldInput): Promise<ApiResult<PatchFieldResult>>;
  uploadProfilePhoto(input: UploadResumeInput): Promise<ApiResult<UploadProfilePhotoResult>>;
  deleteProfileEntity(entityKey: string): Promise<ApiResult<{ entity_key: string; deleted: number }>>;
  listProfileAttachments(): Promise<ApiResult<{ items: ProfileAttachment[] }>>;
  uploadProfileAttachment(
    input: UploadProfileAttachmentInput,
  ): Promise<ApiResult<ProfileAttachment>>;
  deleteProfileAttachment(
    attachmentId: string,
  ): Promise<ApiResult<{ attachment_id: string; deleted: boolean }>>;

  listMemories(params?: MemoryListParams): Promise<ApiResult<Paginated<MemoryEntry>>>;
  createMemory(input: MemoryCreateInput): Promise<ApiResult<{ outcome: string; memory: MemoryEntry }>>;
  getMemory(memoryId: string): Promise<ApiResult<MemoryEntry>>;
  patchMemory(memoryId: string, input: MemoryPatchInput): Promise<ApiResult<MemoryEntry>>;
  deleteMemory(memoryId: string): Promise<ApiResult<{ deleted: boolean; memory_id: string }>>;

  createTask(input: CreateTaskInput, idempotencyKey: string): Promise<ApiResult<CreateTaskResult>>;
  listTasks(params?: TaskListParams): Promise<ApiResult<Paginated<TaskSummary>>>;
  getHumanInbox(): Promise<ApiResult<HumanInbox>>;
  getTask(taskId: string): Promise<ApiResult<TaskDetail>>;
  getTaskChat(taskId: string): Promise<ApiResult<TaskChatResult>>;
  startTask(taskId: string, input: ExpectedRevisionInput): Promise<ApiResult<TaskSummary>>;
  pauseTask(taskId: string, input: ExpectedRevisionInput): Promise<ApiResult<TaskSummary>>;
  resumeTask(taskId: string, input: ExpectedRevisionInput): Promise<ApiResult<TaskSummary>>;
  cancelTask(taskId: string, input: ExpectedRevisionInput): Promise<ApiResult<TaskSummary>>;
  retryTask(taskId: string, input: ExpectedRevisionInput): Promise<ApiResult<TaskSummary>>;
  verifyTask(taskId: string, input: VerifyTaskInput): Promise<ApiResult<VerifyResult>>;
  listTaskRequests(
    taskId: string,
    status?: 'pending' | 'resolved' | 'all',
  ): Promise<ApiResult<{ items: HumanRequest[] }>>;
  answerTask(
    taskId: string,
    input: AnswerHumanInput,
    idempotencyKey: string,
  ): Promise<ApiResult<AnswerHumanResult>>;
  continueTakeover(
    taskId: string,
    input: ExpectedRevisionInput,
  ): Promise<ApiResult<TakeoverContinueResult>>;
  submitVerificationCode(
    taskId: string,
    input: SubmitVerificationCodeInput,
  ): Promise<ApiResult<SubmitVerificationCodeResult>>;
  sendVerificationCode(
    taskId: string,
    input: SendVerificationCodeInput,
  ): Promise<ApiResult<SendVerificationCodeResult>>;
  openTakeoverWindow(taskId: string): Promise<ApiResult<TakeoverOpenResult>>;
  clearTakeoverSession(profile?: string): Promise<ApiResult<TakeoverClearResult>>;
  getTaskReview(taskId: string): Promise<ApiResult<ReviewSnapshot>>;
  approveTask(
    taskId: string,
    input: ReviewApproveInput,
    idempotencyKey: string,
  ): Promise<ApiResult<ApproveResult>>;
  listApplications(params?: {
    limit?: number;
    cursor?: string | null;
  }): Promise<ApiResult<Paginated<ApplicationRecord>>>;

  listApplicationLists(
    params?: ApplicationListListParams,
  ): Promise<ApiResult<{ items: ApplicationListSummary[] }>>;
  getApplicationList(listId: string): Promise<ApiResult<ApplicationListDetail>>;
  createApplicationList(
    input: CreateApplicationListInput,
  ): Promise<ApiResult<ApplicationListDetail>>;
  appendApplicationListItems(
    listId: string,
    input: AppendApplicationListItemsInput,
  ): Promise<ApiResult<ApplicationListDetail>>;
  startApplicationList(
    listId: string,
    input: ExpectedRevisionInput,
  ): Promise<ApiResult<ApplicationListDetail>>;
  pauseApplicationList(
    listId: string,
    input: ExpectedRevisionInput,
  ): Promise<ApiResult<ApplicationListDetail>>;
  skipApplicationListItem(
    listId: string,
    itemId: string,
    input: ExpectedRevisionInput,
  ): Promise<ApiResult<ApplicationListDetail>>;
  retryApplicationListItem(
    listId: string,
    itemId: string,
    input: ExpectedRevisionInput,
  ): Promise<ApiResult<ApplicationListDetail>>;
  reorderApplicationListItems(
    listId: string,
    input: ReorderApplicationListItemsInput,
  ): Promise<ApiResult<ApplicationListDetail>>;

  startTaskEvents(
    taskId: string,
    subscriptionId: string,
    lastEventId: number | null,
    onFrame: (frame: TaskEventFrame) => void,
    onStatus: (status: StreamStatusEvent) => void,
  ): Promise<ApiResult<{ subscriptionId: string }>>;
  stopTaskEvents(subscriptionId: string): void;
  onNotificationSelectTask?: (cb: (taskId: string) => void) => () => void;
}

/** IPC channel names shared by main and preload (preload inlines them due to sandbox). */
export const IPC = {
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
