'use client';

/**
 * 搜索索引（FTS5）管理卡片。
 *
 * 新采集的话题会自动写索引；老库需要在这里补一次。索引未建时搜索会自动退回
 * LIKE（能搜到但慢），所以这里只需要展示进度 + 给一个重建按钮，不做阻塞式提示。
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { Search } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { apiClient, Group, SearchIndexStatus } from '@/lib/api';
import { toast } from 'sonner';

interface SearchIndexCardProps {
  groups: Group[];
}

export default function SearchIndexCard({ groups }: SearchIndexCardProps) {
  const [statusMap, setStatusMap] = useState<Record<string, SearchIndexStatus>>({});
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const timersRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({});

  const loadOne = useCallback(async (groupId: string) => {
    try {
      const status = await apiClient.getSearchIndexStatus(groupId);
      setStatusMap((prev) => ({ ...prev, [groupId]: status }));
    } catch {
      // 单个群读取失败不影响其它行
    }
  }, []);

  useEffect(() => {
    groups.forEach((group) => void loadOne(String(group.group_id)));
    const timers = timersRef.current;
    return () => {
      Object.values(timers).forEach((timer) => clearTimeout(timer));
    };
  }, [groups, loadOne]);

  const rebuild = async (groupId: string) => {
    setBusy((prev) => ({ ...prev, [groupId]: true }));
    try {
      await apiClient.rebuildSearchIndex(groupId);
      toast.success('索引重建任务已创建，进度可在任务列表查看');
      // 重建是后台任务，隔几秒刷新一次状态即可（1 万条话题通常半分钟内完成）
      let ticks = 0;
      const poll = () => {
        ticks += 1;
        void loadOne(groupId);
        if (ticks < 10) {
          timersRef.current[groupId] = setTimeout(poll, 3000);
        } else {
          setBusy((prev) => ({ ...prev, [groupId]: false }));
        }
      };
      timersRef.current[groupId] = setTimeout(poll, 3000);
    } catch (error) {
      setBusy((prev) => ({ ...prev, [groupId]: false }));
      toast.error(error instanceof Error ? error.message : '创建索引重建任务失败');
    }
  };

  if (groups.length === 0) {
    return null;
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2"><Search className="h-4 w-4" />搜索索引</CardTitle>
        <CardDescription>
          全文检索走本地 FTS5 索引，两个汉字就能命中正文；新采集的话题会自动建索引。
          这里显示历史数据的索引覆盖情况，落后的群点「重建」补一次即可（与采集互斥，采集进行中会提示稍后）。
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {groups.map((group) => {
          const groupId = String(group.group_id);
          const status = statusMap[groupId];
          const ready = status?.ready;
          return (
            <div key={groupId} className="flex flex-wrap items-center gap-3 text-sm">
              <span className="min-w-0 flex-1 truncate">{group.name || groupId}</span>
              <span className="text-xs text-muted-foreground">
                {status ? `${status.indexed}/${status.topics} 条` : '读取中…'}
              </span>
              {status ? (
                ready ? (
                  <Badge variant="secondary">已就绪</Badge>
                ) : (
                  <Badge variant="outline">待补索引</Badge>
                )
              ) : null}
              <Button
                size="sm"
                variant="outline"
                disabled={busy[groupId]}
                onClick={() => void rebuild(groupId)}
              >
                {busy[groupId] ? '重建中…' : '重建'}
              </Button>
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}