'use client';

import { Badge } from '@/components/ui/badge';
import { Group, GroupStats } from '@/lib/api';

interface GroupOverviewTabProps {
  groupStats: GroupStats | null;
  localFileCount: number;
  group: Group | null;
  formatDate: (dateString?: string) => string;
  getStatusBadge: (status?: string) => React.ReactNode;
}

export default function GroupOverviewTab({
  groupStats,
  localFileCount,
  group,
  formatDate,
  getStatusBadge,
}: GroupOverviewTabProps) {
  return (
    <div className="space-y-4">
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">本地话题数</div>
          <div className="mt-1 text-2xl font-semibold text-blue-600">{groupStats?.topics_count ?? 0}</div>
        </div>
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">本地最新话题时间</div>
          <div className="mt-1 text-sm font-medium">{formatDate(groupStats?.latest_topic_time)}</div>
        </div>
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">本地文件数</div>
          <div className="mt-1 text-2xl font-semibold">{localFileCount}</div>
        </div>
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">数据状态</div>
          <div className="mt-1">
            {group?.status ? getStatusBadge(group.status) : <Badge variant="outline">未知</Badge>}
          </div>
        </div>
      </div>
      <div className="rounded-lg border bg-white p-4 text-sm">
        <div className="mb-2 font-medium">数据说明</div>
        <p className="text-xs text-gray-500">
          本地最新话题时间来自当前群话题库。采集任务完成后会检查该时间是否推进，未推进时会在任务结果与日志中提示。
        </p>
      </div>
    </div>
  );
}
