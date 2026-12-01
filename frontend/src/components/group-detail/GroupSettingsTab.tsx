'use client';

import { Button } from '@/components/ui/button';
import DebugSettingsDialog from '@/components/DebugSettingsDialog';

interface GroupSettingsTabProps {
  onOpenSchedule: () => void;
  onSaved: () => void;
}

export default function GroupSettingsTab({ onOpenSchedule, onSaved }: GroupSettingsTabProps) {
  return (
    <div className="rounded-lg border bg-white p-4 text-sm">
      <div className="font-medium">定时任务与连接设置</div>
      <p className="mt-1 text-xs text-gray-500">
        配置本群定时策略、每时段采集次数、保留日志，以及与系统相关的连接和目录设置。
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button size="sm" onClick={onOpenSchedule}>定时采集</Button>
        <DebugSettingsDialog onSaved={onSaved} triggerLabel="连接与目录设置" />
      </div>
    </div>
  );
}
