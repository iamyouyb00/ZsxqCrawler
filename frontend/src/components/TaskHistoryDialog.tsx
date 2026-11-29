'use client';

import { useState, useEffect, useCallback, useRef } from 'react';
import { toast } from 'sonner';
import { History, Trash2, FileText, RefreshCw, Terminal } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { ScrollArea } from '@/components/ui/scroll-area';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { apiClient } from '@/lib/api';

interface HistoryTask {
  task_id: string;
  type?: string;
  message?: string;
  status?: string;
  group_id?: string | null;
  created_at?: string;
  started_at?: string;
  log_count: number;
}

interface TaskHistoryDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

function formatDate(value?: string) {
  if (!value) return '未知时间';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('zh-CN', { hour12: false });
}

export default function TaskHistoryDialog({ open, onOpenChange }: TaskHistoryDialogProps) {
  const [tasks, setTasks] = useState<HistoryTask[]>([]);
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<HistoryTask | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [logsLoading, setLogsLoading] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const mountedRef = useRef(true);
  const historyGenerationRef = useRef(0);
  const logsGenerationRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadHistory = useCallback(async () => {
    const generation = ++historyGenerationRef.current;
    const isCurrent = () => mountedRef.current && open && generation === historyGenerationRef.current;
    setLoading(true);
    try {
      const result = await apiClient.getTaskLogHistory();
      if (!isCurrent()) return;
      setTasks(result.tasks || []);
    } catch (err) {
      if (!isCurrent()) return;
      toast.error(`加载历史任务失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      if (isCurrent()) setLoading(false);
    }
  }, [open]);

  useEffect(() => {
    ++historyGenerationRef.current;
    ++logsGenerationRef.current;
    setSelected(null);
    setLogs([]);
    setLogsLoading(false);
    setConfirmClear(false);
    if (open) {
      setLoading(false);
      void loadHistory();
    } else {
      setLoading(false);
    }
  }, [open, loadHistory]);

  const viewLogs = async (task: HistoryTask) => {
    const generation = ++logsGenerationRef.current;
    const isCurrent = () => mountedRef.current && open && generation === logsGenerationRef.current;
    setSelected(task);
    setLogs([]);
    setLogsLoading(true);
    try {
      const result = await apiClient.getTaskLogs(task.task_id);
      if (!isCurrent()) return;
      setLogs(result.logs || []);
    } catch (err) {
      if (!isCurrent()) return;
      toast.error(`加载任务日志失败：${err instanceof Error ? err.message : String(err)}`);
      setLogs([]);
    } finally {
      if (isCurrent()) setLogsLoading(false);
    }
  };

  const clearHistory = async () => {
    const generation = ++historyGenerationRef.current;
    ++logsGenerationRef.current;
    const isCurrent = () => mountedRef.current && open && generation === historyGenerationRef.current;
    try {
      const result = await apiClient.clearHistoricalTaskLogs();
      if (!mountedRef.current || !open) return;
      if (isCurrent()) {
        toast.success(`已清除 ${result.cleared_tasks} 个任务的 ${result.cleared_logs} 条日志`);
        setConfirmClear(false);
        setSelected(null);
        setLogs([]);
      }
      // 清除成功即使与刷新并发，也要再拉取一次，避免保留清除前列表。
      await loadHistory();
    } catch (err) {
      if (!isCurrent()) return;
      toast.error(`清除失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  return (
    <>
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent className="max-w-4xl max-h-[85vh] flex flex-col">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <History className="h-5 w-5" /> 历史任务日志
            </DialogTitle>
            <DialogDescription>查看已完成/失败任务的历史日志，或清除这些历史记录。运行中的任务日志会保留。</DialogDescription>
          </DialogHeader>

          <div className="flex items-center justify-between gap-2 pb-2">
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" onClick={() => void loadHistory()} disabled={loading}>
                <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} />刷新
              </Button>
              <span className="text-xs text-muted-foreground">共 {tasks.length} 个历史任务</span>
            </div>
            <Button variant="destructive" size="sm" onClick={() => setConfirmClear(true)} disabled={tasks.length === 0}>
              <Trash2 className="h-4 w-4 mr-1" />清除历史日志
            </Button>
          </div>

          <div className="flex-1 min-h-0 grid grid-cols-1 md:grid-cols-[280px_1fr] gap-3">
            <ScrollArea className="h-[55vh] border rounded-lg">
              <div className="p-2 space-y-1">
                {tasks.length === 0 && (
                  <p className="text-sm text-muted-foreground text-center py-8">暂无历史任务日志</p>
                )}
                {tasks.map((task) => (
                  <button
                    key={task.task_id}
                    onClick={() => void viewLogs(task)}
                    className={`w-full text-left rounded-md border p-2 transition-colors hover:bg-accent ${
                      selected?.task_id === task.task_id ? 'bg-accent border-primary' : ''
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="truncate text-sm font-medium">{task.message || task.type || '未命名任务'}</span>
                      <Badge variant="secondary" className="text-[10px] shrink-0">{task.log_count} 条</Badge>
                    </div>
                    <div className="mt-1 text-xs text-muted-foreground">
                      开始：{formatDate(task.started_at || task.created_at)}
                    </div>
                  </button>
                ))}
              </div>
            </ScrollArea>

            <div className="border rounded-lg flex flex-col h-[55vh] overflow-hidden">
              <div className="bg-muted px-3 py-2 border-b flex items-center gap-2 text-sm">
                <Terminal className="h-4 w-4" />
                <span className="truncate">
                  {selected ? (selected.message || selected.task_id) : '选择一个任务查看日志'}
                </span>
              </div>
              <ScrollArea className="flex-1">
                <div className="p-3 space-y-1 font-mono text-xs">
                  {!selected ? (
                    <div className="text-center text-muted-foreground py-12">
                      <FileText className="h-8 w-8 mx-auto mb-3 opacity-50" />
                      从左侧选择任务查看完整日志
                    </div>
                  ) : logsLoading ? (
                    <div className="text-muted-foreground">加载中...</div>
                  ) : logs.length === 0 ? (
                    <div className="text-muted-foreground">该任务暂无日志</div>
                  ) : (
                    logs.map((log, index) => (
                      <div key={index} className="whitespace-pre-wrap break-words py-0.5">{log}</div>
                    ))
                  )}
                </div>
              </ScrollArea>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <AlertDialog open={confirmClear} onOpenChange={setConfirmClear}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>清除历史任务日志？</AlertDialogTitle>
            <AlertDialogDescription>
              将清除所有已完成/失败/停止任务的历史日志（共 {tasks.length} 个任务）。运行中和等待中的任务日志不受影响。此操作不可撤销。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <AlertDialogAction onClick={() => void clearHistory()}>确认清除</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
