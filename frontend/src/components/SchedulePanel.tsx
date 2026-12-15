'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { Loader2, Play, Plus, Trash2, Square } from 'lucide-react';

import { apiClient, Group, ScheduleSettings, ScheduleStatus } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { cn } from '@/lib/utils';
import { SCHEDULE_LIMITS } from '@/lib/schedule-defaults';
import { createSerialPoller } from '@/lib/serial-poller';

interface SchedulePanelProps {
  groups?: Group[];
  embedded?: boolean;
}

const DEFAULT_SETTINGS: ScheduleSettings = {
  enabled: false,
  windows: [{ start: '08:00', end: '22:00' }],
  interval_min: 5,
  interval_max: 15,
  group_ids: [],
  run_crawl: true,
  run_download: true,
  keep_logs: true,
  runs_per_window: 1,
  // 与后端默认值一致：启动时补跑当天已错过且未执行过的时段
  catch_up_missed_windows: true,
};

export default function SchedulePanel({ groups: groupsProp, embedded = false }: SchedulePanelProps) {
  const [groups, setGroups] = useState<Group[]>(groupsProp || []);
  const [settings, setSettings] = useState<ScheduleSettings>(DEFAULT_SETTINGS);
  const [status, setStatus] = useState<ScheduleStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [runningNow, setRunningNow] = useState(false);
  const [skippingCurrent, setSkippingCurrent] = useState(false);
  const mountedRef = useRef(true);
  const settingsGenerationRef = useRef(0);
  const statusGenerationRef = useRef(0);
  const mutationGenerationRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);

  const refreshStatus = useCallback(async () => {
    const generation = ++statusGenerationRef.current;
    const isCurrent = () => mountedRef.current && generation === statusGenerationRef.current;
    try {
      const result = await apiClient.getScheduleSettings({ timeoutMs: 12_000 });
      if (isCurrent()) setStatus(result.status);
    } catch {
      // 状态轮询失败时保留最近一次成功结果。
    }
  }, []);

  const load = useCallback(async () => {
    loadControllerRef.current?.abort();
    const controller = new AbortController();
    loadControllerRef.current = controller;
    const settingsGeneration = ++settingsGenerationRef.current;
    const statusGeneration = ++statusGenerationRef.current;
    const isCurrent = () => mountedRef.current
      && !controller.signal.aborted
      && settingsGeneration === settingsGenerationRef.current;
    try {
      const result = await apiClient.getScheduleSettings({ signal: controller.signal, timeoutMs: 12_000 });
      if (!isCurrent()) return;
      setSettings({ ...DEFAULT_SETTINGS, ...result.settings });
      if (statusGeneration === statusGenerationRef.current) setStatus(result.status);
      if (!groupsProp) {
        try {
          const groupData = await apiClient.getGroups({ signal: controller.signal, timeoutMs: 12_000 });
          if (isCurrent()) setGroups(groupData.groups || []);
        } catch {
          // 群组列表加载失败不影响定时配置编辑
        }
      }
    } catch (err) {
      if (isCurrent()) toast.error(`加载定时配置失败: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      if (loadControllerRef.current === controller) loadControllerRef.current = null;
      if (isCurrent()) setLoading(false);
    }
  }, [groupsProp]);

  useEffect(() => {
    mountedRef.current = true;
    void load();
    const statusPoller = createSerialPoller({
      intervalMs: 5_000,
      runImmediately: false,
      task: (signal) => {
        if (loadControllerRef.current) return;
        const generation = ++statusGenerationRef.current;
        return apiClient.getScheduleSettings({ signal, timeoutMs: 12_000 })
          .then((result) => {
            if (!signal.aborted && mountedRef.current && generation === statusGenerationRef.current) {
              setStatus(result.status);
            }
          })
          .catch(() => undefined);
      },
    });
    statusPoller.start();
    return () => {
      mountedRef.current = false;
      statusPoller.stop();
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      settingsGenerationRef.current += 1;
      statusGenerationRef.current += 1;
      mutationGenerationRef.current += 1;
    };
  }, [load]);

  const updateWindow = (index: number, patch: Partial<{ start: string; end: string }>) => {
    setSettings((prev) => ({
      ...prev,
      windows: prev.windows.map((w, i) => (i === index ? { ...w, ...patch } : w)),
    }));
  };

  const toggleGroup = (groupId: string) => {
    setSettings((prev) => ({
      ...prev,
      group_ids: prev.group_ids.includes(groupId)
        ? prev.group_ids.filter((id) => id !== groupId)
        : [...prev.group_ids, groupId],
    }));
  };

  const handleSave = async () => {
    if (settings.interval_min > settings.interval_max) {
      toast.error('随机间隔最小值不能大于最大值');
      return;
    }
    if (!Number.isInteger(settings.runs_per_window) || settings.runs_per_window < 1 || settings.runs_per_window > 100) {
      toast.error('每个时段采集次数需为 1-100 的整数');
      return;
    }
    for (const window of settings.windows) {
      if (!/^\d{2}:\d{2}$/.test(window.start) || !/^\d{2}:\d{2}$/.test(window.end)) {
        toast.error('时间段需为 HH:MM 格式');
        return;
      }
    }
    const generation = ++mutationGenerationRef.current;
    ++settingsGenerationRef.current;
    ++statusGenerationRef.current;
    const isCurrent = () => mountedRef.current && generation === mutationGenerationRef.current;
    setSaving(true);
    try {
      const result = await apiClient.updateScheduleSettings(settings);
      if (!isCurrent()) return;
      setSettings(result.settings);
      const latest = await apiClient.getScheduleSettings({ timeoutMs: 12_000 });
      if (!isCurrent()) return;
      // 保存在途时可能已启动旧状态轮询，保存结果必须使这些响应失效。
      ++statusGenerationRef.current;
      setStatus(latest.status);
      toast.success('定时配置已保存并立即生效');
    } catch (err) {
      if (isCurrent()) toast.error(`保存失败: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      if (isCurrent()) setSaving(false);
    }
  };

  const handleRunNow = async () => {
    const generation = ++mutationGenerationRef.current;
    ++statusGenerationRef.current;
    const isCurrent = () => mountedRef.current && generation === mutationGenerationRef.current;
    setRunningNow(true);
    try {
      const result = await apiClient.runScheduleNow();
      if (!isCurrent()) return;
      toast.success(`定时任务已创建: ${result.task_id}`);
      await refreshStatus();
    } catch (err) {
      if (isCurrent()) toast.error(`触发失败: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      if (isCurrent()) setRunningNow(false);
    }
  };

  const handleSkipCurrent = async () => {
    const generation = ++mutationGenerationRef.current;
    ++settingsGenerationRef.current;
    ++statusGenerationRef.current;
    const isCurrent = () => mountedRef.current && generation === mutationGenerationRef.current;
    setSkippingCurrent(true);
    try {
      const result = await apiClient.skipCurrentScheduleSession();
      if (!isCurrent()) return;
      toast.success(result.message || '已停止本时段采集');
      await load();
    } catch (err) {
      if (isCurrent()) toast.error(`停止失败: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      if (isCurrent()) setSkippingCurrent(false);
    }
  };

  const mutationPending = saving || runningNow || skippingCurrent;

  if (loading) {
    return (
      <div className="flex items-center justify-center py-12 text-sm text-muted-foreground">
        <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载定时配置中...
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className={embedded ? 'px-0 pt-1 pb-3' : undefined}>
          <div className="flex items-center justify-between gap-3">
            <div>
              {!embedded && <CardTitle>定时采集 + 下载</CardTitle>}
              {!embedded && <CardDescription>在每天的多个时间段内，每隔随机几分钟自动采集并下载一次数据。</CardDescription>}
            </div>
            <label className="flex cursor-pointer items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={settings.enabled}
                onChange={(e) => setSettings((prev) => ({ ...prev, enabled: e.target.checked }))}
                className="h-4 w-4 accent-emerald-600"
              />
              <span className={cn(settings.enabled ? 'text-emerald-600 font-medium' : 'text-muted-foreground')}>
                {settings.enabled ? '已启用' : '未启用'}
              </span>
            </label>
          </div>
        </CardHeader>
        <CardContent className={embedded ? 'space-y-5 px-0' : 'space-y-5'}>
          <div className="flex flex-wrap gap-3 rounded-lg border border-border bg-muted/30 p-3 text-xs">
            <span>状态：<Badge variant={status?.running ? 'secondary' : 'outline'}>{status?.running ? '运行中' : '已停止'}</Badge></span>
            <span>当前时段：{status?.active_window || '-'}</span>
            <span>本时段：{status?.active_window
              ? (status?.session_skipped
                  ? '已停止（当日）'
                  : status?.session_done
                    ? `已完成 ${status.session_runs}/${settings.runs_per_window} 次`
                    : `已采集 ${status?.session_runs ?? 0}/${settings.runs_per_window} 次`)
              : '-'}</span>
            <span>下次触发：{status?.next_run_at ? new Date(status.next_run_at).toLocaleString('zh-CN') : '-'}</span>
            <span>今日采集：{status?.runs_today ?? 0} 次</span>
            <span>累计采集：{status?.runs_total ?? 0} 次</span>
            {status?.last_run_at && <span>上次触发：{new Date(status.last_run_at).toLocaleString('zh-CN')}</span>}
            {status?.catch_up_pending && (
              <span className="text-amber-600">有错过的时段待补跑（当前有任务占用或无可用星球）</span>
            )}
            {(status?.catch_up_windows?.length ?? 0) > 0 && (
              <span title={status?.catch_up_windows?.join('、')}>
                启动补跑：{status?.catch_up_windows?.length} 个时段
              </span>
            )}
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <div>
                <Label>每天的时间段</Label>
                <p className="text-xs text-muted-foreground">仅在以下时间段内触发（支持跨午夜，如 22:00-06:00）；每个时段达到配置次数后停止，下次进入自动复位</p>
              </div>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setSettings((prev) => ({ ...prev, windows: [...prev.windows, { start: '20:00', end: '23:00' }] }))}
              >
                <Plus className="mr-1 h-3.5 w-3.5" /> 添加时段
              </Button>
            </div>
            {settings.windows.map((window, index) => (
              <div key={index} className="flex items-center gap-2">
                <Input
                  type="time"
                  value={window.start}
                  onChange={(e) => updateWindow(index, { start: e.target.value })}
                  className="w-32"
                />
                <span className="text-muted-foreground">至</span>
                <Input
                  type="time"
                  value={window.end}
                  onChange={(e) => updateWindow(index, { end: e.target.value })}
                  className="w-32"
                />
                <Button
                  variant="ghost"
                  size="icon"
                  disabled={settings.windows.length <= 1}
                  onClick={() => setSettings((prev) => ({
                    ...prev,
                    windows: prev.windows.filter((_, i) => i !== index),
                  }))}
                >
                  <Trash2 className="h-4 w-4 text-destructive" />
                </Button>
              </div>
            ))}
          </div>

          <div className="space-y-2">
            <Label>随机触发间隔（分钟）</Label>
            <p className="text-xs text-muted-foreground">每次采集前，在最小与最大值之间随机取一个分钟数作为等待时间；本时段达到配置次数后停止，下个时段重新随机。</p>
            <div className="flex items-center gap-3">
              <div className="flex items-center gap-2">
                <span className="text-sm">最小</span>
                <Input
                  type="number"
                  min={SCHEDULE_LIMITS.interval_minutes.min}
                  max={SCHEDULE_LIMITS.interval_minutes.max}
                  value={settings.interval_min}
                  onChange={(e) => setSettings((prev) => ({ ...prev, interval_min: Number(e.target.value) }))}
                  className="w-24"
                />
              </div>
              <div className="flex items-center gap-2">
                <span className="text-sm">最大</span>
                <Input
                  type="number"
                  min={SCHEDULE_LIMITS.interval_minutes.min}
                  max={SCHEDULE_LIMITS.interval_minutes.max}
                  value={settings.interval_max}
                  onChange={(e) => setSettings((prev) => ({ ...prev, interval_max: Number(e.target.value) }))}
                  className="w-24"
                />
              </div>
            </div>
          </div>

          <div className="space-y-2">
            <Label>每个时段采集次数</Label>
            <p className="text-xs text-muted-foreground">进入时段后按上面的随机间隔采集，达到该次数后本时段停止；下个时段自动复位重新采集。</p>
            <div className="flex items-center gap-2">
              <Input
                type="number"
                min={SCHEDULE_LIMITS.runs_per_window.min}
                max={SCHEDULE_LIMITS.runs_per_window.max}
                value={settings.runs_per_window}
                onChange={(e) => setSettings((prev) => ({ ...prev, runs_per_window: Number(e.target.value) }))}
                className="w-24"
              />
              <span className="text-sm text-muted-foreground">次 / 时段</span>
            </div>
          </div>

          <div className="space-y-2">
            <Label>执行动作</Label>
            <div className="flex flex-wrap gap-5">
              <label className="flex cursor-pointer items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={settings.run_crawl}
                  onChange={(e) => setSettings((prev) => ({ ...prev, run_crawl: e.target.checked }))}
                  className="h-4 w-4 accent-emerald-600"
                />
                采集最新数据
              </label>
              <label className="flex cursor-pointer items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={settings.run_download}
                  onChange={(e) => setSettings((prev) => ({ ...prev, run_download: e.target.checked }))}
                  className="h-4 w-4 accent-emerald-600"
                />
                下载文件
              </label>
              <label className="flex cursor-pointer items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={settings.keep_logs}
                  onChange={(e) => setSettings((prev) => ({ ...prev, keep_logs: e.target.checked }))}
                  className="h-4 w-4 accent-emerald-600"
                />
                保留采集日志
              </label>
              <label className="flex cursor-pointer items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={settings.catch_up_missed_windows}
                  onChange={(e) => setSettings((prev) => ({ ...prev, catch_up_missed_windows: e.target.checked }))}
                  className="h-4 w-4 accent-emerald-600"
                />
                启动时补跑错过的时段
              </label>
            </div>
            <div className="space-y-1 text-xs text-muted-foreground">
              <p>· 采集最新数据：每次触发都抓一次平台新话题与评论；关掉后只下文件、不采集，适合只想补下载的场景。</p>
              <p>· 下载文件：把本地库里「待下载」的文件按下载节奏拉下来；关掉后只采集、不占下载带宽。</p>
              <p>· 保留采集日志：失败/跳过的记录只在开启时才写，方便回头查「今天为什么没采到」，日志保留最近一周。</p>
              <p>· 启动时补跑：程序在时段结束之后才启动（例如 21:02 启动、时段是 08:00–09:00）时立即补采一次；每个时段每天最多补跑一次，当天手动停止过的时段不补。</p>
              <p>今日/累计次数只统计成功完成的采集，失败与跳过只记日志。</p>
            </div>
          </div>

          <div className="space-y-2">
            <Label>定时星球（不选则处理全部本地星球）</Label>
            <div className="flex flex-wrap gap-2">
              {groups.length === 0 && <span className="text-sm text-muted-foreground">暂无本地星球</span>}
              {groups.map((group) => {
                const checked = settings.group_ids.includes(String(group.group_id));
                return (
                  <label
                    key={group.group_id}
                    className={cn(
                      'flex cursor-pointer items-center gap-1.5 rounded-full border px-3 py-1 text-xs',
                      checked ? 'border-emerald-500 bg-emerald-500/10 text-emerald-600' : 'border-border text-muted-foreground'
                    )}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleGroup(String(group.group_id))}
                      className="h-3.5 w-3.5 accent-emerald-600"
                    />
                    {group.name}
                  </label>
                );
              })}
            </div>
          </div>

          {settings.keep_logs && (
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <Label>采集日志（最近 {status?.logs?.length ?? 0} 条）</Label>
                <span className="text-xs text-muted-foreground">
                  今日 {status?.runs_today ?? 0} 次 / 累计 {status?.runs_total ?? 0} 次
                </span>
              </div>
              <div className="max-h-64 space-y-2 overflow-y-auto rounded-lg border border-border bg-muted/30 p-3">
                {!status?.logs?.length && (
                  <p className="text-xs text-muted-foreground">暂无采集日志，定时任务执行后会显示在这里。</p>
                )}
                {status?.logs?.map((log, index) => (
                  <div key={`${log.at}-${index}`} className="rounded-md border border-border bg-background/60 p-2 text-xs">
                    <div className="mb-1 flex flex-wrap items-center gap-2 font-medium">
                      <span>{log.at ? new Date(log.at).toLocaleString('zh-CN') : '-'}</span>
                      <Badge variant="outline">{log.window || '-'}</Badge>
                      <span className="text-muted-foreground">{log.result}</span>
                    </div>
                    {log.lines?.length > 0 && (
                      <pre className="mt-1 max-h-32 overflow-y-auto whitespace-pre-wrap break-all font-mono text-[11px] leading-relaxed text-muted-foreground">
                        {log.lines.join('\n')}
                      </pre>
                    )}
                  </div>
                ))}
              </div>
              <p className="text-xs text-muted-foreground">
                成功采集计入今日/累计次数；失败与跳过只记录日志、不计次数，方便排查当天为什么没有采到数据；日志最多保留最近一周。
              </p>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2 border-t border-border pt-4">
            <Button onClick={() => void handleSave()} disabled={mutationPending}>
              {saving ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}
              保存设置
            </Button>
            <Button variant="outline" onClick={() => void handleRunNow()} disabled={mutationPending}>
              {runningNow ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />}
              立即执行一次
            </Button>
            <Button
              variant="destructive"
              onClick={() => void handleSkipCurrent()}
              disabled={mutationPending || !status?.active_window || status?.session_skipped}
            >
              {skippingCurrent ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Square className="mr-1 h-4 w-4" />}
              停止本时段（当日）
            </Button>
            {status?.last_message && (
              <span className="text-xs text-muted-foreground">最近消息：{status.last_message}</span>
            )}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
