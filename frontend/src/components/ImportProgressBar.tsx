'use client';

import { ImportProgress } from '@/lib/api';
import { Progress } from '@/components/ui/progress';

interface ImportProgressBarProps {
  progress: ImportProgress | null;
}

export default function ImportProgressBar({ progress }: ImportProgressBarProps) {
  const percent = progress?.percent ?? 0;
  const phase = progress?.phase || '准备导入';
  const detail = progress?.total
    ? `${progress.current}/${progress.total}`
    : '';

  return (
    <div className="space-y-1.5 rounded-lg border border-border p-3">
      <div className="flex items-center justify-between text-xs">
        <span className={progress?.status === 'error' ? 'text-destructive' : 'text-foreground'}>
          {phase}{detail ? ` · ${detail}` : ''}
        </span>
        <span className="font-medium text-muted-foreground">{percent}%</span>
      </div>
      <Progress value={percent} className={progress?.status === 'error' ? 'bg-destructive/20' : ''} />
      {progress?.message && (
        <div className="text-[11px] text-muted-foreground truncate" title={progress.message}>
          {progress.message}
        </div>
      )}
    </div>
  );
}
