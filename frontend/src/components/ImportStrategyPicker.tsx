'use client';

import { ImportStrategy } from '@/lib/api';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';

interface ImportStrategyPickerProps {
  value: ImportStrategy;
  onChange: (value: ImportStrategy) => void;
  hasConflicts: boolean;
  disabled?: boolean;
}

const OPTIONS: Array<{ value: ImportStrategy; label: string; description: string }> = [
  { value: 'skip', label: '跳过同 ID', description: '保持本地数据不变，只导入本地不存在的社群' },
  { value: 'merge', label: '合并到同 ID', description: '本地优先，只补充缺失话题/文件，不覆盖下载状态' },
  { value: 'replace', label: '替换同 ID', description: '先备份并删除本地数据，再用导入包完整替换' },
];

export default function ImportStrategyPicker({
  value,
  onChange,
  hasConflicts,
  disabled = false,
}: ImportStrategyPickerProps) {
  return (
    <div className="space-y-2">
      <div className="text-sm font-medium">
        同 ID 社群处理方式{hasConflicts ? '（检测到冲突）' : ''}
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
        {OPTIONS.map((option) => (
          <button
            key={option.value}
            type="button"
            disabled={disabled}
            onClick={() => onChange(option.value)}
            className={cn(
              'rounded-lg border p-2.5 text-left transition-colors disabled:opacity-50',
              value === option.value
                ? 'border-violet-400 bg-violet-50'
                : 'border-border hover:bg-muted/50',
            )}
          >
            <div className="text-xs font-medium text-foreground">{option.label}</div>
            <div className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
              {option.description}
            </div>
          </button>
        ))}
      </div>
    </div>
  );
}
