/**
 * API客户端 - 与后端FastAPI服务通信
 */

const DEV_API_URL = (process.env.NEXT_PUBLIC_API_BASE_URL?.trim() || 'http://localhost:8208').replace(/\/$/, '');

/**
 * 同步解析 API 地址，确保模块加载后的第一个请求就指向正确端口。
 * - Electron 环境：优先使用 preload 同步注入的 backendPort
 * - 浏览器/开发环境：NEXT_PUBLIC_API_BASE_URL 或 http://localhost:8208
 * - 非 Electron 环境（如直接打开构建产物）：回退 8208
 */
function resolveApiBaseUrl(): string {
  if (typeof window !== "undefined") {
    const win = window as Window & {
      electron?: { backendPort?: number; apiToken?: string };
    };
    const port = win.electron?.backendPort;
    if (typeof port === "number" && port > 0) {
      return `http://127.0.0.1:${port}`;
    }
  }
  return DEV_API_URL;
}

let API_BASE_URL = resolveApiBaseUrl();

/** Electron 优先使用 preload 注入的启动凭据，普通浏览器使用公开环境变量。 */
function resolveApiToken(): string {
  if (typeof window !== "undefined") {
    const win = window as Window & { electron?: { apiToken?: string } };
    const token = win.electron?.apiToken?.trim();
    if (token) return token;
  }
  return process.env.NEXT_PUBLIC_API_TOKEN?.trim() || "";
}

function withApiTokenHeaders(headers?: HeadersInit): Headers {
  const result = new Headers(headers);
  const token = resolveApiToken();
  if (token) result.set("X-API-Token", token);
  return result;
}

/**
 * 为 SSE、图片和下载等无法自定义请求头的本机 API URL 添加 access_token。
 * 不带 Token 时原样返回；非 HTTP(S) 或非当前后端 origin 的 URL 不拼接，避免凭据外泄。
 */
export function withApiToken(url: string): string {
  const token = resolveApiToken();
  if (!url || !token) return url;

  try {
    const baseUrl = typeof window !== "undefined" ? window.location.href : undefined;
    const parsed = new URL(url, baseUrl);
    const apiUrl = new URL(getApiBaseUrl());
    if ((parsed.protocol !== "http:" && parsed.protocol !== "https:") || parsed.origin !== apiUrl.origin) {
      return url;
    }
    parsed.searchParams.set("access_token", token);
    return parsed.toString();
  } catch {
    return url;
  }
}

/** 供 SSE、下载链接等非 ApiClient 场景获取当前后端地址 */
export function getApiBaseUrl(): string {
  const resolved = resolveApiBaseUrl();
  if (resolved !== API_BASE_URL) {
    API_BASE_URL = resolved;
  }
  return API_BASE_URL;
}

// 类型定义
export interface RequestOptions extends RequestInit {
  /** 请求超时毫秒数；与调用方 signal 同时生效。 */
  timeoutMs?: number;
}

export interface ApiResponse<T = any> {
  data?: T;
  message?: string;
  error?: string;
}

export interface TaskProgress {
  /** 百分比；后端无法确定总量（如无限爬取）时为 null */
  percent?: number | null;
  current?: number | null;
  total?: number | null;
  /** 进度单位：页 / 个文件 */
  unit?: string | null;
}

export interface Task {
  task_id: string;
  type: string;
  status: 'pending' | 'running' | 'paused' | 'completed' | 'failed' | 'cancelled' | 'unknown';
  message: string;
  group_id?: string | null;
  /** 多群任务（如定时采集）包含的社群 ID 列表 */
  group_ids?: string[] | null;
  result?: any;
  progress?: TaskProgress | null;
  created_at: string;
  updated_at: string;
  started_at?: string | null;
}

export interface TaskCreateResponse {
  task_id: string;
  message: string;
}

export interface LicenseStatus {
  status: 'trial' | 'active' | 'expired' | 'invalid' | 'unlicensed';
  edition: 'trial' | 'personal' | 'pro' | 'team';
  activated_at: string | null;
  expires_at: string | null;
  machine_code: string;
  features: Record<string, boolean | number>;
  grace_days_left: number;
  message: string;
}

export interface SimpleResponse {
  success: boolean;
  message: string;
  [key: string]: unknown;
}

export interface OverviewRevision {
  /** 数据修订号：任务收尾、导入、删除、重置后由后端 +1；没变说明本地数据没动 */
  revision: number;
  /** 正在跑的任务数（pending/running/paused/stopping） */
  active_tasks: number;
}

export interface DatabaseStats {
  configured?: boolean;
  has_local_data?: boolean;
  topic_database: {
    stats: Record<string, number>;
    timestamp_info: {
      total_topics: number;
      oldest_timestamp: string;
      newest_timestamp: string;
      has_data: boolean;
    };
  };
  file_database: {
    stats: Record<string, number>;
  };
}

export interface AppConfig {
  configured: boolean;
  auth: {
    cookie: string;
    group_id: string;
  };
  database: {
    path: string;
  };
  download: {
    dir: string;
  };
}

export interface AppConfigUpdate {
  cookie?: string;
  group_id?: string;
  download_dir?: string;
  database_path?: string;
}

export interface CrawlerRuntimeSettings {
  min_delay: number;
  max_delay: number;
  long_delay_interval: number;
  timestamp_offset_ms: number;
  debug_mode: boolean;
}

export interface DownloaderRuntimeSettings {
  download_interval_min: number;
  download_interval_max: number;
  long_delay_interval: number;
  long_delay_min: number;
  long_delay_max: number;
}

export interface CrawlSettings {
  crawl_interval_min: number;
  crawl_interval_max: number;
  long_sleep_interval_min: number;
  long_sleep_interval_max: number;
  pages_per_batch: number;
  light_sync_days: number;
  auto_save_images: boolean;
}

/**
 * 后台刷新与探测参数（config.toml 的 [runtime] 段）。
 * 间隔单位是毫秒，TTL/冷却单位是秒，与后端 backend/runtime_settings.py 一一对应。
 */
export interface RuntimeSettings {
  ui_pause_when_hidden: boolean;
  ui_revision_active_interval: number;
  ui_revision_idle_interval: number;
  ui_tasks_active_interval: number;
  ui_tasks_idle_interval: number;
  groups_cache_ttl: number;
  groups_failure_ttl: number;
  account_detect_ttl: number;
  account_detect_failure_ttl: number;
  user_refresh_cooldown: number;
  share_request_gate: boolean;
  gate_min_interval: number;
  gate_wait_timeout: number;
  max_platform_tasks: number;
}

export const RUNTIME_SETTING_DEFAULTS: RuntimeSettings = {
  ui_pause_when_hidden: true,
  ui_revision_active_interval: 5000,
  ui_revision_idle_interval: 30000,
  ui_tasks_active_interval: 5000,
  ui_tasks_idle_interval: 30000,
  groups_cache_ttl: 60,
  groups_failure_ttl: 30,
  account_detect_ttl: 300,
  account_detect_failure_ttl: 30,
  user_refresh_cooldown: 5,
  share_request_gate: false,
  gate_min_interval: 3,
  gate_wait_timeout: 3,
  max_platform_tasks: 1,
};

/**
 * [runtime] 各数字项的允许范围，镜像后端 `RUNTIME_SETTING_LIMITS`。
 * 后端对越界值会静默回退成默认值，所以界面必须自己先夹住，否则用户会看到
 * 「保存成功」但值没变。`static_check.py --only defaults` 会逐项比对。
 */
export const RUNTIME_SETTING_LIMITS: Record<string, [number, number]> = {
  ui_revision_active_interval: [2000, 60000],
  ui_revision_idle_interval: [5000, 600000],
  ui_tasks_active_interval: [2000, 60000],
  ui_tasks_idle_interval: [5000, 600000],
  groups_cache_ttl: [0, 3600],
  groups_failure_ttl: [0, 3600],
  account_detect_ttl: [0, 86400],
  account_detect_failure_ttl: [0, 3600],
  user_refresh_cooldown: [0, 120],
  gate_min_interval: [0.5, 60],
  gate_wait_timeout: [0, 30],
  max_platform_tasks: [1, 4],
};

/** 全文检索索引（FTS5）状态：indexed 追上 topics 才算 ready。 */
export interface SearchIndexStatus {
  exists: boolean;
  topics: number;
  indexed: number;
  ready: boolean;
}

/** 群活跃度看板：全部由本地库统计，不产生平台请求。 */
export interface GroupActivitySummary {
  topics: number;
  comments: number;
  comments_in_topics: number;
  likes: number;
  active_days: number;
  avg_topics_per_day: number;
  avg_topics_per_calendar_day: number;
  busiest_day: { date: string; topics: number };
  longest_streak: number;
  current_streak: number;
  digest_ratio: number;
  interaction_per_topic: number;
}

export interface GroupActivityResponse {
  group_id: number;
  days: number;
  range: { start: string; end: string };
  summary: GroupActivitySummary;
  by_month: Array<{ month: string; topics: number }>;
  /** 周一到周日（长度 7） */
  by_weekday: number[];
  /** 0–23 点（长度 24） */
  by_hour: number[];
  top_authors: Array<{ user_id: number; name: string; topics: number; share: number }>;
}

export interface TopicImageStatus {
  topic_id: string;
  total: number;
  local: number;
  network: number;
  enabled: boolean;
  saving: boolean;
  partial: boolean;
  task_id: string | null;
  deduplicated?: boolean;
  deleted?: number;
}

export interface McpPromptInfo {
  project_root: string;
  script_path: string;
  database_path?: string | null;
  python_command: string;
  prompt: string;
}

export interface Topic {
  topic_id: string;
  title: string;
  create_time: string;
  likes_count: number;
  comments_count: number;
  reading_count: number;
  type: string;
  imported_at?: string;
  /** 是否已加入“本地收藏”（仅本地数据库） */
  is_local_favorite?: boolean;
  /** 是否被知识星球平台收藏（来自平台收藏同步缓存） */
  is_platform_favorite?: boolean;
  /** 收藏来源：local / platform / local+platform */
  favorite_source?: 'local' | 'platform' | 'local+platform' | null;
  /** 收藏时间（本地或平台，取其中较晚者用于排序） */
  favorite_time?: string | null;
  image_total?: number;
  image_local_count?: number;
  image_network_count?: number;
  image_save_enabled?: boolean;
  image_save_partial?: boolean;
  image_save_saving?: boolean;
  image_save_task_id?: string | null;
}

export interface TopicsPdfExportRequest {
  group_id: number | string;
  mode?: 'selected' | 'first' | 'all';
  topic_ids?: Array<number | string>;
  count?: number;
  search?: string;
  tag_id?: number | null;
  include_comments?: boolean;
  /** 导出格式：pdf（默认）或 docx */
  format?: 'pdf' | 'docx';
  /** 是否把话题图片嵌入文档；仅 docx 支持，默认关闭 */
  include_images?: boolean;
}

export interface TopicsTableExportRequest {
  group_id: number | string;
  mode: 'selected' | 'first' | 'all';
  topic_ids?: Array<number | string>;
  count?: number;
  search?: string;
  tag_id?: number | null;
}

export interface FileItem {
  file_id: number;
  name: string;
  size: number;
  download_count: number;
  create_time: string;
  download_status: string;
}

export interface FileStatus {
  file_id: number;
  name: string;
  size: number;
  download_status: string;
  local_exists: boolean;
  local_size: number;
  local_path?: string;
  is_complete: boolean;
}

export interface FileStats {
  database_stats: Record<string, number>;
  download_stats: {
    total_files: number;
    downloaded: number;
    pending: number;
    failed: number;
  };
}

export type RefreshTopicResponse =
  | {
      success: true;
      message: string;
      updated_data: {
        likes_count: number;
        comments_count: number;
        reading_count: number;
        readers_count: number;
      };
    }
  | {
      success: false;
      message: string;
    };

export interface PaginatedResponse<T> {
  data: T[];
  pagination: {
    page: number;
    per_page: number;
    total: number;
    pages: number;
  };
}

export interface Group {
  account?: Account;
  group_id: number;
  name: string;
  type: string;
  background_url?: string;
  description?: string;
  create_time?: string;
  subscription_time?: string;
  expiry_time?: string;
  join_time?: string;
  last_active_time?: string;
  status?: string;
  source?: string; // "account" | "local" | "account|local"
  size_bytes?: number; // 本地存储占用大小，单位：字节
  is_trial?: boolean;
  trial_end_time?: string;
  membership_end_time?: string;
  owner?: {
    user_id: number;
    name: string;
    alias?: string;
    avatar_url?: string;
    description?: string;
  };
  statistics?: {
    members?: {
      count: number;
    };
    topics?: {
      topics_count: number;
      answers_count: number;
      digests_count: number;
    };
    files?: {
      count: number;
    };
  };
}

export interface GroupStats {
  group_id: number;
  topics_count: number;
  /** 本地已入库的精华话题数量（平台 digested=true） */
  digest_count?: number;
  users_count: number;
  latest_topic_time?: string;
  earliest_topic_time?: string;
  total_likes: number;
  total_comments: number;
  total_readings: number;
}

export interface GroupTag {
  tag_id: number;
  tag_name: string;
  hid?: string;
  topic_count: number;
  created_at?: string;
}

export interface ExportManifestGroup {
  group_id: string;
  name: string;
  type?: string;
  background_url?: string;
  cover_url?: string;
  cover_image_data_url?: string;
  owner?: {
    user_id?: number;
    name?: string;
    alias?: string;
    avatar_url?: string;
    description?: string;
  };
  statistics?: Record<string, any>;
  members_count?: number;
  topics_count?: number;
  files_count?: number;
  description?: string;
  create_time?: string;
  subscription_time?: string;
  join_time?: string;
  expiry_time?: string;
  last_active_time?: string;
  status?: string;
  is_trial?: boolean;
  trial_end_time?: string;
  membership_end_time?: string;
  directory?: string;
  size_bytes?: number;
}

export interface ExportManifest {
  manifest_version: number;
  app: string;
  export_type: 'single_group' | 'all_output';
  exported_at: string;
  source_root: string;
  data_size_bytes: number;
  groups_count: number;
  groups: ExportManifestGroup[];
}

export interface ImportConflict {
  group_id: string;
  paths: string[];
}

export type ImportStrategy = 'skip' | 'replace' | 'merge';

export interface ImportGroupInfo {
  local: { topics: number; files: number; comments: number };
  incoming: { topics: number; files: number };
  conflict: boolean;
  available_strategies: ImportStrategy[];
  recommended_strategy: ImportStrategy;
}

export type ImportPreviewGroup = ExportManifestGroup & { import_info?: ImportGroupInfo };

export interface ImportCompatibility {
  source_schema: number;
  current_schema: number;
  compatible: boolean;
  note?: string;
}

export interface ImportPreview {
  success: boolean;
  manifest: ExportManifest;
  groups: ImportPreviewGroup[];
  conflicts: ImportConflict[];
  compatibility?: ImportCompatibility;
  can_import: boolean;
}

export interface ImportConfirmResult {
  success: boolean;
  message: string;
  report_id?: string;
  report_path?: string;
  summary?: Record<string, number>;
  manifest: ExportManifest;
  groups: ImportPreviewGroup[];
}

export interface ImportReportSummary {
  report_id: string;
  started_at?: string;
  strategy?: ImportStrategy;
  success?: boolean;
  message?: string;
  summary?: Record<string, number>;
}

export interface ImportProgress {
  status: 'idle' | 'running' | 'success' | 'error';
  percent: number;
  phase: string;
  current: number;
  total: number;
  message: string;
}

export interface ScheduleWindow {
  start: string;
  end: string;
}

export interface ScheduleSettings {
  enabled: boolean;
  windows: ScheduleWindow[];
  interval_min: number;
  interval_max: number;
  group_ids: string[];
  run_crawl: boolean;
  run_download: boolean;
  keep_logs: boolean;
  runs_per_window: number;
  /** 启动时补跑当天已错过且未执行过的时段 */
  catch_up_missed_windows: boolean;
}

export interface ScheduleRunLog {
  at: string;
  window: string;
  result: string;
  lines: string[];
}

export interface ScheduleStatus {
  running: boolean;
  active_window: string | null;
  next_run_at: string | null;
  last_run_at: string | null;
  runs_today: number;
  runs_total: number;
  last_message: string;
  session_runs: number;
  session_done: boolean;
  session_skipped: boolean;
  /** 本次启动补跑过的时段（window@date） */
  catch_up_windows: string[];
  /** 是否仍有错过的时段待补跑（有活跃任务/无群组时置位） */
  catch_up_pending: boolean;
  logs: ScheduleRunLog[];
}

export interface ExportProgress {
  status: 'idle' | 'running' | 'ready' | 'error';
  percent: number;
  phase: string;
  message: string;
  current: number;
  total: number;
  filename?: string;
  mode?: string;
  error?: string | null;
}

export interface ImportReport extends ImportReportSummary {
  finished_at?: string;
  archive?: Record<string, any>;
  groups?: Array<Record<string, any>>;
  errors?: string[];
}

export interface Account {
  id: string;
  name?: string;
  cookie?: string; // 已掩码
  is_default?: boolean;
  created_at?: string;
}

export interface AccountSelf {
  account_id: string;
  uid?: string;
  name?: string;
  avatar_url?: string;
  location?: string;
  user_sid?: string;
  grade?: string;
  fetched_at?: string;
  raw_json?: any;
}

export interface GapCandidate {
  gap_index: number;
  sequence_index: number;
  gap_seconds: number;
  gap_hours: number;
  gap_days: number;
  newer_topic_id?: string | null;
  newer_topic_title?: string;
  newer_topic_time: string;
  older_topic_id?: string | null;
  older_topic_title?: string;
  older_topic_time: string;
  suggested_start_time: string;
  suggested_end_time: string;
  padding_hours: number;
}

export interface GapCandidatesResponse {
  group_id: number;
  has_data: boolean;
  total_topics: number;
  newest_timestamp?: string | null;
  oldest_timestamp?: string | null;
  min_gap_hours: number;
  max_gaps: number;
  padding_hours: number;
  gaps: GapCandidate[];
}

/**
 * 把后端错误响应转成可读文案：FastAPI 的 detail 可能是字符串、
 * 校验错误数组（[{loc, msg}]）或对象；直接 new Error(对象) 只会得到 "[object Object]"。
 */
function formatApiErrorMessage(payload: any, fallback: string): string {
  const detail = payload?.detail ?? payload?.message ?? payload?.error;
  if (detail === undefined || detail === null || detail === '') return fallback;
  if (typeof detail === 'string') return detail;

  if (Array.isArray(detail)) {
    const messages = detail.map((item: any) => {
      if (typeof item === 'string') return item;
      const loc = Array.isArray(item?.loc)
        ? item.loc.filter((part: any) => part !== 'body').join('.')
        : '';
      const msg = item?.msg || item?.message;
      if (!msg) {
        try { return JSON.stringify(item); } catch { return ''; }
      }
      return loc ? `${loc}: ${msg}` : String(msg);
    }).filter(Boolean);
    return messages.length > 0 ? messages.join('；') : fallback;
  }

  if (typeof detail === 'object') {
    const msg = detail.message || detail.msg || detail.error;
    if (typeof msg === 'string' && msg) return msg;
    try { return JSON.stringify(detail); } catch { return fallback; }
  }

  return String(detail);
}

const mergedSignalCleanups = new WeakMap<AbortSignal, () => void>();

/** 合并多个取消信号；全部为空时不创建额外信号。 */
export function mergeAbortSignals(...signals: Array<AbortSignal | null | undefined>): AbortSignal | undefined {
  const available = signals.filter((signal): signal is AbortSignal => Boolean(signal));
  if (available.length === 0) return undefined;
  if (available.length === 1) return available[0];
  if (typeof AbortSignal.any === 'function') return AbortSignal.any(available);

  const controller = new AbortController();
  const abort = () => controller.abort(available.find((signal) => signal.aborted)?.reason);
  const requestSignalCleanup = () => {
    for (const signal of available) signal.removeEventListener('abort', abort);
  };
  available.forEach((signal) => {
    if (signal.aborted) {
      abort();
      return;
    }
    signal.addEventListener('abort', abort, { once: true });
  });
  if (controller.signal.aborted) requestSignalCleanup();
  mergedSignalCleanups.set(controller.signal, requestSignalCleanup);
  return controller.signal;
}

// API客户端类
class ApiClient {
  private baseUrl: string;

  constructor(baseUrl: string = API_BASE_URL) {
    this.baseUrl = baseUrl;
  }

  private async request<T>(
    endpoint: string,
    options: RequestOptions = {}
  ): Promise<T> {
    // 每次请求都重新解析端口，避免 Electron 注入时机导致缓存到旧的 8208 后端
    const effectiveBaseUrl = getApiBaseUrl() || this.baseUrl;
    const url = `${effectiveBaseUrl}${endpoint}`;

    const { timeoutMs, signal, ...fetchOptions } = options;
    // 超时与调用方取消必须同时生效，不能用超时 signal 覆盖调用方 signal。
    const controller = timeoutMs && timeoutMs > 0 ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    const requestSignal = mergeAbortSignals(controller?.signal, signal);
    const headers = withApiTokenHeaders(options.headers);
    if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
    try {
      const response = await fetch(url, {
        ...fetchOptions,
        headers,
        signal: requestSignal,
      });

      if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        throw new Error(formatApiErrorMessage(errorData, `HTTP ${response.status}: ${response.statusText}`));
      }

      return response.json();
    } catch (error) {
      if (controller?.signal.aborted && !signal?.aborted) {
        throw new Error(`请求超时（${Math.round(timeoutMs! / 1000)} 秒），后端可能正忙，请稍后重试`);
      }
      throw error;
    } finally {
      if (timer) clearTimeout(timer);
      if (requestSignal) mergedSignalCleanups.get(requestSignal)?.();
    }
  }

  // 健康检查
  async healthCheck() {
    return this.request('/api/health');
  }

  // 授权相关
  async getLicenseStatus(): Promise<LicenseStatus> {
    return this.request('/api/license/status');
  }

  async getMachineCode(): Promise<{ machine_code: string }> {
    return this.request('/api/license/machine-code');
  }

  async activateLicense(licenseKey: string): Promise<LicenseStatus> {
    return this.request('/api/license/activate', {
      method: 'POST',
      body: JSON.stringify({ license_key: licenseKey }),
    });
  }

  async deactivateLicense(): Promise<LicenseStatus> {
    return this.request('/api/license/deactivate', { method: 'POST' });
  }

  async refreshLicense(): Promise<LicenseStatus> {
    return this.request('/api/license/refresh', { method: 'POST' });
  }

  // 配置相关
  async getConfig(): Promise<AppConfig> {
    return this.request('/api/config');
  }

  async updateConfig(config: AppConfigUpdate) {
    return this.request('/api/config', {
      method: 'POST',
      body: JSON.stringify(config),
    });
  }

  // 数据库统计
  async getDatabaseStats(options: RequestOptions = {}): Promise<DatabaseStats> {
    return this.request('/api/database/stats', options);
  }

  // 全文检索索引（FTS5）：查看某群进度 / 触发重建
  async getSearchIndexStatus(groupId: string): Promise<SearchIndexStatus> {
    return this.request(`/api/groups/${groupId}/search-index/status`);
  }

  async rebuildSearchIndex(groupId: string): Promise<{ task_id: string; message: string }> {
    return this.request(`/api/groups/${groupId}/search-index/rebuild`, { method: 'POST' });
  }

  // 概览指纹：后端内存里的数据修订号 + 活跃任务数，不碰数据库
  async getOverviewRevision(options: RequestOptions = {}): Promise<OverviewRevision> {
    return this.request('/api/overview/revision', options);
  }

  // 群活跃度看板：本地库统计，不产生平台请求
  async getGroupActivity(
    groupId: number | string,
    days: number = 90,
    options: RequestOptions = {},
  ): Promise<GroupActivityResponse> {
    return this.request(`/api/groups/${groupId}/activity?days=${days}`, options);
  }

  // MCP 接入提示词
  async getMcpPrompt(): Promise<McpPromptInfo> {
    return this.request('/api/mcp/prompt');
  }

  // 任务相关
  async getTasks(options: RequestOptions = {}): Promise<Task[]> {
    return this.request('/api/tasks', options);
  }

  async getTask(taskId: string, options: RequestOptions = {}): Promise<Task> {
    return this.request(`/api/tasks/${taskId}`, options);
  }

  async stopTask(taskId: string) {
    return this.request(`/api/tasks/${taskId}/stop`, {
      method: 'POST',
    });
  }

  async pauseTask(taskId: string) {
    return this.request(`/api/tasks/${taskId}/pause`, {
      method: 'POST',
    });
  }

  async resumeTask(taskId: string) {
    return this.request(`/api/tasks/${taskId}/resume`, {
      method: 'POST',
    });
  }

  async getTaskLogHistory(): Promise<{ tasks: Array<{
    task_id: string;
    type?: string;
    message?: string;
    status?: string;
    group_id?: string | null;
    created_at?: string;
    started_at?: string;
    log_count: number;
  }> }> {
    return this.request('/api/task-logs/history');
  }

  async getTaskLogs(
    taskId: string,
    options: RequestOptions = {}
  ): Promise<{ task_id: string; logs: string[] }> {
    return this.request(`/api/tasks/${taskId}/logs`, options);
  }

  async clearHistoricalTaskLogs(): Promise<{ cleared_tasks: number; cleared_logs: number }> {
    return this.request('/api/task-logs/history', { method: 'DELETE' });
  }

  // 爬取相关
  async crawlHistorical(groupId: number | string, pages: number = 10, perPage: number = 20, crawlSettings?: {
    crawlIntervalMin?: number;
    crawlIntervalMax?: number;
    longSleepIntervalMin?: number;
    longSleepIntervalMax?: number;
    pagesPerBatch?: number;
  }): Promise<TaskCreateResponse> {
    return this.request(`/api/crawl/historical/${groupId}`, {
      method: 'POST',
      body: JSON.stringify({
        pages,
        per_page: perPage,
        ...crawlSettings
      }),
    });
  }

  async crawlAll(groupId: number | string, crawlSettings?: {
    crawlIntervalMin?: number;
    crawlIntervalMax?: number;
    longSleepIntervalMin?: number;
    longSleepIntervalMax?: number;
    pagesPerBatch?: number;
  }): Promise<TaskCreateResponse> {
    return this.request(`/api/crawl/all/${groupId}`, {
      method: 'POST',
      body: JSON.stringify(crawlSettings || {}),
    });
  }

  async crawlIncremental(groupId: number | string, pages: number = 10, perPage: number = 20, crawlSettings?: {
    crawlIntervalMin?: number;
    crawlIntervalMax?: number;
    longSleepIntervalMin?: number;
    longSleepIntervalMax?: number;
    pagesPerBatch?: number;
  }): Promise<TaskCreateResponse> {
    return this.request(`/api/crawl/incremental/${groupId}`, {
      method: 'POST',
      body: JSON.stringify({
        pages,
        per_page: perPage,
        ...crawlSettings
      }),
    });
  }

  async crawlLatestUntilComplete(groupId: number | string, crawlSettings?: {
    crawlIntervalMin?: number;
    crawlIntervalMax?: number;
    longSleepIntervalMin?: number;
    longSleepIntervalMax?: number;
    pagesPerBatch?: number;
  }): Promise<TaskCreateResponse> {
    return this.request(`/api/crawl/latest-until-complete/${groupId}`, {
      method: 'POST',
      body: JSON.stringify(crawlSettings || {}),
    });
  }

  async getTopicDetail(topicId: number | string, groupId: number | string, signal?: AbortSignal) {
    // 统一转为字符串，避免大整数在前端被 Number 处理后精度丢失
    const id = String(topicId);
    return this.request(`/api/topics/${id}/${groupId}`, { signal });
  }

  async refreshTopic(topicId: number | string, groupId: number | string): Promise<RefreshTopicResponse> {
    const id = String(topicId);
    return this.request(`/api/topics/${id}/${groupId}/refresh`, {
      method: 'POST',
    });
  }

  // 导出话题为 Markdown：默认 zip（含 assets/ 头像与图片，离线可读）；
  // 传 format='md' 可降级为单文件 .md。
  getTopicMarkdownExportUrl(
    topicId: number | string,
    groupId: number | string,
    fetchArticle: boolean = true,
    format: 'zip' | 'md' = 'zip',
  ): string {
    const id = String(topicId);
    const params = new URLSearchParams({
      fetch_article: fetchArticle ? 'true' : 'false',
      format,
    });
    return withApiToken(`${getApiBaseUrl() || this.baseUrl}/api/topics/${id}/${groupId}/export-md?${params.toString()}`);
  }

  async createTopicsPdfTask(payload: TopicsPdfExportRequest, signal?: AbortSignal): Promise<TaskCreateResponse> {
    return this.request('/api/topics/export-pdf-task', {
      method: 'POST',
      body: JSON.stringify(payload),
      signal,
    });
  }

  getTopicsPdfDownloadUrl(taskId: string): string {
    return withApiToken(`${getApiBaseUrl() || this.baseUrl}/api/pdf-exports/${encodeURIComponent(taskId)}/download`);
  }

  async exportTopicsPdf(payload: TopicsPdfExportRequest, signal?: AbortSignal): Promise<Blob> {
    return this.postForBlob('/api/topics/export-pdf', payload, signal);
  }

  async exportTopicsCsv(payload: TopicsTableExportRequest, signal?: AbortSignal): Promise<Blob> {
    return this.postForBlob('/api/topics/export-csv', payload, signal);
  }

  // PDF/Word/CSV 导出共用：POST JSON 换取二进制流，错误响应统一转成可读文案
  private async postForBlob(path: string, payload: unknown, signal?: AbortSignal): Promise<Blob> {
    const response = await fetch(`${getApiBaseUrl() || this.baseUrl}${path}`, {
      method: 'POST',
      signal,
      headers: withApiTokenHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(payload),
    });
    if (!response.ok) {
      let detail = `HTTP ${response.status}: ${response.statusText}`;
      try {
        const data = await response.json();
        detail = formatApiErrorMessage(data, detail);
      } catch {
        // 非 JSON 错误响应时保留 HTTP 状态描述。
      }
      throw new Error(detail);
    }
    return response.blob();
  }

  async deleteSingleTopic(groupId: number | string, topicId: number | string) {
    return this.request(`/api/topics/${topicId}/${groupId}`, {
      method: 'DELETE',
    });
  }

  // 单个话题采集（测试特殊话题）
  async fetchSingleTopic(groupId: number | string, topicId: number | string, fetchComments: boolean = false) {
    const id = String(topicId);
    const params = new URLSearchParams();
    // 后端默认 fetch_comments=True，必须显式传值，否则默认不抓评论的语义会被覆盖
    params.append('fetch_comments', String(fetchComments));
    const url = `/api/topics/fetch-single/${groupId}/${id}${params.toString() ? '?' + params.toString() : ''}`;
    return this.request(url, { method: 'POST' });
  }

  async fetchTopicComments(groupId: number | string, topicId: number | string): Promise<{ message: string; comments_fetched: number }> {
    return this.request(`/api/topics/${topicId}/${groupId}/fetch-comments`, { method: 'POST' });
  }

  // 获取代理图片URL，解决防盗链问题
  getProxyImageUrl(originalUrl: string, groupId?: string): string {
    if (!originalUrl) return '';
    const params = new URLSearchParams({ url: originalUrl });
    if (groupId) {
      params.append('group_id', groupId);
    }
    return withApiToken(`${getApiBaseUrl() || this.baseUrl}/api/proxy-image?${params.toString()}`);
  }

  // 获取本地缓存图片URL
  getLocalImageUrl(groupId: string, localPath: string): string {
    if (!localPath) return '';
    return withApiToken(`${getApiBaseUrl() || this.baseUrl}/api/groups/${groupId}/images/${encodeURIComponent(localPath)}`);
  }

  // 获取数据库中入库的图片 BLOB URL（image_id 为雪花主键，用字符串避免精度丢失）
  getDbImageUrl(groupId: string, imageId: string | number): string {
    return withApiToken(`${getApiBaseUrl() || this.baseUrl}/api/groups/${groupId}/images/blob/${imageId}`);
  }

  // 话题级图片按需保存；关闭会删除该话题已保存的 BLOB。
  getTopicImageStatus(groupId: number | string, topicId: number | string): Promise<TopicImageStatus> {
    return this.request(`/api/groups/${groupId}/topics/${topicId}/images/status`);
  }

  setTopicImageSave(groupId: number | string, topicId: number | string, enabled: boolean): Promise<TopicImageStatus> {
    return this.request(`/api/groups/${groupId}/topics/${topicId}/images/save`, {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
      timeoutMs: 30_000,
    });
  }

  // 图片入库统计
  async getImageBlobStats(groupId: string): Promise<Record<string, Record<string, number>>> {
    return this.request(`/api/groups/${groupId}/images/blob-stats`);
  }

  // 启动历史图片补入库任务
  async backfillImageBlobs(groupId: string): Promise<{ task_id: string; message: string }> {
    return this.request(`/api/groups/${groupId}/images/backfill`, { method: 'POST' });
  }

  // 重试已标记为不可恢复的图片：清零跳过标记后重新入库
  async retrySkippedImages(groupId: string): Promise<{ message: string; cleared: number }> {
    return this.request(`/api/groups/${groupId}/images/retry-skipped`, { method: 'POST' });
  }

  // 清理已误入库的防盗链占位图
  async cleanPlaceholderBlobs(groupId: string): Promise<{ success: boolean; cleaned: Record<string, number>; total: number }> {
    return this.request(`/api/groups/${groupId}/images/clean-placeholders`, { method: 'POST' });
  }

  // 一键修复：刷新话题图片链接、清理占位图并重新入库
  async repairPlaceholderBlobs(groupId: string): Promise<{ message: string }> {
    return this.request(`/api/groups/${groupId}/images/repair-placeholders`, { method: 'POST' });
  }

  // 获取本地缓存视频URL
  getLocalVideoUrl(groupId: string, videoFilename: string): string {
    if (!videoFilename) return '';
    return withApiToken(`${getApiBaseUrl() || this.baseUrl}/api/groups/${groupId}/videos/${encodeURIComponent(videoFilename)}`);
  }

  // 图片缓存管理
  async getImageCacheInfo(groupId: string): Promise<Record<string, unknown>> {
    return this.request(`/api/cache/images/info/${groupId}`);
  }

  async clearImageCache(groupId: string): Promise<SimpleResponse> {
    return this.request(`/api/cache/images/${groupId}`, {
      method: 'DELETE',
    });
  }

  // 群组相关
  async getGroupInfo(groupId: number | string): Promise<Record<string, unknown>> {
    return this.request(`/api/groups/${groupId}/info`);
  }

  // 文件相关
  async collectFiles(groupId: number | string, mode: 'latest' | 'incremental' = 'incremental'): Promise<TaskCreateResponse> {
    return this.request(`/api/files/collect/${groupId}?mode=${encodeURIComponent(mode)}`, {
      method: 'POST',
    });
  }

  async downloadFiles(groupId: number | string, maxFiles?: number, sortBy: string = 'download_count',
                     downloadInterval: number = 1.0, longSleepInterval: number = 60.0,
                     filesPerBatch: number = 10, downloadIntervalMin?: number,
                     downloadIntervalMax?: number, longSleepIntervalMin?: number,
                     longSleepIntervalMax?: number, timeRange?: {
                       collectMode?: 'latest' | 'range' | 'none';
                       startTime?: string;
                       endTime?: string;
                       lastDays?: number;
                       statusFilter?: string;
                       fileIds?: string[];
                     }): Promise<TaskCreateResponse> {
    const requestBody: any = {
      max_files: maxFiles,
      sort_by: sortBy,
    };

    // 未显式提供的节奏参数一律不发送，让后端回落到 config.toml [crawl]。
    // 固定间隔仅在「随机区间未启用」时才发送。
    if (downloadIntervalMin === undefined) {
      requestBody.download_interval = downloadInterval;
      requestBody.long_sleep_interval = longSleepInterval;
    }
    if (downloadIntervalMin !== undefined) requestBody.download_interval_min = downloadIntervalMin;
    if (downloadIntervalMax !== undefined) requestBody.download_interval_max = downloadIntervalMax;
    if (longSleepIntervalMin !== undefined) requestBody.long_sleep_interval_min = longSleepIntervalMin;
    if (longSleepIntervalMax !== undefined) requestBody.long_sleep_interval_max = longSleepIntervalMax;
    if (filesPerBatch !== undefined) requestBody.files_per_batch = filesPerBatch;

    if (timeRange) {
      if (timeRange.collectMode !== undefined) requestBody.collect_mode = timeRange.collectMode;
      if (timeRange.startTime !== undefined) requestBody.start_time = timeRange.startTime;
      if (timeRange.endTime !== undefined) requestBody.end_time = timeRange.endTime;
      if (timeRange.lastDays !== undefined) requestBody.last_days = timeRange.lastDays;
      if (timeRange.statusFilter !== undefined) requestBody.status_filter = timeRange.statusFilter;
      if (timeRange.fileIds !== undefined) requestBody.file_ids = timeRange.fileIds;
    }

    return this.request(`/api/files/download/${groupId}`, {
      method: 'POST',
      body: JSON.stringify(requestBody),
    });
  }

  async clearFileDatabase(groupId: number | string) {
    return this.request(`/api/files/clear/${groupId}`, {
      method: 'POST',
    });
  }

  async clearTopicDatabase(groupId: number | string) {
    return this.request(`/api/topics/clear/${groupId}`, {
      method: 'POST',
    });
  }

  async getFileStats(groupId: number | string): Promise<FileStats> {
    return this.request(`/api/files/stats/${groupId}`);
  }

  async downloadSingleFile(groupId: number | string, fileId: number, fileName?: string, fileSize?: number, options: RequestOptions = {}): Promise<TaskCreateResponse> {
    const params = new URLSearchParams();
    if (fileName) params.append('file_name', fileName);
    if (fileSize !== undefined) params.append('file_size', fileSize.toString());

    const url = `/api/files/download-single/${groupId}/${fileId}${params.toString() ? '?' + params.toString() : ''}`;
    return this.request(url, {
      method: 'POST',
      ...options,
    });
  }

  async getFileStatus(groupId: number | string, fileId: number, options: RequestOptions = {}): Promise<FileStatus> {
    return this.request(`/api/files/status/${groupId}/${fileId}`, options);
  }

  async checkLocalFileStatus(groupId: number | string, fileName: string, fileSize: number, options: RequestOptions = {}): Promise<Record<string, unknown>> {
    const params = new URLSearchParams({
      file_name: fileName,
      file_size: fileSize.toString(),
    });
    return this.request(`/api/files/check-local/${groupId}?${params}`, options);
  }

  // 数据查询
  async getTopics(page: number = 1, perPage: number = 20, search?: string): Promise<PaginatedResponse<Topic>> {
    const params = new URLSearchParams({
      page: page.toString(),
      per_page: perPage.toString(),
    });
    
    if (search) {
      params.append('search', search);
    }

    const response = await this.request<{topics: Topic[], pagination: any}>(`/api/topics?${params}`);
    return {
      data: response.topics,
      pagination: response.pagination,
    };
  }

  async getFiles(groupId: number | string, page: number = 1, perPage: number = 20, status?: string): Promise<PaginatedResponse<FileItem>> {
    const params = new URLSearchParams({
      page: page.toString(),
      per_page: perPage.toString(),
    });

    if (status) {
      params.append('status', status);
    }

    const response = await this.request<{files: FileItem[], pagination: any}>(`/api/files/${groupId}?${params}`);
    return {
      data: response.files,
      pagination: response.pagination,
    };
  }

  // 群组相关
  async refreshLocalGroups(): Promise<{ success: boolean; count: number; groups: number[]; error?: string }> {
    return this.request('/api/local-groups/refresh', {
      method: 'POST',
    });
  }

  async getGroups(options: RequestOptions = {}): Promise<{groups: Group[], total: number, local_only?: boolean}> {
    return this.request('/api/groups', options);
  }

  /**
   * 用户手动「同步账号信息」：跳过 TTL 立即出网，但受后端 `[runtime] user_refresh_cooldown` 约束。
   * `user_initiated=true` 让后端知道这是人在等，不用排采集闸门。
   */
  async syncGroupsNow(options: RequestOptions = {}): Promise<{groups: Group[], total: number, local_only?: boolean}> {
    return this.request('/api/groups?force=true&user_initiated=true', options);
  }

  /** 只要本地目录群（毫秒级，不触发账号探测），用于社群页冷启动秒开。 */
  async getLocalGroups(options: RequestOptions = {}): Promise<{groups: Group[], total: number, local_only?: boolean}> {
    return this.request('/api/groups?include_remote=false', options);
  }

  /** 单群本地元信息（group_meta.json + 本地库），毫秒级。 */
  async getGroupMeta(groupId: number | string, options: RequestOptions = {}): Promise<Partial<Group>> {
    return this.request(`/api/groups/${groupId}/meta`, options);
  }

  async getGroupTopics(groupId: number | string, page: number = 1, perPage: number = 20, search?: string): Promise<PaginatedResponse<Topic>> {
    // 🧪 调试输出：请求参数
    console.log('[apiClient.getGroupTopics] request params:', { groupId, page, perPage, search });

    const params = new URLSearchParams({
      page: page.toString(),
      per_page: perPage.toString(),
    });

    if (search) {
      params.append('search', search);
    }

    const url = `/api/groups/${groupId}/topics?${params}`;
    const response = await this.request<{topics: Topic[], pagination: any}>(url);

    // 🧪 调试输出：原始返回中的 topic_id（前 10 条）
    try {
      const debugTopics = (response.topics || []).slice(0, 10).map((t: any) => ({
        topic_id: t.topic_id,
        title: t.title,
      }));
      console.log('[apiClient.getGroupTopics] raw response topics (first 10):', debugTopics);
    } catch (e) {
      console.warn('[apiClient.getGroupTopics] debug log failed:', e);
    }

    const result: PaginatedResponse<Topic> = {
      data: response.topics,
      pagination: response.pagination,
    };

    // 🧪 调试输出：返回给调用方的数据结构
    try {
      const offerTopic = (result.data || []).find((t: any) =>
        typeof t.title === 'string' && t.title.startsWith('Offer选择')
      );
      if (offerTopic) {
        console.log('[apiClient.getGroupTopics] Offer topic in result:', {
          topic_id: (offerTopic as any).topic_id,
          title: offerTopic.title,
        });
      } else {
        console.log('[apiClient.getGroupTopics] Offer topic not found in result');
      }
    } catch (e) {
      console.warn('[apiClient.getGroupTopics] debug Offer topic failed:', e);
    }

    return result;
  }

  async getGroupStats(groupId: number | string, options: RequestOptions = {}): Promise<GroupStats> {
    return this.request(`/api/groups/${groupId}/stats`, options);
  }

  getGroupExportUrl(groupId: number | string): string {
    return withApiToken(`${getApiBaseUrl() || this.baseUrl}/api/groups/${groupId}/export`);
  }

  getAllExportUrl(): string {
    return withApiToken(`${getApiBaseUrl() || this.baseUrl}/api/export/all`);
  }

  async startAllExport(signal?: AbortSignal): Promise<{ started: boolean; status: string; filename?: string }> {
    return this.request('/api/export/all/start', { method: 'POST', signal });
  }

  async startGroupsExport(groupIds: Array<number | string>, signal?: AbortSignal): Promise<{ started: boolean; status: string; groups_count?: number }> {
    return this.request('/api/export/groups/start', {
      method: 'POST',
      body: JSON.stringify({ group_ids: groupIds.map(String) }),
      signal,
    });
  }

  async getExportProgress(options: RequestOptions = {}): Promise<ExportProgress> {
    return this.request('/api/export/progress', options);
  }

  async getAllExportProgress(options: RequestOptions = {}): Promise<ExportProgress> {
    return this.getExportProgress(options);
  }

  getExportDownloadUrl(): string {
    return withApiToken(`${getApiBaseUrl() || this.baseUrl}/api/export/download`);
  }

  getAllExportDownloadUrl(): string {
    return this.getExportDownloadUrl();
  }

  async previewImportArchive(file: File, signal?: AbortSignal): Promise<ImportPreview> {
    return this.uploadZip<ImportPreview>('/api/import/preview', file, {}, signal);
  }

  /** 桌面端：按本地路径预览，避免大文件经 HTTP 上传 */
  async previewImportByPath(filePath: string, signal?: AbortSignal): Promise<ImportPreview> {
    return this.request<ImportPreview>('/api/import/preview-path', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: filePath }),
      signal,
    });
  }

  async confirmImportArchive(file: File, strategy: ImportStrategy = 'skip'): Promise<ImportConfirmResult> {
    return this.uploadZip<ImportConfirmResult>('/api/import/confirm', file, {
      'X-Import-Strategy': strategy,
    });
  }

  /** 桌面端：按本地路径导入 */
  async confirmImportByPath(filePath: string, strategy: ImportStrategy = 'skip'): Promise<ImportConfirmResult> {
    return this.request<ImportConfirmResult>('/api/import/confirm-path', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: filePath, strategy }),
    });
  }

  async getImportProgress(): Promise<ImportProgress> {
    return this.request('/api/import/progress');
  }

  async listImportReports(): Promise<{ reports: ImportReportSummary[] }> {
    return this.request('/api/import/reports');
  }

  async getImportReport(reportId: string): Promise<ImportReport> {
    return this.request(`/api/import/reports/${encodeURIComponent(reportId)}`);
  }

  private async uploadZip<T>(endpoint: string, file: File, extraHeaders: Record<string, string> = {}, signal?: AbortSignal): Promise<T> {
    const response = await fetch(`${getApiBaseUrl() || this.baseUrl}${endpoint}`, {
      method: 'POST',
      signal,
      headers: withApiTokenHeaders({
        'Content-Type': 'application/zip',
        'X-Filename': encodeURIComponent(file.name),
        ...extraHeaders,
      }),
      body: file,
    });

    if (!response.ok) {
      const errorData = await response.json().catch(() => ({}));
      const detail = errorData.detail;
      const message = typeof detail === 'string'
        ? detail
        : detail?.message || `HTTP ${response.status}: ${response.statusText}`;
      throw new Error(message);
    }

    return response.json();
  }

  // 获取群组专栏摘要信息
  async getGroupColumnsSummary(groupId: number | string): Promise<{
    has_columns: boolean;
    title: string | null;
    error?: string;
  }> {
    return this.request(`/api/groups/${groupId}/columns/summary`);
  }

  async getGroupTags(groupId: number | string): Promise<{ tags: GroupTag[]; total: number }> {
    return this.request(`/api/groups/${groupId}/tags`);
  }

  async getTagTopics(groupId: number | string, tagId: number, page: number = 1, perPage: number = 20): Promise<PaginatedResponse<Topic>> {
    const params = new URLSearchParams({
      page: page.toString(),
      per_page: perPage.toString(),
    });

    const response = await this.request<{topics: Topic[], pagination: any}>(`/api/groups/${groupId}/tags/${tagId}/topics?${params}`);
    return {
      data: response.topics,
      pagination: response.pagination,
    };
  }

  // ==================== 收藏（本地 ∪ 平台） ====================

  async getFavoriteTopics(groupId: number | string, page: number = 1, perPage: number = 20): Promise<PaginatedResponse<Topic>> {
    const params = new URLSearchParams({
      page: page.toString(),
      per_page: perPage.toString(),
    });

    const response = await this.request<{ topics: Topic[], pagination: any }>(`/api/groups/${groupId}/favorites/topics?${params}`);
    return {
      data: response.topics,
      pagination: response.pagination,
    };
  }

  /** 兼容旧调用名：列表已是「本地 ∪ 平台」合集 */
  async getLocalFavoriteTopics(groupId: number | string, page: number = 1, perPage: number = 20): Promise<PaginatedResponse<Topic>> {
    return this.getFavoriteTopics(groupId, page, perPage);
  }

  async getFavoriteStats(groupId: number | string): Promise<{
    count: number;
    local_count: number;
    platform_count: number;
    platform_last_sync: string | null;
  }> {
    const response = await this.request<{
      count: number;
      local_count: number;
      platform_count: number;
      platform_last_sync: string | null;
    }>(`/api/groups/${groupId}/favorites/count`);
    return {
      count: response.count || 0,
      local_count: response.local_count || 0,
      platform_count: response.platform_count || 0,
      platform_last_sync: response.platform_last_sync ?? null,
    };
  }

  /** 兼容旧调用名：返回收藏合计数量 */
  async getLocalFavoriteCount(groupId: number | string): Promise<number> {
    const stats = await this.getFavoriteStats(groupId);
    return stats.count;
  }

  /** 从知识星球同步平台收藏到本地缓存（只增不减，不会删除本地已有收藏） */
  async syncPlatformFavorites(groupId: number | string): Promise<{
    success: boolean;
    synced: number;
    favorites_count: number;
    platform_last_sync: string | null;
    complete?: boolean;
    guarded?: boolean;
  }> {
    return this.request(`/api/groups/${groupId}/favorites/sync-platform`, { method: 'POST' });
  }

  /** 查询「平台收藏了、本地还没正文」的话题（只读本地库） */
  async getMissingPlatformFavorites(groupId: number | string, limit = 200): Promise<{
    missing_count: number;
    topic_ids: number[];
  }> {
    return this.request(`/api/groups/${groupId}/favorites/missing?limit=${limit}`);
  }

  /** 按正常采集节奏补采缺失的平台收藏正文 */
  async fetchMissingPlatformFavorites(groupId: number | string, limit = 50): Promise<{
    task_id: string;
    message: string;
  }> {
    return this.request(`/api/groups/${groupId}/favorites/fetch-missing`, {
      method: 'POST',
      body: JSON.stringify({ limit }),
    });
  }

  async addLocalFavorite(groupId: number | string, topicId: number | string): Promise<{
    success: boolean;
    favorites_count: number;
    is_local_favorite?: boolean;
    is_platform_favorite?: boolean;
  }> {
    return this.request(`/api/groups/${groupId}/favorites/${topicId}`, { method: 'POST' });
  }

  /** 桌面端取消收藏：本地收藏与平台收藏缓存一起移除，后续同步不会再加回 */
  async removeFavorite(groupId: number | string, topicId: number | string): Promise<{
    success: boolean;
    favorites_count: number;
    is_local_favorite?: boolean;
    is_platform_favorite?: boolean;
  }> {
    return this.request(`/api/groups/${groupId}/favorites/${topicId}`, { method: 'DELETE' });
  }

  // 设置相关
  async getCrawlerSettings(): Promise<CrawlerRuntimeSettings> {
    return this.request('/api/settings/crawler');
  }

  async updateCrawlerSettings(settings: CrawlerRuntimeSettings) {
    return this.request('/api/settings/crawler', {
      method: 'POST',
      body: JSON.stringify(settings),
    });
  }

  async getDownloaderSettings(): Promise<DownloaderRuntimeSettings> {
    return this.request('/api/settings/downloader');
  }

  async updateDownloaderSettings(settings: DownloaderRuntimeSettings) {
    return this.request('/api/settings/downloader', {
      method: 'POST',
      body: JSON.stringify(settings),
    });
  }

  // 定时采集+下载
  async getScheduleSettings(options: RequestOptions = {}): Promise<{
    settings: ScheduleSettings;
    status: ScheduleStatus;
  }> {
    return this.request('/api/settings/schedule', options);
  }

  async updateScheduleSettings(settings: ScheduleSettings): Promise<{
    message: string;
    success: boolean;
    settings: ScheduleSettings;
  }> {
    return this.request('/api/settings/schedule', {
      method: 'POST',
      body: JSON.stringify(settings),
    });
  }

  async runScheduleNow(): Promise<{ task_id: string; message: string; success: boolean }> {
    return this.request('/api/schedule/run-now', { method: 'POST' });
  }

  async skipCurrentScheduleSession(): Promise<{ success: boolean; window: string; message: string }> {
    return this.request('/api/schedule/skip-current', { method: 'POST' });
  }

  async getCrawlSettings(): Promise<CrawlSettings> {
    return this.request('/api/settings/crawl', { timeoutMs: 20_000 });
  }

  async getRuntimeSettings(): Promise<RuntimeSettings> {
    return this.request('/api/settings/runtime', { timeoutMs: 10_000 });
  }

  async updateRuntimeSettings(settings: RuntimeSettings) {
    return this.request('/api/settings/runtime', {
      method: 'POST',
      body: JSON.stringify(settings),
      timeoutMs: 20_000,
    });
  }

  async updateCrawlSettings(settings: CrawlSettings) {
    return this.request('/api/settings/crawl', {
      method: 'POST',
      body: JSON.stringify(settings),
      timeoutMs: 20_000,
    });
  }

  // 账号管理
  async listAccounts(): Promise<{ accounts: Account[] }> {
    return this.request('/api/accounts');
  }

  async createAccount(params: { cookie: string; name?: string }) {
    return this.request('/api/accounts', {
      method: 'POST',
      body: JSON.stringify({
        cookie: params.cookie,
        name: params.name,
      }),
    });
  }

  async deleteAccount(accountId: string) {
    return this.request(`/api/accounts/${accountId}`, {
      method: 'DELETE',
    });
  }

  async assignGroupAccount(groupId: number | string, accountId: string) {
    return this.request(`/api/groups/${groupId}/assign-account`, {
      method: 'POST',
      body: JSON.stringify({ account_id: accountId }),
    });
  }

  async getGroupAccount(groupId: number | string): Promise<{ account: Account | null }> {
    return this.request(`/api/groups/${groupId}/account`);
  }

  // 账号自我信息（/v3/users/self）
  async getAccountSelf(accountId: string): Promise<{ self: AccountSelf | null }> {
    return this.request(`/api/accounts/${accountId}/self`);
  }

  async refreshAccountSelf(accountId: string): Promise<{ self: AccountSelf | null }> {
    return this.request(`/api/accounts/${accountId}/self/refresh`, {
      method: 'POST',
    });
  }

  async getGroupAccountSelf(groupId: number | string): Promise<{ self: AccountSelf | null }> {
    return this.request(`/api/groups/${groupId}/self`);
  }

  async refreshGroupAccountSelf(groupId: number | string): Promise<{ self: AccountSelf | null }> {
    return this.request(`/api/groups/${groupId}/self/refresh`, {
      method: 'POST',
    });
  }
  async crawlByTimeRange(
    groupId: number | string,
    params: {
      startTime?: string;
      endTime?: string;
      lastDays?: number;
      perPage?: number;
      crawlIntervalMin?: number;
      crawlIntervalMax?: number;
      longSleepIntervalMin?: number;
      longSleepIntervalMax?: number;
      pagesPerBatch?: number;
    }
  ): Promise<TaskCreateResponse> {
    return this.request(`/api/crawl/range/${groupId}`, {
      method: 'POST',
      body: JSON.stringify(params || {}),
    });
  }

  async getGroupGapCandidates(
    groupId: number | string,
    params?: {
      minGapHours?: number;
      maxGaps?: number;
      paddingHours?: number;
    }
  ): Promise<GapCandidatesResponse> {
    const query = new URLSearchParams();
    if (params?.minGapHours != null) query.set('min_gap_hours', String(params.minGapHours));
    if (params?.maxGaps != null) query.set('max_gaps', String(params.maxGaps));
    if (params?.paddingHours != null) query.set('padding_hours', String(params.paddingHours));
    const qs = query.toString();
    return this.request(`/api/groups/${groupId}/gap-candidates${qs ? `?${qs}` : ''}`);
  }

  // 删除社群本地数据
  async deleteGroup(groupId: number | string) {
    return this.request(`/api/groups/${groupId}`, {
      method: 'DELETE',
    });
  }

  async deleteAllLocalData() {
    return this.request('/api/local-data/reset', {
      method: 'DELETE',
    });
  }

  // =========================
  // 专栏相关 API
  // =========================

  // 获取群组专栏目录列表
  async getGroupColumns(groupId: number | string, options: RequestOptions = {}): Promise<{
    columns: ColumnInfo[];
    stats: ColumnsStats;
    must_read_count?: number;
  }> {
    return this.request(`/api/groups/${groupId}/columns`, options);
  }

  /** 只取本机标记为「必看」的专栏（服务端过滤，避免前端再筛一遍）。 */
  async getMustReadColumns(groupId: number | string, options: RequestOptions = {}): Promise<{
    columns: ColumnInfo[];
    stats: ColumnsStats;
    must_read_count?: number;
  }> {
    return this.request(`/api/groups/${groupId}/columns?must_read_only=true`, options);
  }

  /** 整体覆盖必看专栏清单；传空数组即清空。 */
  async setMustReadColumns(groupId: number | string, columnIds: Array<number | string>): Promise<{
    success: boolean;
    result: { marked: number; cleared: number; missing: number };
    must_read_columns: ColumnInfo[];
  }> {
    return this.request(`/api/groups/${groupId}/columns/must-read`, {
      method: 'POST',
      body: JSON.stringify({ column_ids: columnIds.map((id) => String(id)) }),
    });
  }

  /** 读取本地已入库的精华主题（平台 marked digested=true 的话题）。 */
  async getGroupDigests(groupId: number | string, page: number = 1, perPage: number = 20): Promise<{
    topics: Topic[];
    pagination: { page: number; per_page: number; total: number; pages: number };
    digest_count: number;
  }> {
    return this.request(`/api/groups/${groupId}/digests?page=${page}&per_page=${perPage}`);
  }

  /** 触发精华主题采集（后台任务，走官方 scope=digests）。 */
  async fetchGroupDigests(groupId: number | string, settings?: DigestFetchSettings): Promise<{
    success: boolean;
    task_id: string;
    message: string;
  }> {
    return this.request(`/api/groups/${groupId}/digests/fetch`, {
      method: 'POST',
      body: JSON.stringify(settings || {}),
    });
  }

  // 获取专栏下的文章列表
  async getColumnTopics(groupId: number | string, columnId: number | string, options: RequestOptions = {}): Promise<{
    column: ColumnInfo;
    topics: ColumnTopic[];
  }> {
    const id = String(columnId);
    return this.request(`/api/groups/${groupId}/columns/${id}/topics`, options);
  }

  // 获取专栏文章详情
  async getColumnTopicDetail(groupId: number | string, topicId: number | string, options: RequestOptions = {}): Promise<ColumnTopicDetail> {
    const id = String(topicId);
    return this.request(`/api/groups/${groupId}/columns/topics/${id}`, options);
  }

  // 导出专栏文章为 Markdown：默认 zip（含 assets/ 头像与图片，离线可读）。
  getColumnTopicMarkdownExportUrl(
    groupId: number | string,
    topicId: number | string,
    format: 'zip' | 'md' = 'zip',
  ): string {
    const id = String(topicId);
    const params = new URLSearchParams({ format });
    return withApiToken(`${getApiBaseUrl() || this.baseUrl}/api/groups/${groupId}/columns/topics/${id}/export-md?${params.toString()}`);
  }

  async getColumnTopicFullComments(groupId: number | string, topicId: number | string): Promise<{
    success: boolean;
    comments: ColumnComment[];
    total: number;
  }> {
    const id = String(topicId);
    return this.request(`/api/groups/${groupId}/columns/topics/${id}/comments`);
  }

  // 采集群组所有专栏内容
  async fetchGroupColumns(groupId: number | string, settings?: ColumnsFetchSettings): Promise<{
    success: boolean;
    task_id: string;
    message: string;
  }> {
    return this.request(`/api/groups/${groupId}/columns/fetch`, {
      method: 'POST',
      body: JSON.stringify(settings || {}),
    });
  }

  // 获取专栏统计信息
  async getColumnsStats(groupId: number | string): Promise<ColumnsStats> {
    return this.request(`/api/groups/${groupId}/columns/stats`);
  }

  // 删除群组所有专栏数据
  async deleteAllColumns(groupId: number | string): Promise<{
    success: boolean;
    message: string;
    deleted: {
      columns_deleted: number;
      topics_deleted: number;
      details_deleted: number;
      images_deleted: number;
      files_deleted: number;
      videos_deleted: number;
      comments_deleted: number;
    };
  }> {
    return this.request(`/api/groups/${groupId}/columns/all`, {
      method: 'DELETE',
    });
  }
}

// 专栏相关类型定义
export interface ColumnInfo {
  column_id: string;
  group_id: number;
  name: string;
  cover_url?: string;
  topics_count: number;
  create_time?: string;
  last_topic_attach_time?: string;
  imported_at?: string;
  /** 本机标记的「必看」专栏（平台接口无此过滤能力） */
  is_must_read?: boolean;
}

export interface ColumnTopic {
  topic_id: string;
  column_id: string;
  group_id: number;
  title?: string;
  text?: string;
  create_time?: string;
  attached_to_column_time?: string;
  imported_at?: string;
  has_detail?: boolean;
}

export interface ColumnTopicDetail {
  topic_id: string;
  group_id: number;
  type?: string;
  title?: string;
  full_text?: string;
  likes_count: number;
  comments_count: number;
  readers_count: number;
  digested: boolean;
  sticky: boolean;
  create_time?: string;
  modify_time?: string;
  raw_json?: string;
  imported_at?: string;
  updated_at?: string;
  owner?: {
    user_id: number;
    name: string;
    alias?: string;
    avatar_url?: string;
    description?: string;
    location?: string;
  };
  // Q&A type content
  question?: {
    text?: string;
    owner?: {
      user_id: number;
      name: string;
      alias?: string;
      avatar_url?: string;
    };
    images?: ColumnImage[];
  };
  answer?: {
    text?: string;
    owner?: {
      user_id: number;
      name: string;
      alias?: string;
      avatar_url?: string;
    };
    images?: ColumnImage[];
  };
  images: ColumnImage[];
  files: ColumnFile[];
  videos: ColumnVideo[];
  comments: ColumnComment[];
}

export interface ColumnImage {
  image_id: number;
  type?: string;
  thumbnail?: { url?: string; width?: number; height?: number };
  large?: { url?: string; width?: number; height?: number };
  original?: { url?: string; width?: number; height?: number; size?: number };
  local_path?: string;
}

export interface ColumnVideo {
  video_id: number;
  size?: number;
  duration?: number;
  cover?: {
    url?: string;
    width?: number;
    height?: number;
    local_path?: string;
  };
  video_url?: string;
  download_status?: string;
  local_path?: string;
  download_time?: string;
}

export interface ColumnFile {
  file_id: number;
  name: string;
  hash?: string;
  size?: number;
  duration?: number;
  download_count?: number;
  create_time?: string;
  download_status?: string;
  local_path?: string;
  download_time?: string;
}

export interface ColumnComment {
  comment_id: number;
  parent_comment_id?: number;
  text?: string;
  create_time?: string;
  likes_count: number;
  rewards_count: number;
  replies_count: number;
  sticky: boolean;
  owner?: {
    user_id: number;
    name: string;
    alias?: string;
    avatar_url?: string;
    location?: string;
  };
  repliee?: {
    user_id: number;
    name: string;
    alias?: string;
    avatar_url?: string;
  };
  images?: Array<{
    image_id?: number;
    type?: string;
    thumbnail?: { url?: string; width?: number; height?: number };
    large?: { url?: string; width?: number; height?: number };
    original?: { url?: string; width?: number; height?: number };
  }>;
  // Nested replies
  replied_comments?: ColumnComment[];
}

export interface ColumnsStats {
  columns_count: number;
  topics_count: number;
  details_count: number;
  images_count: number;
  files_count: number;
  files_downloaded: number;
  videos_count: number;
  videos_downloaded: number;
  comments_count: number;
}

export interface ColumnsFetchSettings {
  crawlIntervalMin?: number;
  crawlIntervalMax?: number;
  longSleepIntervalMin?: number;
  longSleepIntervalMax?: number;
  itemsPerBatch?: number;
  downloadFiles?: boolean;
  downloadVideos?: boolean;
  downloadImages?: boolean;
  /** 兼容旧后端/旧前端字段，语义同 downloadImages */
  cacheImages?: boolean;
  incrementalMode?: boolean;
}

export interface DigestFetchSettings {
  crawlIntervalMin?: number;
  crawlIntervalMax?: number;
  longSleepIntervalMin?: number;
  longSleepIntervalMax?: number;
  itemsPerBatch?: number;
}

// 导出单例实例
export const apiClient = new ApiClient();
export default apiClient;
