'use client';

import Link from 'next/link';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Activity, AlertTriangle, ArrowRight, Database, Layers3, RefreshCw, Users, type LucideIcon } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import ProductShell from '@/components/ProductShell';
import { apiClient, DatabaseStats, Group, GroupStats, RUNTIME_SETTING_DEFAULTS, RuntimeSettings, Task } from '@/lib/api';
import { getTaskStatusLabel } from '@/lib/task-utils';
import { createSerialPoller } from '@/lib/serial-poller';

// 概览页刷新节奏：有活跃任务时看数据推进，空闲时只保活。
// 每轮先打 /api/overview/revision（后端内存计数，微秒级、不碰数据库），
// revision 没变就不再去拉 /api/database/stats 和逐群统计。
// 具体间隔与"隐藏时是否暂停"来自 [runtime]（采集中心 → 后台刷新与探测），不再写死在这里。
// 平台侧群列表不参与轮询，只在进页面时探测一次（见 loadRemoteGroups）。
const GROUP_STATS_LIMIT = 8;

function formatDate(value?: string) {
  if (!value) return '暂无数据';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('zh-CN', { hour12: false });
}

function isActiveTask(task: Task) {
  return task.status === 'running' || task.status === 'pending';
}

function StatCard({ icon: Icon, label, value, hint }: {
  icon: LucideIcon;
  label: string;
  value: string | number;
  hint?: string;
}) {
  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between pb-2">
        <CardTitle className="text-sm font-medium">{label}</CardTitle>
        <Icon className="h-4 w-4 text-muted-foreground" />
      </CardHeader>
      <CardContent>
        <div className="text-2xl font-semibold">{value}</div>
        {hint && <p className="mt-1 text-xs text-muted-foreground">{hint}</p>}
      </CardContent>
    </Card>
  );
}

export default function ConsolePage() {
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [retrySignal, setRetrySignal] = useState(0);
  const [stats, setStats] = useState<DatabaseStats | null>(null);
  const [localGroups, setLocalGroups] = useState<Group[]>([]);
  const [remoteGroups, setRemoteGroups] = useState<Group[] | null>(null);
  const [remoteError, setRemoteError] = useState<string | null>(null);
  const [syncingRemote, setSyncingRemote] = useState(false);
  const [groupStats, setGroupStats] = useState<Record<string, GroupStats>>({});
  const [tasks, setTasks] = useState<Task[]>([]);
  const [runtimeSettings, setRuntimeSettings] = useState<RuntimeSettings>(RUNTIME_SETTING_DEFAULTS);

  const activeTaskRef = useRef(false);
  const statsFingerprintRef = useRef<string | null>(null);
  const hasLoadedRef = useRef(false);
  const revisionRef = useRef<number | null>(null);

  /**
   * 只在"值真的变了"时替换设置对象。
   *
   * 踩过的坑：这里直接 `setRuntimeSettings(fetched)` 会让每次拉取都产生新对象引用，
   * 而 effect 的依赖里有 runtimeSettings —— 于是 effect 重跑 → 再拉设置 → 再 setState，
   * 一轮几十次，实测 120 秒打了 18760 次 /api/settings/runtime、9392 次 /api/groups，
   * 把 CPU 拉到 142%，等于把刚治好的空转变成了更凶的空转。
   * 内容相同就返回原对象，Reactivity 才不会被打断成死循环。
   */
  const applyRuntimeSettings = useCallback((value: RuntimeSettings) => {
    setRuntimeSettings((prev) => {
      try {
        return JSON.stringify(prev) === JSON.stringify(value) ? prev : value;
      } catch {
        return value;
      }
    });
  }, []);

  /** 只读本地：数据库统计 + 本地群列表，毫秒级，不触发平台探测。 */
  const loadLocalSnapshot = useCallback(async (signal: AbortSignal, showLoading: boolean) => {
    try {
      const [dbStats, groupResult] = await Promise.all([
        apiClient.getDatabaseStats({ signal, timeoutMs: 12_000 }),
        apiClient.getLocalGroups({ signal, timeoutMs: 8_000 }),
      ]);
      if (signal.aborted) return;
      setStats(dbStats);
      setLocalGroups(groupResult.groups || []);
      setLoadError(null);

      const info = dbStats?.topic_database?.timestamp_info;
      const fingerprint = `${info?.total_topics ?? 0}|${info?.newest_timestamp ?? ''}`;
      // 数据没变就不刷群统计：8 个群各一次本地查询，空闲时没必要重复跑。
      if (fingerprint !== statsFingerprintRef.current) {
        statsFingerprintRef.current = fingerprint;
        const topGroups = (groupResult.groups || []).slice(0, GROUP_STATS_LIMIT);
        const entries = await Promise.all(topGroups.map(async (group) => {
          try {
            const groupStat = await apiClient.getGroupStats(group.group_id, { signal, timeoutMs: 12_000 });
            return [String(group.group_id), groupStat] as const;
          } catch {
            return null;
          }
        }));
        if (!signal.aborted) {
          setGroupStats((previous) => ({
            ...previous,
            ...Object.fromEntries(entries.filter(Boolean) as Array<readonly [string, GroupStats]>),
          }));
        }
      }
      hasLoadedRef.current = true;
    } catch (error) {
      if (signal.aborted) return;
      // 已有本地数据时保留上一次结果，不让一次网络/磁盘抖动清空页面。
      if (!hasLoadedRef.current) {
        setLoadError(error instanceof Error ? error.message : '加载概览数据失败');
      }
    } finally {
      if (!signal.aborted && showLoading) setLoading(false);
    }
  }, []);

  /** 出网探测：进页面时走缓存路径（受后端 TTL 约束），用户点按钮时强制刷新。 */
  const loadRemoteGroups = useCallback(async (signal: AbortSignal, forced = true) => {
    setSyncingRemote(true);
    try {
      const result = forced
        ? await apiClient.syncGroupsNow({ signal, timeoutMs: 12_000 })
        : await apiClient.getGroups({ signal, timeoutMs: 12_000 });
      if (signal.aborted) return;
      setRemoteGroups(result.groups || []);
      setRemoteError(null);
    } catch (error) {
      if (signal.aborted) return;
      setRemoteError(error instanceof Error ? error.message : '账号侧信息同步失败');
    } finally {
      if (!signal.aborted) setSyncingRemote(false);
    }
  }, []);

  /**
   * 指纹轮询：先问后端"数据修订号变了没"。
   * 没变就直接返回——空闲时整夜也只发这一个内存级请求，不碰 SQLite。
   */
  const pollRevision = useCallback(async (signal: AbortSignal) => {
    const info = await apiClient.getOverviewRevision({ signal, timeoutMs: 8_000 });
    if (signal.aborted) return;
    if (info.active_tasks > 0) activeTaskRef.current = true;
    const changed = revisionRef.current === null || info.revision !== revisionRef.current;
    revisionRef.current = info.revision;
    if (!changed && hasLoadedRef.current) return;
    await loadLocalSnapshot(signal, !hasLoadedRef.current);
  }, [loadLocalSnapshot]);

  useEffect(() => {
    hasLoadedRef.current = false;
    statsFingerprintRef.current = null;
    revisionRef.current = null;
    const remoteController = new AbortController();
    let cancelled = false;

    // 刷新参数来自「采集中心 → 后台刷新与探测」（[runtime] 段），保存后无需重启。
    // 必须走 applyRuntimeSettings：内容相同不替换引用，否则 effect 会被自己反复触发。
    void apiClient.getRuntimeSettings()
      .then((value) => {
        if (!cancelled) applyRuntimeSettings(value);
      })
      .catch(() => undefined);

    const dataPoller = createSerialPoller({
      intervalMs: () => (
        activeTaskRef.current
          ? runtimeSettings.ui_revision_active_interval
          : runtimeSettings.ui_revision_idle_interval
      ),
      pauseWhenHidden: runtimeSettings.ui_pause_when_hidden,
      task: (signal) => pollRevision(signal),
      onError: () => undefined,
    });
    const tasksPoller = createSerialPoller({
      intervalMs: () => (
        activeTaskRef.current
          ? runtimeSettings.ui_tasks_active_interval
          : runtimeSettings.ui_tasks_idle_interval
      ),
      pauseWhenHidden: runtimeSettings.ui_pause_when_hidden,
      task: async (signal) => {
        const list = await apiClient.getTasks({ signal, timeoutMs: 12_000 });
        if (signal.aborted) return;
        const sorted = [...list].sort((a, b) =>
          new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
        setTasks(sorted);
        activeTaskRef.current = sorted.some(isActiveTask);
      },
      onError: () => undefined,
    });

    dataPoller.start();
    tasksPoller.start();
    // 进页面补一次账号侧群列表（受后端闸门约束）；失败只降级成提示，不影响本地渲染。
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void loadRemoteGroups(remoteController.signal, false);

    return () => {
      cancelled = true;
      remoteController.abort();
      dataPoller.stop();
      tasksPoller.stop();
    };
  }, [pollRevision, loadRemoteGroups, retrySignal, runtimeSettings, applyRuntimeSettings]);

  const groups = useMemo(() => {
    if (!remoteGroups || remoteGroups.length === 0) return localGroups;
    const nameById = new Map(remoteGroups.map((group) => [String(group.group_id), group]));
    const merged = localGroups.map((group) => {
      const remote = nameById.get(String(group.group_id));
      return remote ? { ...group, name: remote.name || group.name } : group;
    });
    // 本地没有但账号侧有的群（例如尚未采集的群）也展示出来，数量口径与平台一致。
    const localIds = new Set(localGroups.map((group) => String(group.group_id)));
    return [...merged, ...remoteGroups.filter((group) => !localIds.has(String(group.group_id)))];
  }, [localGroups, remoteGroups]);

  const topicCount = stats?.topic_database?.timestamp_info?.total_topics ?? 0;
  const newestTopicTime = stats?.topic_database?.timestamp_info?.newest_timestamp;
  const warnings = useMemo(
    () => tasks.filter((task) => task.result?.latest_topic_warning).slice(0, 5),
    [tasks],
  );
  const groupCountHint = remoteGroups
    ? `账号侧 ${remoteGroups.length} 个 · 本地 ${localGroups.length} 个`
    : `本地 ${localGroups.length} 个 · 账号侧未同步`;

  return (
    <ProductShell
      title="概览"
      description="本地数据、采集任务与异常提醒的统一入口"
      actions={(
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={syncingRemote}
            onClick={() => void loadRemoteGroups(new AbortController().signal)}
          >
            <RefreshCw className={`mr-1 h-4 w-4 ${syncingRemote ? 'animate-spin' : ''}`} />
            {syncingRemote ? '同步中…' : '同步账号信息'}
          </Button>
          <Button asChild size="sm"><Link href="/groups">管理社群</Link></Button>
        </div>
      )}
    >
      {loading ? (
        <div className="rounded-lg border bg-card p-8 text-center text-sm text-muted-foreground">正在加载概览数据...</div>
      ) : loadError ? (
        <div className="rounded-lg border border-destructive/40 bg-destructive/5 p-8 text-center">
          <p className="font-medium text-destructive">概览数据加载失败</p>
          <p className="mt-2 break-words text-sm text-muted-foreground">{loadError}</p>
          <Button className="mt-4" variant="outline" onClick={() => setRetrySignal((value) => value + 1)}>
            重试
          </Button>
        </div>
      ) : (
        <div className="space-y-6">
          {remoteError && (
            <div className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800">
              账号侧信息未同步（{remoteError}），下面展示的是本地数据；点右上角「同步账号信息」重试。
            </div>
          )}
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
            <StatCard icon={Users} label="社群数量" value={groups.length} hint={groupCountHint} />
            <StatCard icon={Layers3} label="本地话题" value={topicCount} hint="所有本地话题库合计" />
            <StatCard icon={Database} label="最新话题时间" value={formatDate(newestTopicTime)} hint="当前本地数据库最新时间" />
            <StatCard icon={Activity} label="近期任务" value={Math.min(tasks.length, 8)} hint={`其中 ${warnings.length} 条存在数据未推进提醒`} />
          </div>

          {warnings.length > 0 && (
            <Card className="border-amber-300 bg-amber-50">
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-amber-800">
                  <AlertTriangle className="h-4 w-4" />
                  数据落库提醒
                </CardTitle>
                <CardDescription className="text-amber-700">
                  最近任务中存在“采集完成但最新话题时间未推进”的情况，建议检查数据来源或重新补采。
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-2">
                {warnings.map((task) => (
                  <div key={task.task_id} className="rounded-md border border-amber-200 bg-white p-2 text-xs">
                    <div className="font-medium">{task.message}</div>
                    <div className="mt-1 text-amber-700">{task.result?.latest_topic_warning}</div>
                  </div>
                ))}
              </CardContent>
            </Card>
          )}

          <div className="grid gap-4 xl:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle>社群数据状态</CardTitle>
                <CardDescription>优先关注“本地最新话题时间”是否停滞</CardDescription>
              </CardHeader>
              <CardContent className="space-y-2">
                {groups.length === 0 && <p className="text-sm text-muted-foreground">暂无社群数据</p>}
                {groups.slice(0, GROUP_STATS_LIMIT).map((group) => {
                  const stat = groupStats[String(group.group_id)];
                  return (
                    <Link
                      key={group.group_id}
                      href={`/group?groupId=${group.group_id}`}
                      className="flex items-center justify-between rounded-lg border p-3 text-sm hover:bg-accent"
                    >
                      <div className="min-w-0">
                        <div className="truncate font-medium">{group.name}</div>
                        <div className="mt-1 text-xs text-muted-foreground">
                          话题 {stat?.topics_count ?? 0} · 最新 {formatDate(stat?.latest_topic_time)}
                        </div>
                      </div>
                      <ArrowRight className="h-4 w-4 text-muted-foreground" />
                    </Link>
                  );
                })}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle>最近任务</CardTitle>
                <CardDescription>查看任务状态与数据推进结果</CardDescription>
              </CardHeader>
              <CardContent className="space-y-2">
                {tasks.length === 0 && <p className="text-sm text-muted-foreground">暂无任务记录</p>}
                {tasks.slice(0, 8).map((task) => (
                  <div key={task.task_id} className="rounded-lg border p-3 text-sm">
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-medium">{task.message}</span>
                      <Badge variant={task.status === 'completed' ? 'default' : task.status === 'failed' ? 'destructive' : 'secondary'}>
                        {getTaskStatusLabel(task.status)}
                      </Badge>
                    </div>
                    <div className="mt-1 text-xs text-muted-foreground">
                      开始时间：{formatDate(task.started_at || task.created_at)}
                    </div>
                    {task.result?.latest_topic_time_after && (
                      <div className="mt-1 text-xs">最新话题：{formatDate(task.result.latest_topic_time_after)}</div>
                    )}
                  </div>
                ))}
              </CardContent>
            </Card>
          </div>
        </div>
      )}
    </ProductShell>
  );
}