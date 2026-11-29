'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { Download, FileArchive, Loader2, Trash2, Upload } from 'lucide-react';
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger } from '@/components/ui/alert-dialog';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Progress } from '@/components/ui/progress';
import ImportGroupPreviewCard from './ImportGroupPreviewCard';
import ImportProgressBar from './ImportProgressBar';
import ImportReportDialog from './ImportReportDialog';
import ImportStrategyPicker from './ImportStrategyPicker';
import { apiClient, ExportProgress, Group, ImportPreview, ImportProgress, ImportStrategy } from '@/lib/api';

interface DataOperationsProps {
  groups: Group[];
  onDataChanged?: () => void;
}

const EXPORT_POLL_INTERVAL_MS = 500;
const EXPORT_POLL_TIMEOUT_MS = 10 * 60 * 1000;
const IMPORT_POLL_INTERVAL_MS = 500;

const formatBytes = (bytes?: number) => {
  if (!bytes || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(value >= 10 || index === 0 ? 0 : 1)} ${units[index]}`;
};

const formatDateTime = (dateString?: string) => {
  if (!dateString) return '';
  try {
    return new Date(dateString).toLocaleString('zh-CN');
  } catch {
    return dateString;
  }
};

export default function DataOperations({ groups, onDataChanged }: DataOperationsProps) {
  const [resettingAll, setResettingAll] = useState(false);
  const [exportingAll, setExportingAll] = useState(false);
  const [exportAllProgress, setExportAllProgress] = useState<ExportProgress | null>(null);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importFilePath, setImportFilePath] = useState<string | null>(null);
  const [importPreview, setImportPreview] = useState<ImportPreview | null>(null);
  const [importStrategy, setImportStrategy] = useState<ImportStrategy>('merge');
  const [importProgress, setImportProgress] = useState<ImportProgress | null>(null);
  const [importing, setImporting] = useState(false);
  const [importPreviewing, setImportPreviewing] = useState(false);
  const [importDialogOpen, setImportDialogOpen] = useState(false);
  const [reportDialogOpen, setReportDialogOpen] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);
  const importInputRef = useRef<HTMLInputElement | null>(null);
  const importPollTimerRef = useRef<number | null>(null);
  const importPollGenerationRef = useRef(0);
  const importingRef = useRef(false);
  const exportingRef = useRef(false);
  const exportControllerRef = useRef<AbortController | null>(null);
  const previewGenerationRef = useRef(0);
  const previewControllerRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  const stopImportPolling = useCallback(() => {
    importPollGenerationRef.current += 1;
    if (importPollTimerRef.current !== null) {
      window.clearTimeout(importPollTimerRef.current);
      importPollTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stopImportPolling();
      exportControllerRef.current?.abort();
      previewControllerRef.current?.abort();
      previewGenerationRef.current += 1;
    };
  }, [stopImportPolling]);

  const triggerDownload = (url: string) => {
    const link = document.createElement('a');
    link.href = url;
    link.click();
  };

  const handleStartExport = async (mode: 'groups' | 'all', groupIds: number[]) => {
    if (exportingRef.current) return;
    exportingRef.current = true;
    const controller = new AbortController();
    exportControllerRef.current = controller;
    setExportingAll(true);
    setExportAllProgress(null);
    try {
      const started = mode === 'all'
        ? await apiClient.startAllExport(controller.signal)
        : await apiClient.startGroupsExport(groupIds, controller.signal);
      if (!mountedRef.current || controller.signal.aborted) return;

      // started=false 可能只是后端保留了上次的 ready 包，不能误认为本次导出完成。
      if (!started.started) {
        toast.info('导出包已准备好，本次未自动下载');
        return;
      }
      toast.info('已开始生成导出包，请稍候');

      const deadline = Date.now() + EXPORT_POLL_TIMEOUT_MS;
      const deadlineTimer = window.setTimeout(() => controller.abort(), EXPORT_POLL_TIMEOUT_MS);
      try {
        while (mountedRef.current && !controller.signal.aborted) {
          const remaining = deadline - Date.now();
          if (remaining <= 0) throw new Error('导出轮询超时（10 分钟），请稍后重试');
          const progress = await apiClient.getAllExportProgress({
            signal: controller.signal,
            timeoutMs: remaining,
          });
          if (!mountedRef.current || controller.signal.aborted) return;
          setExportAllProgress(progress);
          if (progress.status === 'ready') {
            triggerDownload(apiClient.getAllExportDownloadUrl());
            toast.success(`导出完成：${progress.filename || '数据包'}`);
            break;
          }
          if (progress.status === 'error') {
            toast.error(`导出失败：${progress.error || progress.message || '未知错误'}`);
            break;
          }
          if (progress.status === 'idle') break;

          const delay = Math.min(EXPORT_POLL_INTERVAL_MS, deadline - Date.now());
          if (delay > 0) {
            await new Promise<void>((resolve, reject) => {
              const onAbort = () => {
                window.clearTimeout(timer);
                reject(new DOMException('Aborted', 'AbortError'));
              };
              const timer = window.setTimeout(() => {
                controller.signal.removeEventListener('abort', onAbort);
                resolve();
              }, delay);
              controller.signal.addEventListener('abort', onAbort, { once: true });
            });
          }
        }
      } finally {
        window.clearTimeout(deadlineTimer);
      }
    } catch (err) {
      if (mountedRef.current && !controller.signal.aborted) {
        toast.error(`导出失败：${err instanceof Error ? err.message : String(err)}`);
      } else if (mountedRef.current && controller.signal.aborted) {
        toast.error('导出轮询超时（10 分钟），请稍后重试');
      }
    } finally {
      if (exportControllerRef.current === controller) exportControllerRef.current = null;
      exportingRef.current = false;
      if (mountedRef.current) setExportingAll(false);
    }
  };

  const handleImportClick = async () => {
    const generation = ++previewGenerationRef.current;
    previewControllerRef.current?.abort();
    const electronApi = (window as any).electron;
    if (electronApi?.selectImportFile) {
      try {
        const filePath = await electronApi.selectImportFile();
        if (!mountedRef.current || generation !== previewGenerationRef.current) return;
        if (!filePath) return;
        if (!String(filePath).toLowerCase().endsWith('.zip')) {
          toast.error('请选择 zip 文件');
          return;
        }
        setImportFilePath(String(filePath));
        setImportFile(null);
        setImportPreview(null);
        setImportError(null);
        setImportPreviewing(true);
        const controller = new AbortController();
        previewControllerRef.current = controller;
        try {
          const preview = await apiClient.previewImportByPath(String(filePath), controller.signal);
          if (!mountedRef.current || generation !== previewGenerationRef.current) return;
          setImportPreview(preview);
          setImportDialogOpen(true);
          if (Array.isArray(preview.conflicts) && preview.conflicts.length > 0) {
            toast.warning('导入包中存在同 ID 社群，可选择跳过、合并或替换');
          }
        } catch (err) {
          if (!mountedRef.current || generation !== previewGenerationRef.current || controller.signal.aborted) return;
          const msg = err instanceof Error ? err.message : String(err);
          setImportError(`读取导入包失败：${msg}`);
          toast.error(`读取导入包失败: ${msg}`, { duration: 8000 });
          setImportFilePath(null);
        } finally {
          if (previewControllerRef.current === controller) previewControllerRef.current = null;
          if (mountedRef.current && generation === previewGenerationRef.current) setImportPreviewing(false);
        }
      } catch (err) {
        if (!mountedRef.current || generation !== previewGenerationRef.current) return;
        const msg = err instanceof Error ? err.message : String(err);
        setImportError(`选择文件失败：${msg}`);
        toast.error(`选择文件失败: ${msg}`, { duration: 8000 });
      }
      return;
    }
    importInputRef.current?.click();
  };

  const handleImportFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const generation = ++previewGenerationRef.current;
    previewControllerRef.current?.abort();
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.zip')) {
      toast.error('请选择 zip 文件');
      return;
    }
    setImportFile(file);
    setImportFilePath(null);
    setImportPreview(null);
    setImportError(null);
    setImportPreviewing(true);
    const controller = new AbortController();
    previewControllerRef.current = controller;
    try {
      const preview = await apiClient.previewImportArchive(file, controller.signal);
      if (!mountedRef.current || generation !== previewGenerationRef.current) return;
      setImportPreview(preview);
      setImportDialogOpen(true);
      if (Array.isArray(preview.conflicts) && preview.conflicts.length > 0) {
        toast.warning('导入包中存在同 ID 社群，可选择跳过、合并或替换');
      }
    } catch (err) {
      if (!mountedRef.current || generation !== previewGenerationRef.current || controller.signal.aborted) return;
      const msg = err instanceof Error ? err.message : String(err);
      setImportError(`读取导入包失败：${msg}`);
      toast.error(`读取导入包失败: ${msg}`, { duration: 8000 });
      setImportFile(null);
    } finally {
      if (previewControllerRef.current === controller) previewControllerRef.current = null;
      if (mountedRef.current && generation === previewGenerationRef.current) setImportPreviewing(false);
    }
  };

  const handleConfirmImport = async () => {
    if ((!importFile && !importFilePath) || importingRef.current || importing || !importPreview?.can_import) return;
    importingRef.current = true;
    setImporting(true);
    setImportProgress(null);

    // 使用递归 setTimeout，确保上一次进度请求结束后才发起下一次，避免轮询重入。
    const generation = ++importPollGenerationRef.current;
    let stopped = false;
    const pollImportProgress = async () => {
      importPollTimerRef.current = null;
      if (stopped || generation !== importPollGenerationRef.current || !mountedRef.current) return;

      try {
        const progress = await apiClient.getImportProgress();
        if (stopped || generation !== importPollGenerationRef.current || !mountedRef.current) return;
        setImportProgress(progress);
        if (progress.status !== 'success' && progress.status !== 'error') {
          importPollTimerRef.current = window.setTimeout(() => void pollImportProgress(), IMPORT_POLL_INTERVAL_MS);
        }
      } catch {
        // 轮询期间短暂网络异常不中断导入。
        if (!stopped && generation === importPollGenerationRef.current && mountedRef.current) {
          importPollTimerRef.current = window.setTimeout(() => void pollImportProgress(), IMPORT_POLL_INTERVAL_MS);
        }
      }
    };
    importPollTimerRef.current = window.setTimeout(() => void pollImportProgress(), IMPORT_POLL_INTERVAL_MS);

    try {
      const result = importFilePath
        ? await apiClient.confirmImportByPath(importFilePath, importStrategy)
        : await apiClient.confirmImportArchive(importFile!, importStrategy);
      if (!mountedRef.current || stopped) return;
      toast.success(`${result.message || '导入成功'}${result.report_path ? `；报告：${result.report_path}` : ''}`, { duration: 8000 });
      setImportDialogOpen(false);
      setImportFile(null);
      setImportFilePath(null);
      setImportPreview(null);
      setReportDialogOpen(true);
      onDataChanged?.();
    } catch (err) {
      if (!mountedRef.current || stopped) return;
      const msg = err instanceof Error ? err.message : String(err);
      setImportError(`导入失败：${msg}`);
      toast.error(`导入失败: ${msg}`, { duration: 8000 });
    } finally {
      stopped = true;
      stopImportPolling();
      importingRef.current = false;
      if (mountedRef.current) setImporting(false);
    }
  };

  const handleDeleteAll = async () => {
    if (resettingAll) return;
    setResettingAll(true);
    try {
      const res = await apiClient.deleteAllLocalData() as { success?: boolean; message?: string };
      if (res.success === false) throw new Error(res.message || '重置失败');
      toast.success(res.message || '已重置为初始状态');
      onDataChanged?.();
      window.setTimeout(() => { window.location.href = '/console'; }, 800);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(`删除全部失败: ${msg}`);
    } finally {
      setResettingAll(false);
    }
  };

  return (
    <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
      <Card>
        <CardHeader><CardTitle className="flex items-center gap-2"><Upload className="h-4 w-4" />导入数据</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm text-muted-foreground">导入备份包，支持同 ID 社群跳过、合并或替换。</p>
          <input
            ref={importInputRef}
            type="file"
            accept=".zip,application/zip"
            className="sr-only"
            onChange={(e) => void handleImportFileChange(e)}
          />
          <Button variant="outline" className="w-full" onClick={() => void handleImportClick()} disabled={importPreviewing || importing}>
            {importPreviewing ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Upload className="mr-2 h-4 w-4" />}
            {importPreviewing ? '读取清单中...' : '选择备份包导入'}
          </Button>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle className="flex items-center gap-2"><Download className="h-4 w-4" />导出备份</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm text-muted-foreground">导出全部或指定社群数据。</p>
          <Button variant="outline" className="w-full" onClick={() => {
            const ids = groups.map((g) => g.group_id);
            void handleStartExport(ids.length ? 'groups' : 'all', ids);
          }} disabled={exportingAll}>
            {exportingAll ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Download className="mr-2 h-4 w-4" />}
            {exportingAll ? `导出中 ${exportAllProgress?.percent ?? 0}%` : '导出全部社群'}
          </Button>
          {exportingAll && (
            <div className="space-y-1.5">
              <div className="flex justify-between text-xs"><span>{exportAllProgress?.phase || '准备导出'}</span><span>{exportAllProgress?.percent ?? 0}%</span></div>
              <Progress value={exportAllProgress?.percent ?? 0} />
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle className="flex items-center gap-2"><FileArchive className="h-4 w-4" />导入报告</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm text-muted-foreground">查看历史导入新增、合并、替换与失败记录。</p>
          <Button variant="outline" className="w-full" onClick={() => setReportDialogOpen(true)}>查看导入报告</Button>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle className="flex items-center gap-2 text-destructive"><Trash2 className="h-4 w-4" />危险操作</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <p className="text-sm text-muted-foreground">删除全部账号、Cookie、配置、社群数据与缓存，不可恢复。</p>
          <AlertDialog>
            <AlertDialogTrigger asChild>
              <Button variant="destructive" className="w-full" disabled={resettingAll}>
                {resettingAll ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Trash2 className="mr-2 h-4 w-4" />}
                删除全部数据
              </Button>
            </AlertDialogTrigger>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle className="text-destructive">确认删除全部数据并重置应用</AlertDialogTitle>
                <AlertDialogDescription>
                  此操作将删除所有账号、Cookie、配置、社群本地数据库、下载文件与缓存，并删除 config.toml。应用会恢复到接近刚拉取代码的初始状态，操作不可恢复。
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>取消</AlertDialogCancel>
                <AlertDialogAction className="bg-destructive text-white hover:bg-destructive/90 focus-visible:ring-destructive/30" onClick={handleDeleteAll}>确认删除全部</AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        </CardContent>
      </Card>

      {importError && (
        <div className="md:col-span-2 xl:col-span-4 flex items-start justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
          <span className="min-w-0 break-all">{importError}</span>
          <button type="button" className="shrink-0 text-xs underline" onClick={() => setImportError(null)}>关闭</button>
        </div>
      )}

      <Dialog open={importDialogOpen} onOpenChange={setImportDialogOpen}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>确认导入数据包</DialogTitle>
            <DialogDescription>导入前请确认导出时间、数据大小和社群列表。同 ID 社群可选择跳过、合并或替换。</DialogDescription>
          </DialogHeader>
          {importPreview && (
            <div className="space-y-3">
              <div className="grid grid-cols-3 gap-2">
                <div className="rounded-lg border border-border p-2.5"><div className="text-xs text-muted-foreground mb-1">导出时间</div><div className="text-sm font-medium">{formatDateTime(importPreview.manifest.exported_at) || importPreview.manifest.exported_at}</div></div>
                <div className="rounded-lg border border-border p-2.5"><div className="text-xs text-muted-foreground mb-1">数据大小</div><div className="text-sm font-medium">{formatBytes(importPreview.manifest.data_size_bytes)}</div></div>
                <div className="rounded-lg border border-border p-2.5"><div className="text-xs text-muted-foreground mb-1">社群数量</div><div className="text-sm font-medium">{importPreview.manifest.groups_count}</div></div>
              </div>
              {importPreview.conflicts.length > 0 && (
                <div className="rounded-lg border border-amber-500/30 bg-amber-50 p-3 text-amber-700">
                  <div className="text-sm font-medium mb-1">检测到同 ID 社群</div>
                  <div className="text-xs text-muted-foreground">替换前会自动备份。</div>
                </div>
              )}
              <ImportStrategyPicker value={importStrategy} onChange={setImportStrategy} hasConflicts={importPreview.conflicts.length > 0} disabled={importing} />
              {importing && <ImportProgressBar progress={importProgress} />}
              <div className="rounded-lg border border-border">
                <div className="px-3 py-2 text-sm font-medium border-b border-border">将导入的社群</div>
                <div className="max-h-72 overflow-y-auto p-2.5 grid grid-cols-1 gap-2">
                  {importPreview.groups.map((group) => (
                    <ImportGroupPreviewCard key={group.group_id} group={group} conflicted={importPreview.conflicts.some((c) => c.group_id === group.group_id)} />
                  ))}
                </div>
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => { setImportDialogOpen(false); setImportFile(null); setImportPreview(null); }} disabled={importing}>取消</Button>
            <Button onClick={() => void handleConfirmImport()} disabled={importing || !importPreview?.can_import}>
              {importing && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}确认导入
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ImportReportDialog open={reportDialogOpen} onOpenChange={setReportDialogOpen} />
    </div>
  );
}
