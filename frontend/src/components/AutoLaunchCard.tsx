'use client';

import { useCallback, useEffect, useState } from 'react';
import { Loader2, Power } from 'lucide-react';
import { toast } from 'sonner';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';

/** 主进程返回的开机自启状态（旧版主进程可能只返回布尔值）。 */
interface AutoLaunchStatus {
  supported: boolean;
  reason?: string;
  warning?: string;
  enabled?: boolean;
  path?: string;
}

const REASON_TEXT: Record<string, string> = {
  dev: '开发模式下不写系统启动项，安装版才能设置',
  unsupported: '当前系统不支持开机自启',
};

const WARNING_TEXT: Record<string, string> = {
  ephemeral: '当前程序在临时目录里运行（多为解包或测试副本），该目录被清理后开机自启会失效；建议安装到固定目录。',
};

export default function AutoLaunchCard({ className }: { className?: string }) {
  const [status, setStatus] = useState<AutoLaunchStatus | null>(null);
  const [available, setAvailable] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const readStatus = useCallback(async () => {
    const electronApi = (window as any).electron;
    if (typeof electronApi?.getAutoLaunch !== 'function') {
      setAvailable(false);
      setLoading(false);
      return;
    }
    setAvailable(true);
    try {
      const raw = await electronApi.getAutoLaunch();
      if (typeof raw === 'boolean') {
        setStatus({ supported: true, enabled: raw });
      } else {
        setStatus({
          supported: raw?.supported !== false,
          reason: typeof raw?.reason === 'string' ? raw.reason : '',
          warning: typeof raw?.warning === 'string' ? raw.warning : '',
          enabled: Boolean(raw?.enabled),
          path: typeof raw?.path === 'string' ? raw.path : '',
        });
      }
    } catch {
      setStatus({ supported: false, reason: 'unsupported', enabled: false });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void readStatus();
  }, [readStatus]);

  const apply = async (next: boolean) => {
    const electronApi = (window as any).electron;
    if (typeof electronApi?.setAutoLaunch !== 'function') return;
    setSaving(true);
    try {
      const result = await electronApi.setAutoLaunch(next);
      if (result && typeof result === 'object') {
        const nextStatus: AutoLaunchStatus = {
          supported: result.supported !== false,
          reason: typeof result.reason === 'string' ? result.reason : '',
          warning: typeof result.warning === 'string' ? result.warning : '',
          enabled: Boolean(result.enabled),
          path: typeof result.path === 'string' ? result.path : '',
        };
        setStatus(nextStatus);
        if (!nextStatus.supported) {
          toast.warning(REASON_TEXT[nextStatus.reason || ''] || '当前环境不支持开机自启');
        } else if (nextStatus.enabled !== next) {
          toast.warning('系统没有接受开机自启设置，请检查系统启动项权限');
        } else {
          toast.success(next ? '已开启开机自启' : '已关闭开机自启');
        }
      } else {
        setStatus((prev) => ({ ...(prev || { supported: true }), enabled: Boolean(result) }));
        toast.success(result ? '已开启开机自启' : '已关闭开机自启');
      }
    } catch (error) {
      toast.error(`开机自启设置失败：${error instanceof Error ? error.message : '未知错误'}`);
      await readStatus();
    } finally {
      setSaving(false);
    }
  };

  // 浏览器模式（无 Electron 注入）不显示这张卡，避免出现点不动的开关
  if (!loading && !available) return null;

  const enabled = Boolean(status?.enabled);
  const supported = status?.supported !== false;

  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2"><Power className="h-4 w-4" />系统集成</CardTitle>
        <CardDescription>桌面客户端登录 Windows / macOS 时的启动方式。</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {loading ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />正在读取系统启动项…
          </div>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
              <label
                className={`flex items-center gap-2 text-sm ${
                  supported ? 'cursor-pointer' : 'cursor-not-allowed text-muted-foreground'
                }`}
              >
                <input
                  type="checkbox"
                  checked={enabled}
                  disabled={!supported || saving}
                  onChange={(e) => void apply(e.target.checked)}
                  className="h-4 w-4 accent-emerald-600"
                />
                开机自动启动
                {saving && <Loader2 className="h-3 w-3 animate-spin" />}
              </label>
              {supported && status?.path && (
                <span className="min-w-0 break-all text-xs text-muted-foreground">启动项指向：{status.path}</span>
              )}
            </div>
            {!supported && (
              <p className="text-xs text-muted-foreground">{REASON_TEXT[status?.reason || ''] || '当前环境不支持开机自启'}</p>
            )}
            {supported && status?.warning && (
              <p className="text-xs text-amber-700">{WARNING_TEXT[status.warning] || WARNING_TEXT.ephemeral}</p>
            )}
            <p className="text-xs text-muted-foreground">
              开关与菜单「File → Auto Start at Login」是同一份状态；换版本或改目录后，应用启动时会自动把启动项对齐到当前程序。
            </p>
          </>
        )}
      </CardContent>
    </Card>
  );
}
