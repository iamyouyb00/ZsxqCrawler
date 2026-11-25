'use client';

import { useCallback, useEffect, useState } from 'react';
import { Database } from 'lucide-react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import DataOperations from '@/components/DataOperations';
import ProductShell from '@/components/ProductShell';
import { apiClient, ExportProgress, Group } from '@/lib/api';

export default function DataPage() {
  const [groups, setGroups] = useState<Group[]>([]);
  const [progress, setProgress] = useState<ExportProgress | null>(null);
  const [dataDir, setDataDir] = useState('');

  const loadGroups = useCallback(() => {
    apiClient.getGroups().then((result) => setGroups(result.groups || [])).catch(() => undefined);
  }, []);

  useEffect(() => {
    loadGroups();
    apiClient.getExportProgress().then(setProgress).catch(() => undefined);

    const electronApi = (window as any).electron;
    if (typeof electronApi?.getDataDir === 'function') {
      electronApi.getDataDir().then((dir: string) => setDataDir(dir || '')).catch(() => undefined);
    }
  }, [loadGroups]);

  return (
    <ProductShell title="数据中心" description="导入、导出、备份、报告与本地存储管理">
      <div className="space-y-6">
        <div className="grid gap-4 md:grid-cols-3">
          <Card>
            <CardHeader><CardTitle className="text-sm font-medium">数据目录</CardTitle></CardHeader>
            <CardContent className="break-all text-xs text-muted-foreground">{dataDir || '桌面端可见，Web 模式不适用'}</CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle className="text-sm font-medium">导出状态</CardTitle></CardHeader>
            <CardContent className="text-sm">{progress?.status || 'idle'}</CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle className="text-sm font-medium">社群数量</CardTitle></CardHeader>
            <CardContent className="text-2xl font-semibold">{groups.length}</CardContent>
          </Card>
        </div>

        <DataOperations groups={groups} onDataChanged={loadGroups} />

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2"><Database className="h-4 w-4" />存储说明</CardTitle>
            <CardDescription>图片 BLOB、话题库、文件库均保存在当前数据目录下。</CardDescription>
          </CardHeader>
          <CardContent className="text-sm text-muted-foreground">
            重装软件不会自动清除本地数据；如果发现数据目录变化，请先核对“数据目录”路径，再决定是否导入旧备份。
          </CardContent>
        </Card>
      </div>
    </ProductShell>
  );
}
