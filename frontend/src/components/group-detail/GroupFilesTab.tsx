'use client';

import { Button } from '@/components/ui/button';

interface GroupFilesTabProps {
  localFileCount: number;
  fileStatusCount: number;
  blobStats: Record<string, Record<string, number>> | null;
  onOpenDownload: () => void;
}

export default function GroupFilesTab({
  localFileCount,
  fileStatusCount,
  blobStats,
  onOpenDownload,
}: GroupFilesTabProps) {
  return (
    <div className="space-y-4">
      <div className="grid gap-3 md:grid-cols-3">
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">已索引文件</div>
          <div className="mt-1 text-2xl font-semibold">{localFileCount}</div>
        </div>
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">下载状态记录</div>
          <div className="mt-1 text-2xl font-semibold">{fileStatusCount}</div>
        </div>
        <div className="rounded-lg border bg-white p-4">
          <div className="text-xs text-gray-500">图片入库</div>
          <div className="mt-1 text-sm font-medium">
            {blobStats ? `${Object.keys(blobStats).length} 个数据库` : '未加载'}
          </div>
        </div>
      </div>
      <div className="flex gap-2">
        <Button size="sm" variant="outline" onClick={onOpenDownload}>打开文件下载面板</Button>
      </div>
    </div>
  );
}
