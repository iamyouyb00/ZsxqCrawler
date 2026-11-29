'use client';

import Link from 'next/link';
import { useEffect, useMemo, useState } from 'react';
import { Activity, AlertTriangle, ArrowRight, Database, Layers3, Users, type LucideIcon } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import ProductShell from '@/components/ProductShell';
import { apiClient, DatabaseStats, Group, GroupStats, Task } from '@/lib/api';
import { getTaskStatusLabel } from '@/lib/task-utils';
import { createSerialPoller } from '@/lib/serial-poller';

function formatDate(value?: string) {
  if (!value) return '暂无数据';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('zh-CN', { hour12: false });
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
  const [groups, setGroups] = useState<Group[]>([]);
  const [groupStats, setGroupStats] = useState<Record<string, GroupStats>>({});
  const [tasks, setTasks] = useState<Task[]>([]);

  useEffect(() => {
    let hasLoaded = false;
    let firstLoad = true;
    setLoading(true);
    setLoadError(null);
    const load = async (signal: AbortSignal, showLoading: boolean) => {
      if (showLoading) setLoading(true);
      try {
        const [dbStats, groupResult] = await Promise.all([
          apiClient.getDatabaseStats({ signal, timeoutMs: 12_000 }),
          apiClient.getGroups({ signal, timeoutMs: 12_000 }),
        ]);
        if (signal.aborted) return;
        setLoadError(null);
        setStats(dbStats);
        setGroups(groupResult.groups || []);
        hasLoaded = true;

        const topGroups = (groupResult.groups || []).slice(0, 8);
        const entries = await Promise.all(topGroups.map(async (group) => {
          try {
            const groupStat = await apiClient.getGroupStats(group.group_id, { signal, timeoutMs: 12_000 });
            return [String(group.group_id), groupStat] as const;
          } catch {
            return null;
          }
        }));
        if (!signal.aborted) {
          const nextGroupStats = Object.fromEntries(
            entries.filter(Boolean) as Array<readonly [string, GroupStats]>
          );
          setGroupStats((previous) => ({ ...previous, ...nextGroupStats }));
        }
      } catch (error) {
        if (signal.aborted) return;
        if (!hasLoaded) {
          setLoadError(error instanceof Error ? error.message : '加载概览数据失败');
        }
        // 已有成功数据时，短暂轮询失败保留最近一次结果。
      } finally {
        if (!signal.aborted && showLoading) setLoading(false);
      }
    };
    const dataPoller = createSerialPoller({
      intervalMs: 10_000,
      task: (signal) => {
        const showLoading = firstLoad;
        firstLoad = false;
        return load(signal, showLoading);
      },
    });
    // 任务列表单独轮询，避免新建任务后概览页长期停留在旧数据。
    const tasksPoller = createSerialPoller({
      intervalMs: 5_000,
      task: async (signal) => {
        const list = await apiClient.getTasks({ signal, timeoutMs: 12_000 });
        if (signal.aborted) return;
        setTasks([...list].sort((a, b) =>
          new Date(b.created_at).getTime() - new Date(a.created_at).getTime()));
      },
    });
    dataPoller.start();
    tasksPoller.start();
    return () => {
      dataPoller.stop();
      tasksPoller.stop();
    };
  }, [retrySignal]);

  const topicCount = stats?.topic_database?.timestamp_info?.total_topics ?? 0;
  const newestTopicTime = stats?.topic_database?.timestamp_info?.newest_timestamp;
  const warnings = useMemo(
    () => tasks.filter((task) => task.result?.latest_topic_warning).slice(0, 5),
    [tasks],
  );

  return (
    <ProductShell
      title="概览"
      description="本地数据、采集任务与异常提醒的统一入口"
      actions={<Button asChild size="sm"><Link href="/groups">管理社群</Link></Button>}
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
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
            <StatCard icon={Users} label="社群数量" value={groups.length} hint="来自账号与本地数据" />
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
                {groups.slice(0, 8).map((group) => {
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
