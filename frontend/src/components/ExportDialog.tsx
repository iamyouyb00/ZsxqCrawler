'use client';

import { useMemo, useState } from 'react';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Progress } from '@/components/ui/progress';
import { Check, Download } from 'lucide-react';
import { ExportProgress, Group } from '@/lib/api';
import { cn } from '@/lib/utils';

interface ExportDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  groups: Group[];
  exporting: boolean;
  progress: ExportProgress | null;
  onStart: (mode: 'groups' | 'all', groupIds: number[]) => void;
}

export default function ExportDialog({
  open,
  onOpenChange,
  groups,
  exporting,
  progress,
  onStart,
}: ExportDialogProps) {
  const [mode, setMode] = useState<'groups' | 'all'>('groups');
  const [selected, setSelected] = useState<Set<number>>(new Set());

  const sortedGroups = useMemo(
    () => [...groups].sort((a, b) => String(a.group_id).localeCompare(String(b.group_id))),
    [groups],
  );

  const toggle = (groupId: number) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(groupId)) next.delete(groupId);
      else next.add(groupId);
      return next;
    });
  };

  const canStart = !exporting && (mode === 'all' || selected.size > 0);

  return (
    <Dialog open={open} onOpenChange={(next) => !exporting && onOpenChange(next)}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>导出数据</DialogTitle>
          <DialogDescription>
            单一导出可选择多个星球；全量导出会打包所有本地星球。压缩均由程序内部完成。
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              disabled={exporting}
              onClick={() => setMode('groups')}
              className={cn(
                'rounded-lg border p-3 text-left transition-colors disabled:opacity-50',
                mode === 'groups' ? 'border-violet-400 bg-violet-50' : 'border-border hover:bg-muted/50',
              )}
            >
              <div className="text-sm font-medium">单一导出</div>
              <div className="mt-1 text-xs text-muted-foreground">选择具体星球，可多选</div>
            </button>
            <button
              type="button"
              disabled={exporting}
              onClick={() => setMode('all')}
              className={cn(
                'rounded-lg border p-3 text-left transition-colors disabled:opacity-50',
                mode === 'all' ? 'border-violet-400 bg-violet-50' : 'border-border hover:bg-muted/50',
              )}
            >
              <div className="text-sm font-medium">全量导出</div>
              <div className="mt-1 text-xs text-muted-foreground">导出所有 {groups.length} 个星球</div>
            </button>
          </div>

          {mode === 'groups' && (
            <div className="rounded-lg border border-border">
              <div className="flex items-center justify-between border-b border-border px-3 py-2">
                <span className="text-sm font-medium">选择星球</span>
                <div className="flex items-center gap-2">
                  <span className="text-xs text-muted-foreground">已选 {selected.size} 个</span>
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={exporting}
                    onClick={() => setSelected(new Set(sortedGroups.map((group) => group.group_id)))}
                  >
                    全选
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={exporting}
                    onClick={() => setSelected(new Set())}
                  >
                    清空
                  </Button>
                </div>
              </div>
              <div className="max-h-72 space-y-1 overflow-y-auto p-2">
                {sortedGroups.map((group) => {
                  const checked = selected.has(group.group_id);
                  return (
                    <button
                      key={group.group_id}
                      type="button"
                      disabled={exporting}
                      onClick={() => toggle(group.group_id)}
                      className={cn(
                        'flex w-full items-center gap-3 rounded-md border p-2 text-left transition-colors disabled:opacity-50',
                        checked ? 'border-violet-300 bg-violet-50' : 'border-transparent hover:bg-muted/50',
                      )}
                    >
                      <span
                        className={cn(
                          'flex h-4 w-4 shrink-0 items-center justify-center rounded border',
                          checked ? 'border-violet-500 bg-violet-500 text-white' : 'border-border',
                        )}
                      >
                        {checked && <Check className="h-3 w-3" />}
                      </span>
                      <span className="min-w-0 flex-1 truncate text-sm">{group.name}</span>
                      <Badge variant="outline" className="text-[11px] font-normal">
                        {group.group_id}
                      </Badge>
                    </button>
                  );
                })}
                {sortedGroups.length === 0 && (
                  <div className="p-4 text-center text-sm text-muted-foreground">暂无可导出的星球</div>
                )}
              </div>
            </div>
          )}

          {exporting && (
            <div className="space-y-1.5 rounded-lg border border-border p-3">
              <div className="flex items-center justify-between text-xs">
                <span>{progress?.phase || '准备导出'}</span>
                <span className="font-medium">{progress?.percent ?? 0}%</span>
              </div>
              <Progress value={progress?.percent ?? 0} />
              {progress?.message && (
                <div className="text-[11px] text-muted-foreground truncate">{progress.message}</div>
              )}
            </div>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" disabled={exporting} onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            disabled={!canStart}
            onClick={() => onStart(mode, mode === 'all' ? [] : Array.from(selected))}
            className="flex items-center gap-2"
          >
            <Download className="h-4 w-4" />
            {exporting ? '导出中...' : '开始导出'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
