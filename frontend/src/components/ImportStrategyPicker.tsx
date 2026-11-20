'use client';

import { ImportStrategy } from '@/lib/api';
import { cn } from '@/lib/utils';

interface ImportStrategyPickerProps {
  value: ImportStrategy;
  onChange: (value: ImportStrategy) => void;
  hasConflicts: boolean;
  disabled?: boolean;
}

export default function ImportStrategyPicker({
  value,
  onChange,
  hasConflicts,
  disabled = false,
}: ImportStrategyPickerProps) {
  if (!hasConflicts) {
    return null;
  }

  const options: Array<{ value: ImportStrategy; label: string; description: string }> = [
    {
      value: 'replace',
      label: '是，覆盖本地数据',
      description: '直接以导入包替换本地同 ID 社群数据，不做逐条合并',
    },
    {
      value: 'merge',
      label: '否，合并数据',
      description: '保留本地数据，只补充导入包中缺失的话题、评论和文件',
    },
  ];

  return (
    <div className="space-y-2">
      <div className="text-sm font-medium">是否覆盖本地数据</div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
        {options.map((option) => (
          <button
            key={option.value}
            type="button"
            disabled={disabled}
            onClick={() => onChange(option.value)}
            className={cn(
              'rounded-lg border p-3 text-left transition-colors disabled:opacity-50',
              value === option.value
                ? 'border-violet-400 bg-violet-50'
                : 'border-border hover:bg-muted/50',
            )}
          >
            <div className="text-sm font-medium text-foreground">{option.label}</div>
            <div className="mt-1 text-xs leading-relaxed text-muted-foreground">
              {option.description}
            </div>
          </button>
        ))}
      </div>
    </div>
  );
}
