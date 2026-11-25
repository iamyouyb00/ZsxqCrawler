'use client';

import { useEffect, useState } from 'react';
import { Database, Download, FileArchive, FileText, FolderOpen, Upload } from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import ExportDialog from '@/components/ExportDialog';
import ImportReportDialog from '@/components/ImportReportDialog';
import ProductShell from '@/components/ProductShell';
import { apiClient, ExportProgress, Group } from '@/lib/api';

export default function DataPage() {
  const [groups, setGroups] = useState<Group[]>([]);
  const [progress, setProgress] = useState<ExportProgress | null>(null);
  const [exportDialogOpen, setExportDialogOpen] = useState(false);
  const [reportDialogOpen, setReportDialogOpen] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [dataDir, setDataDir] = useState('');

  useEffect(() => {
    let cancelled = false;
    apiClient.getGroups().then((result) => { if (!cancelled) setGroups(result.groups || []); }).catch(() => undefined);
    apiClient.getExportProgress().then((result) => { if (!cancelled) setProgress(result); }).catch(() => undefined);

    const electronApi = (window as any).electron;
    if (typeof electronApi?.getDataDir === 'function') {
      electronApi.getDataDir().then((dir: string) => { if (!cancelled) setDataDir(dir || ''); }).catch(() => undefined);
    }
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (!exporting) return;
    const timer = window.setInterval(async () => {
      try {
        const state = await apiClient.getExportProgress();
        setProgress(state);
        if (state.status !== 'running') {
          setExporting(false);
          toast.success('数据导出已完成');
        }
      } catch {
        // 导出状态轮询失败不中断界面。
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [exporting]);

  const startExport = async (mode: 'groups' | 'all', groupIds: number[]) => {
    try {
      setExporting(true);
      if (mode === 'all') await apiClient.startAllExport();
      else await apiClient.startGroupsExport(groupIds);
      toast.success('导出任务已启动');
    } catch (error) {
      setExporting(false);
      toast.error(`启动导出失败: ${error instanceof Error ? error.message : '未知错误'}`);
    }
  };

  return (
    <ProductShell title="数据中心" description="导入、导出、备份、PDF 文档与本地存储管理">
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

        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          <Card>
            <CardHeader><CardTitle className="flex items-center gap-2"><Upload className="h-4 w-4" />导入数据</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              <p className="text-sm text-muted-foreground">导入备份包并在导入前自动创建冲突备份。</p>
              <Button asChild variant="outline" className="w-full"><a href="/groups">前往导入入口</a></Button>
            </CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle className="flex items-center gap-2"><Download className="h-4 w-4" />导出备份</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              <p className="text-sm text-muted-foreground">导出全部数据或选择指定社群。</p>
              <Button variant="outline" className="w-full" onClick={() => setExportDialogOpen(true)}>打开导出窗口</Button>
              {progress?.status === 'ready' && (
                <Button asChild className="w-full"><a href={apiClient.getAllExportUrl()}>下载备份包</a></Button>
              )}
            </CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle className="flex items-center gap-2"><FileText className="h-4 w-4" />PDF 文档</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              <p className="text-sm text-muted-foreground">按选中、前 N 个或全部话题导出 PDF。</p>
              <Button asChild variant="outline" className="w-full"><a href="/groups">前往话题页导出</a></Button>
            </CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle className="flex items-center gap-2"><FileArchive className="h-4 w-4" />导入报告</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              <p className="text-sm text-muted-foreground">查看历史导入新增、合并、替换与失败记录。</p>
              <Button variant="outline" className="w-full" onClick={() => setReportDialogOpen(true)}>查看导入报告</Button>
            </CardContent>
          </Card>
        </div>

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

      <ExportDialog
        open={exportDialogOpen}
        onOpenChange={setExportDialogOpen}
        groups={groups}
        exporting={exporting}
        progress={progress}
        onStart={(mode, ids) => void startExport(mode, ids)}
      />
      <ImportReportDialog open={reportDialogOpen} onOpenChange={setReportDialogOpen} />
    </ProductShell>
  );
}
