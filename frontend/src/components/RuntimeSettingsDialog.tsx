'use client';

import { useEffect, useState } from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Loader2 } from 'lucide-react';
import { apiClient, RUNTIME_SETTING_DEFAULTS, RUNTIME_SETTING_LIMITS, RuntimeSettings } from '@/lib/api';
import { toast } from 'sonner';

interface RuntimeSettingsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved?: () => void;
}

/** 数字输入保持字符串状态，便于清空重输；保存时再转成数字。 */
type NumericKey =
  | 'ui_revision_active_interval'
  | 'ui_revision_idle_interval'
  | 'ui_tasks_active_interval'
  | 'ui_tasks_idle_interval'
  | 'groups_cache_ttl'
  | 'groups_failure_ttl'
  | 'account_detect_ttl'
  | 'account_detect_failure_ttl'
  | 'user_refresh_cooldown'
  | 'gate_min_interval'
  | 'gate_wait_timeout'
  | 'max_platform_tasks';

const NUMERIC_FIELDS: Array<{ key: NumericKey; label: string; hint: string; step?: number }> = [
  { key: 'ui_revision_active_interval', label: '活跃时指纹间隔（毫秒）', hint: '有任务在跑时多久问一次「数据变了吗」。调小＝进度更跟手；调大＝更省 CPU' },
  { key: 'ui_revision_idle_interval', label: '空闲时指纹间隔（毫秒）', hint: '没有任务时多久问一次。调大＝整夜空转更少；调大过头，任务结束后面板会更晚更新' },
  { key: 'ui_tasks_active_interval', label: '活跃时任务列表间隔（毫秒）', hint: '有任务时任务列表的刷新节奏。调小＝日志滚动更顺；调大＝任务进度看起来一顿一顿的' },
  { key: 'ui_tasks_idle_interval', label: '空闲时任务列表间隔（毫秒）', hint: '没有任务时的刷新节奏。空旷时建议保持 30 秒级，别设到几秒' },
  { key: 'groups_cache_ttl', label: '账号群列表缓存（秒）', hint: '同一 Cookie 的成功结果复用多久。调大＝出网更少；调小＝群里加减后更快看到变化' },
  { key: 'groups_failure_ttl', label: '账号群失败负缓存（秒）', hint: '失败后多久不再重试。调大＝更不容易反复撞限流；调小＝恢复得更快' },
  { key: 'account_detect_ttl', label: '账号探测缓存（秒）', hint: '群→账号映射复用多久。调大＝省请求；调小＝切号后更快识别到新账号' },
  { key: 'account_detect_failure_ttl', label: '账号探测负缓存（秒）', hint: '探测失败后的冷却。调大＝少打扰平台；调小＝Cookie 修好后更快恢复' },
  { key: 'user_refresh_cooldown', label: '手动同步冷却（秒）', hint: '连点「同步账号信息」时的最小间隔。调大＝防手抖连点；调小＝你能更频繁地手动同步' },
  { key: 'gate_min_interval', label: '闸门最小间隔（秒）', hint: '共用闸门时，两次出网至少隔多久。调大＝更像真人；调大过头，页面探测会明显变慢', step: 0.5 },
  { key: 'gate_wait_timeout', label: '闸门最长等待（秒）', hint: '探测最多为让路等多久，超时直接放行。调大＝更严格排队但页面可能等到超时；调小＝响应快、让路少', step: 0.5 },
  { key: 'max_platform_tasks', label: '同时运行的后台出网任务数', hint: '采集/下载/图片入库/收藏补采最多几路并行。设为 1＝排队串行，最不容易被平台限流；调大＝同时跑得快，但多路叠加正是 1059 的主要来源', step: 1 },
];

export default function RuntimeSettingsDialog({ open, onOpenChange, onSaved }: RuntimeSettingsDialogProps) {
  const [values, setValues] = useState<RuntimeSettings>(RUNTIME_SETTING_DEFAULTS);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    apiClient.getRuntimeSettings()
      .then((value) => {
        if (!cancelled) setValues(value);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : '读取后台刷新设置失败');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  const setNumber = (key: NumericKey, raw: string) => {
    setValues((prev) => ({ ...prev, [key]: raw === '' ? 0 : Number(raw) }));
  };

  /** 按后端允许范围夹住每个数字项；返回被夹住的字段名，用于提示用户「不是你填的值」。 */
  const clampValues = (source: RuntimeSettings) => {
    const next = { ...source };
    const adjusted: string[] = [];
    for (const field of NUMERIC_FIELDS) {
      const [lo, hi] = RUNTIME_SETTING_LIMITS[field.key];
      const raw = Number(next[field.key]);
      const clamped = Math.min(Math.max(Number.isFinite(raw) ? raw : lo, lo), hi);
      if (clamped !== raw) {
        next[field.key] = clamped;
        adjusted.push(field.label);
      }
    }
    return { next, adjusted };
  };

  const save = async () => {
    const { next, adjusted } = clampValues(values);
    if (adjusted.length > 0) {
      setValues(next);
      toast.warning(`以下参数超出允许范围，已按边界值修正：${adjusted.join('、')}`, { duration: 6000 });
    }
    setSaving(true);
    setError(null);
    try {
      await apiClient.updateRuntimeSettings(next);
      toast.success('后台刷新设置已保存，已生效');
      onSaved?.();
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存后台刷新设置失败');
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] grid-rows-[auto_minmax(0,1fr)_auto] sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>后台刷新与探测</DialogTitle>
          <DialogDescription>
            这些参数决定「页面多久刷一次」和「后台探测多久出网一次」。保存后立即生效，不需要重启。
            注意单位：间隔是毫秒（1 秒 = 1000 毫秒），缓存与冷却、闸门是秒。间隔调小＝状态更实时但请求更多；调大＝更省，但任务结束后页面会更晚才变。
          </DialogDescription>
        </DialogHeader>

        <div className="min-h-0 space-y-4 overflow-y-auto pr-1">
          {loading ? (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />正在读取…
            </div>
          ) : (
            <>
              <label className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  checked={values.ui_pause_when_hidden}
                  onChange={(event) => setValues((prev) => ({ ...prev, ui_pause_when_hidden: event.target.checked }))}
                />
                <span>
                  窗口隐藏时暂停轮询
                  <span className="block text-xs text-muted-foreground">应用缩到托盘时不再刷新，恢复窗口立即补一次。</span>
                </span>
              </label>

              <div className="grid gap-3 sm:grid-cols-2">
                {NUMERIC_FIELDS.map((field) => (
                  <div key={field.key} className="space-y-1">
                    <Label htmlFor={field.key} className="text-xs">{field.label}</Label>
                    <Input
                      id={field.key}
                      type="number"
                      min={RUNTIME_SETTING_LIMITS[field.key][0]}
                      max={RUNTIME_SETTING_LIMITS[field.key][1]}
                      step={field.step ?? 1}
                      value={String(values[field.key])}
                      onChange={(event) => setNumber(field.key, event.target.value)}
                    />
                    <p className="text-xs text-muted-foreground">{field.hint}</p>
                  </div>
                ))}
              </div>

              <label className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  checked={values.share_request_gate}
                  onChange={(event) => setValues((prev) => ({ ...prev, share_request_gate: event.target.checked }))}
                />
                <span>
                  探测与采集共用出网闸门
                  <span className="block text-xs text-muted-foreground">
                    打开后，后台探测会按「闸门最小间隔」给采集让路；只让最小间隔，不排采集的长休眠，等待超时就放行。
                    用户手动同步不受影响。
                  </span>
                </span>
              </label>

              {error && <p className="text-sm text-destructive">{error}</p>}
            </>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>取消</Button>
          <Button onClick={() => void save()} disabled={loading || saving}>
            {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}
            保存
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}