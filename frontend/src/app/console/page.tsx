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
  const [stats, setStats] = useState<DatabaseStats | null>(null);
  const [groups, setGroups] = useState<Group[]>([]);
  const [groupStats, setGroupStats] = useState<Record<string, GroupStats>>({});
  const [tasks, setTasks] = useState<Task[]>([]);

  useEffect(() => {
    let cancelled = false;
    const load = async (showLoading: boolean) => {
      if (showLoading) setLoading(true);
      try {
        const [dbStats, groupResult] = await Promise.all([
          apiClient.getDatabaseStats(),
          apiClient.getGroups(),
        ]);
        if (cancelled) return;
        setStats(dbStats);
        setGroups(groupResult.groups || []);

        const topGroups = (groupResult.groups || []).slice(0, 8);
        const entries = await Promise.all(topGroups.map(async (group) => {
          try {
            const groupStat = await apiClient.getGroupStats(group.group_id);
            return [String(group.group_id), groupStat] as const;
          } catch {
            return null;
          }
        }));
        if (!cancelled) {
          setGroupStats(Object.fromEntries(entries.filter(Boolean) as Array<readonly [string, GroupStats]>));
        }
      } finally {
        if (!cancelled && showLoading) setLoading(false);
      }
    };
    void load(true);
    // 采集完成后统计数据会变化，定时刷新避免概览长期停留在旧时间
    const timer = window.setInterval(() => { void load(false); }, 10000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  // 任务列表与告警单独轮询，避免采集中心新建任务后概览页长期停留在旧数据
  useEffect(() => {
    let cancelled = false;
    const loadTasks = async () => {
      try {
        const list = await apiClient.getTasks();
        if (!cancelled) {
          setTasks([...list].sort((a, b) =>
            new Date(b.created_at).getTime() - new Date(a.created_at).getTime()));
        }
      } catch {
        // 轮询期间短暂网络异常保留上次数据
      }
    };
    void loadTasks();
    const timer = window.setInterval(() => { void loadTasks(); }, 5000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, []);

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
