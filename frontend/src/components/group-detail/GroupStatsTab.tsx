'use client';

import { GroupStats } from '@/lib/api';

interface GroupStatsTabProps {
  groupStats: GroupStats | null;
  recentTasks: any[];
}

export default function GroupStatsTab({ groupStats, recentTasks }: GroupStatsTabProps) {
  return (
    <div className="space-y-4">
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">总点赞</div>
          <div className="mt-1 text-xl font-semibold">{groupStats?.total_likes ?? 0}</div>
        </div>
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">总评论</div>
          <div className="mt-1 text-xl font-semibold">{groupStats?.total_comments ?? 0}</div>
        </div>
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">总阅读</div>
          <div className="mt-1 text-xl font-semibold">{groupStats?.total_readings ?? 0}</div>
        </div>
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">用户数</div>
          <div className="mt-1 text-xl font-semibold">{groupStats?.users_count ?? 0}</div>
        </div>
      </div>
      <div className="rounded-lg border bg-white p-4">
        <div className="mb-2 text-sm font-medium">最近任务</div>
        {recentTasks.length === 0 ? (
          <p className="text-xs text-gray-500">暂无任务记录</p>
        ) : (
          <div className="space-y-2">
            {recentTasks.slice(0, 5).map((task: any) => (
              <div key={task.task_id} className="rounded-md border p-2 text-xs">
                <div className="font-medium">{task.message}</div>
                {task.result?.latest_topic_warning && (
                  <div className="mt-1 text-amber-600">{task.result.latest_topic_warning}</div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
