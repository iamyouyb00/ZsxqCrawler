'use client';

interface IndeterminateProgressProps {
  className?: string;
}

/** 总量未知时的进度条：在轨道内循环滑动，避免 value=undefined 时进度完全不可见 */
export default function IndeterminateProgress({ className = '' }: IndeterminateProgressProps) {
  return (
    <div
      role="progressbar"
      aria-label="处理中"
      className={`relative h-2 w-full overflow-hidden rounded-full bg-primary/20 ${className}`}
    >
      <div
        className="absolute inset-y-0 w-1/3 rounded-full bg-primary"
        style={{ animation: 'task-progress-slide 1.4s ease-in-out infinite' }}
      />
    </div>
  );
}
