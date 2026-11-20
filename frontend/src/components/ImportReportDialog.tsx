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
import { Badge } from '@/components/ui/badge';
import { cn } from '@/lib/utils';

interface ImportReportDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  refreshKey?: number;
}

const ACTION_LABELS: Record<string, string> = {
  imported: '新增',
  merged: '合并',
  replaced: '替换',
  skipped: '跳过',
  failed: '失败',
};

const ACTION_STYLES: Record<string, string> = {
  imported: 'text-emerald-600',
  merged: 'text-sky-600',
  replaced: 'text-amber-600',
  skipped: 'text-muted-foreground',
  failed: 'text-destructive',
};

function formatCount(value: unknown): string {
  const num = typeof value === 'number' ? value : 0;
  return String(num);
}

export default function ImportReportDialog({ open, onOpenChange, refreshKey = 0 }: ImportReportDialogProps) {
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
  }, [open, refreshKey]);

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

  const handleOpenChange = (next: boolean) => {
    if (!next) setSelected(null);
    onOpenChange(next);
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent
        className={cn(
          'flex max-h-[80vh] flex-col gap-0 overflow-hidden p-0',
          selected ? 'sm:max-w-3xl' : 'sm:max-w-2xl'
        )}
      >
        <DialogHeader className="shrink-0 space-y-1 border-b border-border px-6 py-4">
          <DialogTitle>导入报告</DialogTitle>
          <DialogDescription>
            {selected ? '本次导入的明细与结果' : '最近 50 次数据导入的结果摘要，点击查看详情。'}
          </DialogDescription>
        </DialogHeader>

        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
          {error && (
            <div className="mb-3 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
              {error}
            </div>
          )}
          {loading && <div className="py-6 text-center text-sm text-muted-foreground">加载中...</div>}

          {!selected ? (
            <div className="space-y-2">
              {reports.length === 0 && !loading && (
                <div className="py-8 text-center text-sm text-muted-foreground">暂无导入记录。</div>
              )}
              {reports.map((report) => (
                <button
                  key={report.report_id}
                  type="button"
                  onClick={() => void openReport(report.report_id)}
                  className="w-full rounded-lg border border-border p-3 text-left transition-colors hover:bg-muted/50"
                >
                  <div className="flex items-center justify-between gap-3">
                    <span className="truncate text-sm font-medium">{report.started_at || report.report_id}</span>
                    <Badge
                      variant={report.success ? 'secondary' : 'destructive'}
                      className={cn('shrink-0', report.success && 'text-emerald-600')}
                    >
                      {report.success ? '成功' : '有失败项'}
                    </Badge>
                  </div>
                  <div className="mt-1.5 line-clamp-2 text-xs text-muted-foreground">{report.message}</div>
                  {report.summary && (
                    <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
                      <span>新增 {formatCount(report.summary.imported)}</span>
                      <span>合并 {formatCount(report.summary.merged)}</span>
                      <span>替换 {formatCount(report.summary.replaced)}</span>
                      <span>跳过 {formatCount(report.summary.skipped)}</span>
                      <span>失败 {formatCount(report.summary.failed)}</span>
                    </div>
                  )}
                </button>
              ))}
            </div>
          ) : (
            <div className="space-y-4">
              <Button variant="outline" size="sm" onClick={() => setSelected(null)}>
                ← 返回列表
              </Button>

              <div className="rounded-lg border border-border p-4">
                <div className="text-sm font-medium">{selected.message || selected.report_id}</div>
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                  <span>策略：{selected.strategy || '-'}</span>
                  <span>开始：{selected.started_at || '-'}</span>
                  <span>结束：{selected.finished_at || '-'}</span>
                </div>
                {selected.summary && (
                  <div className="mt-3 flex flex-wrap gap-2">
                    {[
                      ['新增', selected.summary.imported],
                      ['合并', selected.summary.merged],
                      ['替换', selected.summary.replaced],
                      ['跳过', selected.summary.skipped],
                      ['失败', selected.summary.failed],
                    ].map(([label, value]) => (
                      <Badge key={String(label)} variant="outline" className="font-normal">
                        {label} {formatCount(value)}
                      </Badge>
                    ))}
                  </div>
                )}
              </div>

              {selected.errors && selected.errors.length > 0 && (
                <div className="rounded-lg border border-destructive/30 bg-destructive/5 p-3">
                  <div className="mb-1.5 text-xs font-medium text-destructive">错误明细</div>
                  <ul className="space-y-1 text-xs text-destructive">
                    {selected.errors.map((item, index) => (
                      <li key={index} className="break-all">· {item}</li>
                    ))}
                  </ul>
                </div>
              )}

              <div>
                <div className="mb-2 text-sm font-medium">社群明细（{selected.groups?.length || 0}）</div>
                {selected.groups && selected.groups.length > 0 ? (
                  <div className="overflow-hidden rounded-lg border border-border">
                    <table className="w-full table-fixed text-left text-xs">
                      <thead className="bg-muted/50 text-muted-foreground">
                        <tr>
                          <th className="w-[45%] px-3 py-2 font-medium">社群</th>
                          <th className="w-[18%] px-3 py-2 font-medium">结果</th>
                          <th className="px-3 py-2 font-medium">说明</th>
                        </tr>
                      </thead>
                      <tbody>
                        {selected.groups.map((group, index) => {
                          const action = String(group.action || 'skipped');
                          const detail = group.error
                            ? String(group.error)
                            : group.backup_path
                              ? `备份：${String(group.backup_path)}`
                              : group.reason
                                ? String(group.reason)
                                : '-';
                          return (
                            <tr key={index} className="border-t border-border align-top">
                              <td className="px-3 py-2">
                                <div className="truncate font-medium" title={String(group.name || group.group_id || '')}>
                                  {String(group.name || '-')}
                                </div>
                                <div className="truncate text-[11px] text-muted-foreground">
                                  ID: {String(group.group_id || '-')}
                                </div>
                              </td>
                              <td className={cn('px-3 py-2 font-medium', ACTION_STYLES[action] || '')}>
                                {ACTION_LABELS[action] || action}
                              </td>
                              <td className="break-all px-3 py-2 text-muted-foreground" title={detail}>
                                <span className="line-clamp-2">{detail}</span>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <div className="rounded-lg border border-border p-4 text-center text-xs text-muted-foreground">
                    暂无社群明细
                  </div>
                )}
              </div>

              <details className="group">
                <summary className="cursor-pointer text-xs text-muted-foreground hover:text-foreground">
                  查看原始 JSON
                </summary>
                <pre className="mt-2 max-h-64 overflow-auto rounded-lg bg-muted p-3 text-[11px]">
                  {JSON.stringify(selected, null, 2)}
                </pre>
              </details>
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
