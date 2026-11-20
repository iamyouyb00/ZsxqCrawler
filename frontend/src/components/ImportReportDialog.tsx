'use client';

import { useEffect, useState } from 'react';
import { apiClient, ImportReport, ImportReportSummary } from '@/lib/api';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';

interface ImportReportDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export default function ImportReportDialog({ open, onOpenChange }: ImportReportDialogProps) {
  const [reports, setReports] = useState<ImportReportSummary[]>([]);
  const [selected, setSelected] = useState<ImportReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    apiClient
      .listImportReports()
      .then((result) => {
        if (!cancelled) setReports(result.reports || []);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  const openReport = async (reportId: string) => {
    setLoading(true);
    setError(null);
    try {
      setSelected(await apiClient.getImportReport(reportId));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle>导入报告</DialogTitle>
          <DialogDescription>最近 50 次数据导入的结果摘要与明细。</DialogDescription>
        </DialogHeader>

        {error && <div className="text-sm text-destructive">{error}</div>}
        {loading && <div className="text-sm text-muted-foreground">加载中...</div>}

        {!selected ? (
          <div className="space-y-2">
            {reports.length === 0 && !loading && (
              <div className="text-sm text-muted-foreground">暂无导入记录。</div>
            )}
            {reports.map((report) => (
              <button
                key={report.report_id}
                type="button"
                onClick={() => void openReport(report.report_id)}
                className="w-full rounded-lg border border-border p-3 text-left hover:bg-muted/50"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-medium">{report.started_at || report.report_id}</span>
                  <span className={report.success ? 'text-xs text-emerald-600' : 'text-xs text-destructive'}>
                    {report.success ? '成功' : '有失败项'}
                  </span>
                </div>
                <div className="mt-1 text-xs text-muted-foreground">{report.message}</div>
                {report.summary && (
                  <div className="mt-1 text-[11px] text-muted-foreground">
                    新增 {report.summary.imported || 0} · 合并 {report.summary.merged || 0} ·
                    替换 {report.summary.replaced || 0} · 跳过 {report.summary.skipped || 0} ·
                    失败 {report.summary.failed || 0}
                  </div>
                )}
              </button>
            ))}
          </div>
        ) : (
          <div className="space-y-3">
            <Button variant="outline" size="sm" onClick={() => setSelected(null)}>
              返回列表
            </Button>
            <div className="rounded-lg border border-border p-3">
              <div className="text-sm font-medium">{selected.message || selected.report_id}</div>
              <div className="mt-1 text-xs text-muted-foreground">
                策略：{selected.strategy || '-'} · 开始：{selected.started_at || '-'} · 结束：{selected.finished_at || '-'}
              </div>
            </div>
            {selected.errors && selected.errors.length > 0 && (
              <div className="rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-xs text-destructive">
                {selected.errors.join('\n')}
              </div>
            )}
            <pre className="max-h-96 overflow-auto rounded-lg bg-muted p-3 text-[11px]">
              {JSON.stringify(selected.groups || [], null, 2)}
            </pre>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
