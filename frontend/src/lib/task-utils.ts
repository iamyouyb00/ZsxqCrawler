import type { Task } from '@/lib/api';

const TASK_TYPE_LABELS: Record<string, string> = {
  crawl_latest: '🆕 获取最新记录',
  crawl_latest_until_complete: '🆕 获取最新记录',
  crawl_historical: '📚 增量爬取历史',
  crawl_all: '🔄 全量爬取',
  crawl_incremental: '📚 增量采集',
  crawl_time_range: '🗓️ 按时间区间爬取',
  collect_files: '📋 收集文件列表',
  download_files: '⬇️ 下载文件',
  download_single_file: '⬇️ 下载单个文件',
  scheduled_cycle: '⏰ 定时采集+下载',
  image_backfill: '🖼️ 图片入库',
  topic_image_save: '话题图片保存',
  pdf_export: '📄 PDF 导出',
  columns_fetch: '📚 专栏采集',
  digest_fetch: '⭐ 精华主题采集',
};

const TASK_STATUS_LABELS: Record<string, string> = {
  pending: '⏳ 等待中',
  running: '🔄 运行中',
  paused: '⏸️ 已暂停',
  completed: '✅ 已完成',
  failed: '❌ 失败',
  cancelled: '⏹ 已停止',
  unknown: '历史记录',
};

export function getTaskTypeLabel(type?: string | null): string {
  if (!type) return '-';
  return TASK_TYPE_LABELS[type] || type;
}

export function getTaskStatusLabel(status?: string | null): string {
  if (!status) return '-';
  return TASK_STATUS_LABELS[status] || status;
}

export interface TaskProgressView {
  /** null 表示总量未知，需展示不确定态进度条 */
  percent: number | null;
  /** 形如 `3/10 页`、`已处理 12 页` */
  detail: string;
}

/** 把后端回报的 current/total 归一化为进度条可直接使用的百分比与说明文案 */
export function getTaskProgressView(task: Task): TaskProgressView {
  const progress = task.progress || {};
  const total = typeof progress.total === 'number' && progress.total > 0 ? progress.total : null;
  const current = typeof progress.current === 'number' ? progress.current : null;
  const unit = progress.unit || '';

  let percent: number | null =
    typeof progress.percent === 'number' ? Math.round(progress.percent) : null;

  if (percent === null && current !== null && total) {
    percent = Math.round((current / total) * 100);
  }
  if (percent === null && task.status === 'pending') percent = 0;

  const detail = current !== null
    ? (total ? `${current}/${total} ${unit}` : `已处理 ${current} ${unit}`)
    : '';

  return { percent, detail };
}
