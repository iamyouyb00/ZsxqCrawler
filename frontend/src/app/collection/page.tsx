'use client';

import Link from 'next/link';
import { ArrowRight, CalendarClock, History, RefreshCw, Timer } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import ProductShell from '@/components/ProductShell';
import TaskPanel from '@/components/TaskPanel';

const QUICK_ACTIONS = [
  { title: '历史采集', desc: '按页数向更早的话题采集', href: '/groups' },
  { title: '增量采集', desc: '从当前衔接点补齐新话题', href: '/groups' },
  { title: '获取最新', desc: '智能抓取最新话题直到完整', href: '/groups' },
  { title: '时间区间采集', desc: '补采指定日期范围内的话题', href: '/groups' },
];

export default function CollectionPage() {
  return (
    <ProductShell title="采集中心" description="手动采集、定时任务与运行日志">
      <div className="space-y-6">
        <Card>
          <CardHeader>
            <CardTitle>快速采集</CardTitle>
            <CardDescription>选择具体群组后执行；采集完成后会自动校验最新话题时间是否推进。</CardDescription>
          </CardHeader>
          <CardContent className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
            {QUICK_ACTIONS.map((item) => (
              <Link key={item.title} href={item.href}>
                <div className="h-full rounded-lg border p-4 transition-colors hover:bg-accent">
                  <div className="font-medium">{item.title}</div>
                  <div className="mt-1 text-xs text-muted-foreground">{item.desc}</div>
                  <div className="mt-3 flex items-center gap-1 text-xs text-primary">
                    前往群组 <ArrowRight className="h-3 w-3" />
                  </div>
                </div>
              </Link>
            ))}
          </CardContent>
        </Card>

        <div className="grid gap-4 xl:grid-cols-3">
          <Card className="xl:col-span-2">
            <CardHeader>
              <CardTitle className="flex items-center gap-2"><History className="h-4 w-4" />任务中心</CardTitle>
              <CardDescription>任务结果中会显示采集后最新话题时间与数据未推进警告。</CardDescription>
            </CardHeader>
            <CardContent><TaskPanel /></CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2"><CalendarClock className="h-4 w-4" />定时任务</CardTitle>
              <CardDescription>定时策略按群组配置。</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="text-sm text-muted-foreground">
                进入群详情页后，可设置每个时段采集次数、保留日志，并可停止当日当前时段。
              </p>
              <Button asChild variant="outline" className="w-full">
                <Link href="/groups"><Timer className="mr-2 h-4 w-4" />配置定时任务</Link>
              </Button>
              <div className="rounded-lg border bg-muted/30 p-3 text-xs text-muted-foreground">
                提示：任务日志中的“最新话题时间未推进”代表采集完成但本地数据没有变新，需要重点排查。
              </div>
            </CardContent>
          </Card>
        </div>
      </div>
    </ProductShell>
  );
}
