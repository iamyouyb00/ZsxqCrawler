/**
 * 采集节奏默认值 —— 前端唯一出处。
 *
 * 必须与 `backend/crawl_pacing.py` 的 `CRAWL_SETTING_DEFAULTS` 保持一致：服务端用它填
 * 未写入 config.toml 的字段，前端用它做「加载完成前的占位值」与「输入框被清空时的兜底」。
 * 两处一旦分叉，就会出现「界面显示 2 秒、后端实际 5 秒」这种没人能一眼看出的偏差。
 *
 * `scripts/static_check.py --only defaults` 会把这份常量、后端常量、`docs/使用手册.md`、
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
} as const;