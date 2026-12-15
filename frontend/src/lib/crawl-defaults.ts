/**
 * 采集 / 下载节奏的默认值与允许范围 —— 前端唯一出处。
 *
 * 必须与 `backend/crawl_pacing.py` 的 `CRAWL_SETTING_DEFAULTS` / `CRAWL_SETTING_LIMITS`
 * 保持一致：服务端用它们填未写入 config.toml 的字段并做范围校验，前端用默认值做
 * 「加载完成前的占位值」与「输入框被清空时的兜底」，用范围做输入框的 min/max。
 * 两处一旦分叉，就会出现「界面显示 30 秒、后端实际 300 秒」这种没人能一眼看出的偏差。
 *
 * `scripts/static_check.py --only defaults` 会把这份常量、后端两个常量、`docs/使用手册.md`、
 * `docs/维护手册.md` §4 与 `manual-content.ts` 的参数表放在一起比对，任一处漏改直接 FAIL。
 */
export const CRAWL_DEFAULTS = {
  crawl_interval_min: 5,
  crawl_interval_max: 10,
  long_sleep_interval_min: 300,
  long_sleep_interval_max: 600,
  pages_per_batch: 10,
  light_sync_days: 5,
  auto_save_images: false,
  download_interval_min: 15,
  download_interval_max: 30,
  download_files_per_batch: 10,
} as const;

/**
 * 允许范围，与后端 `CRAWL_SETTING_LIMITS` 逐项对应。
 * 注：下载的长休眠与采集共用 `long_sleep_interval_*`（同一个 config 字段），
 * 所以下载面板的长休眠范围也取这一对。
 */
export const CRAWL_LIMITS = {
  crawl_interval: { min: 0.1, max: 60 },
  long_sleep_interval: { min: 60, max: 7200 },
  pages_per_batch: { min: 5, max: 50 },
  light_sync_days: { min: 1, max: 365 },
  download_interval_min: { min: 1, max: 300 },
  download_interval_max: { min: 1, max: 600 },
  download_files_per_batch: { min: 1, max: 100 },
} as const;

/**
 * 下载设置的三档预设 —— 前端唯一出处（`DownloadSettingsDialog` 的按钮与应用内手册共用）。
 * 每个数字都必须落在 `CRAWL_LIMITS` 内：后端对越界值会静默回退默认值，界面上却提示「已保存」。
 * 历史上「快速」档把长休眠写成 30–60 秒（低于下限 60），点了保存实际没生效。
 */
export const DOWNLOAD_PRESETS = {
  fast: {
    download_interval_min: 15,
    download_interval_max: 30,
    long_sleep_interval_min: 60,
    long_sleep_interval_max: 120,
    download_files_per_batch: 30,
  },
  standard: {
    download_interval_min: 30,
    download_interval_max: 60,
    long_sleep_interval_min: 60,
    long_sleep_interval_max: 180,
    download_files_per_batch: 15,
  },
  safe: {
    download_interval_min: 60,
    download_interval_max: 180,
    long_sleep_interval_min: 180,
    long_sleep_interval_max: 300,
    download_files_per_batch: 5,
  },
} as const;