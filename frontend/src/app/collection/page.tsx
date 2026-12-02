'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { toast } from 'sonner';
import { ArrowRight, CalendarClock, History, Loader2, RefreshCw, Timer } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import CollectionPacingCards from '@/components/CollectionPacingCards';
import ProductShell from '@/components/ProductShell';
import SchedulePanel from '@/components/SchedulePanel';
import TaskPanel from '@/components/TaskPanel';
import { apiClient, Group } from '@/lib/api';

type CrawlMode = 'historical' | 'incremental' | 'latest' | 'range';

/** 记住用户上次选择的社群，刷新/重新进入采集中心后继续沿用 */
const LAST_GROUP_STORAGE_KEY = 'zsxq.collection.lastGroupId';

const QUICK_ACTIONS: Array<{
  mode: CrawlMode;
  title: string;
  desc: string;
  icon: typeof History;
}> = [
  { mode: 'historical', title: '历史采集', desc: '按页数向更早的话题采集', icon: History },
  { mode: 'incremental', title: '增量采集', desc: '从当前衔接点补齐新话题', icon: RefreshCw },
  { mode: 'latest', title: '获取最新', desc: '智能抓取最新话题直到完整', icon: ArrowRight },
  { mode: 'range', title: '时间区间采集', desc: '补采最近 7 天的话题', icon: CalendarClock },
];

export default function CollectionPage() {
  const [groups, setGroups] = useState<Group[]>([]);
  const [selectedGroupId, setSelectedGroupId] = useState<string>('');
  const [loadingGroups, setLoadingGroups] = useState(true);
  const [runningMode, setRunningMode] = useState<CrawlMode | null>(null);
  const [scheduleOpen, setScheduleOpen] = useState(false);
  const [taskRefreshSignal, setTaskRefreshSignal] = useState(0);

  useEffect(() => {
    let cancelled = false;
    apiClient.getGroups()
      .then((res) => {
        if (cancelled) return;
        const list = res?.groups || [];
        setGroups(list);
        if (list.length === 0) return;
        const stored = typeof window !== 'undefined'
          ? window.localStorage.getItem(LAST_GROUP_STORAGE_KEY)
          : null;
        const storedExists = stored !== null && list.some((group) => String(group.group_id) === stored);
        setSelectedGroupId(storedExists ? String(stored) : String(list[0].group_id));
      })
      .catch(() => { if (!cancelled) setGroups([]); })
      .finally(() => { if (!cancelled) setLoadingGroups(false); });
    return () => { cancelled = true; };
  }, []);

  const handleSelectGroup = (value: string) => {
    setSelectedGroupId(value);
    if (!value || typeof window === 'undefined') return;
    try {
      window.localStorage.setItem(LAST_GROUP_STORAGE_KEY, value);
    } catch {
      // 隐私模式等写入失败场景可忽略，仅退化为默认选中第一个社群
    }
  };

  const runQuickCrawl = async (mode: CrawlMode) => {
    if (!selectedGroupId) {
      toast.error('请先选择社群，或到「社群管理」接入社群');
      return;
    }
    setRunningMode(mode);
    try {
      const task =
        mode === 'historical'
          ? await apiClient.crawlHistorical(selectedGroupId, 10, 20)
          : mode === 'incremental'
            ? await apiClient.crawlIncremental(selectedGroupId, 10, 20)
            : mode === 'latest'
              ? await apiClient.crawlLatestUntilComplete(selectedGroupId)
              : await apiClient.crawlByTimeRange(selectedGroupId, { lastDays: 7, perPage: 20 });
      toast.success(`已创建采集任务：${(task as { task_id?: string })?.task_id || ''}`);
      setTaskRefreshSignal((prev) => prev + 1);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(`创建任务失败：${msg}`);
    } finally {
      setRunningMode(null);
    }
  };

  return (
    <ProductShell title="采集中心" description="手动采集、定时任务与运行日志">
      <div className="space-y-6">
        <Card>
          <CardHeader>
            <CardTitle>快速采集</CardTitle>
            <CardDescription>选择社群后直接创建采集任务；采集完成后会自动校验最新话题时间是否推进。</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex flex-wrap items-center gap-3">
              <label htmlFor="quick-group" className="text-sm font-medium">目标社群</label>
              <select
                id="quick-group"
                className="h-9 min-w-64 rounded-md border border-input bg-background px-3 text-sm"
                value={selectedGroupId}
                onChange={(e) => handleSelectGroup(e.target.value)}
                disabled={loadingGroups}
              >
                {loadingGroups && <option value="">加载中…</option>}
                {!loadingGroups && groups.length === 0 && <option value="">暂无社群，请先到社群管理接入</option>}
                {groups.map((group) => (
                  <option key={group.group_id} value={group.group_id}>{group.name}</option>
                ))}
              </select>
              <Button asChild variant="link" size="sm" className="h-9">
                <Link href="/groups">管理社群 <ArrowRight className="ml-1 h-3 w-3" /></Link>
              </Button>
            </div>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
              {QUICK_ACTIONS.map((item) => {
                const Icon = item.icon;
                return (
                  <button
                    key={item.mode}
                    type="button"
                    onClick={() => runQuickCrawl(item.mode)}
                    disabled={!selectedGroupId || runningMode !== null}
                    className="h-full rounded-lg border p-4 text-left transition-colors hover:bg-accent disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <div className="flex items-center gap-2 font-medium">
                      {runningMode === item.mode ? <Loader2 className="h-4 w-4 animate-spin" /> : <Icon className="h-4 w-4" />}
                      {item.title}
                    </div>
                    <div className="mt-1 text-xs text-muted-foreground">{item.desc}</div>
                  </button>
                );
              })}
            </div>
          </CardContent>
        </Card>

        <div className="grid gap-4 xl:grid-cols-3">
          <Card className="xl:col-span-2">
            <CardHeader>
              <CardTitle className="flex items-center gap-2"><History className="h-4 w-4" />任务中心</CardTitle>
              <CardDescription>任务结果中会显示采集后最新话题时间与数据未推进警告。</CardDescription>
            </CardHeader>
            <CardContent><TaskPanel refreshSignal={taskRefreshSignal} /></CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2"><CalendarClock className="h-4 w-4" />定时任务</CardTitle>
              <CardDescription>定时策略按群组配置。</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="text-sm text-muted-foreground">
                按群组设置每天多个时段的自动采集与下载、每时段采集次数，并可停止当日当前时段。
              </p>
              <Button variant="outline" className="w-full" onClick={() => setScheduleOpen(true)}>
                <Timer className="mr-2 h-4 w-4" />配置定时任务
              </Button>
              <div className="rounded-lg border bg-muted/30 p-3 text-xs text-muted-foreground">
                提示：任务日志中的“最新话题时间未推进”代表采集完成但本地数据没有变新，需要重点排查。
              </div>
            </CardContent>
          </Card>
        </div>

        <section className="space-y-3">
          <div>
            <h2 className="text-sm font-semibold">采集与下载节奏</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              话题、评论、文件与图片请求的间隔、长休眠、每批页数，以及采集完成后是否自动入库图片（单次最多 300 张）。
            </p>
          </div>
          <CollectionPacingCards />
        </section>
      </div>

      <Dialog open={scheduleOpen} onOpenChange={setScheduleOpen}>
        <DialogContent className="max-h-[85vh] w-[95vw] max-w-3xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>定时采集 + 下载</DialogTitle>
            <DialogDescription>在每天的多个时间段内按随机间隔自动采集并下载数据。</DialogDescription>
          </DialogHeader>
          <SchedulePanel groups={groups} embedded />
        </DialogContent>
      </Dialog>
    </ProductShell>
  );
}
