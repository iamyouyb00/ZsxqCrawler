/**
 * 定时采集的参数范围 —— 前端唯一出处。
 *
 * 必须与 `backend/schedule_routes.py` 的 `ScheduleSettingsModel` 字段约束一致：
 * `interval_min / interval_max` 为 `ge=1, le=1440`，`runs_per_window` 为 `ge=1, le=100`。
 * 前端的 min/max 只是输入框提示，真正的门禁在后端 Pydantic；两边分叉会让用户
 * 在界面里能填、保存时却报 422。
 *
 * `scripts/static_check.py --only defaults` 会比对这里与后端 `Field(ge=, le=)`。
 */
export const SCHEDULE_LIMITS = {
  interval_minutes: { min: 1, max: 1440 },
  runs_per_window: { min: 1, max: 100 },
} as const;