'use client';

import { useEffect, useState } from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { FolderOpen, Loader2, Settings } from 'lucide-react';
import { apiClient, AppConfigUpdate, CrawlerRuntimeSettings } from '@/lib/api';
import { toast } from 'sonner';

interface SystemSettingsDialogProps {
  onSaved?: () => void | Promise<void>;
}

const DEFAULT_RUNTIME_SETTINGS: CrawlerRuntimeSettings = {
  min_delay: 2,
  max_delay: 5,
  long_delay_interval: 15,
  timestamp_offset_ms: 1,
  debug_mode: false,
};

export default function SystemSettingsDialog({ onSaved }: SystemSettingsDialogProps) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [cookie, setCookie] = useState('');
  const [cookieHint, setCookieHint] = useState('留空表示不修改已知 Cookie');
  const [groupId, setGroupId] = useState('');
  const [downloadDir, setDownloadDir] = useState('downloads');
  const [databasePath, setDatabasePath] = useState('');
  const [runtime, setRuntime] = useState<CrawlerRuntimeSettings>(DEFAULT_RUNTIME_SETTINGS);
  const [autoLaunch, setAutoLaunch] = useState(false);
  const [hasAutoLaunchApi, setHasAutoLaunchApi] = useState(false);
  const [hasOpenFolderApi, setHasOpenFolderApi] = useState(false);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;

    const load = async () => {
      setLoading(true);
      try {
        const config = await apiClient.getConfig();
        if (cancelled) return;
        setCookie('');
        setCookieHint(
          config.auth?.cookie === '***'
            ? '当前已配置 Cookie；留空表示不修改'
            : '留空表示不修改已知 Cookie'
        );
        setGroupId(config.auth?.group_id || '');
        setDownloadDir(config.download?.dir || 'downloads');
        setDatabasePath(config.database?.path || '');

        try {
          const settings = await apiClient.getCrawlerSettings();
          if (!cancelled) setRuntime(settings);
        } catch {
          if (!cancelled) setRuntime(DEFAULT_RUNTIME_SETTINGS);
        }

        const electronApi = (window as any).electron;
        const canAutoLaunch = typeof electronApi?.getAutoLaunch === 'function';
        const canOpenFolder = typeof electronApi?.openLocalDatabaseFolder === 'function';
        if (!cancelled) {
          setHasAutoLaunchApi(canAutoLaunch);
          setHasOpenFolderApi(canOpenFolder);
        }
        if (canAutoLaunch) {
          try {
            const enabled = Boolean(await electronApi.getAutoLaunch());
            if (!cancelled) setAutoLaunch(enabled);
          } catch {
            // 桌面能力不可用时保持默认状态，不阻塞配置编辑。
          }
        }
      } catch (error) {
        toast.error(`加载系统设置失败: ${error instanceof Error ? error.message : '未知错误'}`);
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    void load();
    return () => {
      cancelled = true;
    };
  }, [open]);

  const handleOpenFolder = async () => {
    const electronApi = (window as any).electron;
    if (typeof electronApi?.openLocalDatabaseFolder !== 'function') return;
    try {
      const target = await electronApi.openLocalDatabaseFolder();
      if (target) toast.success(`已打开：${target}`);
    } catch (error) {
      toast.error(`打开数据库目录失败: ${error instanceof Error ? error.message : '未知错误'}`);
    }
  };

  const handleSave = async () => {
    if (runtime.min_delay >= runtime.max_delay) {
      toast.error('最小请求延迟必须小于最大请求延迟');
      return;
    }

    setSaving(true);
    try {
      const payload: AppConfigUpdate = {
        group_id: groupId.trim(),
        download_dir: downloadDir.trim() || 'downloads',
        database_path: databasePath.trim(),
      };
      if (cookie.trim()) payload.cookie = cookie.trim();
      await apiClient.updateConfig(payload);

      try {
        await apiClient.updateCrawlerSettings(runtime);
      } catch (error) {
        toast.warning(`配置已保存，但运行时设置未生效：${error instanceof Error ? error.message : '爬虫尚未初始化'}`);
      }

      const electronApi = (window as any).electron;
      if (hasAutoLaunchApi && typeof electronApi?.setAutoLaunch === 'function') {
        try {
          await electronApi.setAutoLaunch(autoLaunch);
        } catch (error) {
          toast.warning(`开机自启设置失败：${error instanceof Error ? error.message : '未知错误'}`);
        }
      }

      toast.success('系统设置已保存');
      setOpen(false);
      await onSaved?.();
    } catch (error) {
      toast.error(`保存系统设置失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <Button variant="outline" onClick={() => setOpen(true)} className="flex items-center gap-2">
        <Settings className="h-4 w-4" />
        系统设置
      </Button>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-[640px]">
          <DialogHeader>
            <DialogTitle>系统设置</DialogTitle>
            <DialogDescription>
              编辑连接、目录与运行参数；Cookie 留空表示不修改，数据库路径留空表示恢复自动管理。
            </DialogDescription>
          </DialogHeader>

          {loading ? (
            <div className="flex items-center justify-center py-10 text-sm text-muted-foreground">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              加载中...
            </div>
          ) : (
            <div className="space-y-6 py-2">
              <section className="space-y-4">
                <div>
                  <h3 className="text-sm font-semibold">连接与目录</h3>
                  <p className="text-xs text-muted-foreground">这些字段会合并写入 config.toml，不会覆盖其它配置。</p>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="settings-cookie">知识星球 Cookie</Label>
                  <Textarea
                    id="settings-cookie"
                    value={cookie}
                    onChange={(e) => setCookie(e.target.value)}
                    placeholder={cookieHint}
                    rows={3}
                  />
                  <p className="text-xs text-muted-foreground">{cookieHint}</p>
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-2">
                    <Label htmlFor="settings-group-id">命令行群组 ID（可选）</Label>
                    <Input
                      id="settings-group-id"
                      value={groupId}
                      onChange={(e) => setGroupId(e.target.value)}
                      placeholder="仅命令行交互模式使用"
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="settings-download-dir">下载目录</Label>
                    <Input
                      id="settings-download-dir"
                      value={downloadDir}
                      onChange={(e) => setDownloadDir(e.target.value)}
                      placeholder="downloads"
                    />
                  </div>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="settings-database-path">自定义数据库路径（可选）</Label>
                  <Input
                    id="settings-database-path"
                    value={databasePath}
                    onChange={(e) => setDatabasePath(e.target.value)}
                    placeholder="留空则由程序自动管理数据库目录"
                  />
                </div>
              </section>

              <section className="space-y-4">
                <div>
                  <h3 className="text-sm font-semibold">爬虫运行参数</h3>
                  <p className="text-xs text-muted-foreground">修改后的运行参数会立即应用到已初始化的爬虫实例。</p>
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-2">
                    <Label htmlFor="settings-min-delay">最小请求延迟（秒）</Label>
                    <Input
                      id="settings-min-delay"
                      type="number"
                      min={0.5}
                      max={10}
                      step={0.5}
                      value={runtime.min_delay}
                      onChange={(e) => setRuntime((prev) => ({ ...prev, min_delay: Number(e.target.value) }))}
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="settings-max-delay">最大请求延迟（秒）</Label>
                    <Input
                      id="settings-max-delay"
                      type="number"
                      min={1}
                      max={20}
                      step={0.5}
                      value={runtime.max_delay}
                      onChange={(e) => setRuntime((prev) => ({ ...prev, max_delay: Number(e.target.value) }))}
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="settings-long-interval">长休眠间隔（请求数）</Label>
                    <Input
                      id="settings-long-interval"
                      type="number"
                      min={5}
                      max={100}
                      value={runtime.long_delay_interval}
                      onChange={(e) => setRuntime((prev) => ({ ...prev, long_delay_interval: Number(e.target.value) }))}
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="settings-timestamp-offset">时间校正（毫秒）</Label>
                    <Input
                      id="settings-timestamp-offset"
                      type="number"
                      min={0}
                      max={1000}
                      value={runtime.timestamp_offset_ms}
                      onChange={(e) => setRuntime((prev) => ({ ...prev, timestamp_offset_ms: Number(e.target.value) }))}
                    />
                  </div>
                </div>
                <label className="flex cursor-pointer items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={runtime.debug_mode}
                    onChange={(e) => setRuntime((prev) => ({ ...prev, debug_mode: e.target.checked }))}
                    className="h-4 w-4 accent-emerald-600"
                  />
                  开启调试日志
                </label>
              </section>

              {(hasAutoLaunchApi || hasOpenFolderApi) && (
                <section className="space-y-3">
                  <div>
                    <h3 className="text-sm font-semibold">桌面集成</h3>
                    <p className="text-xs text-muted-foreground">仅在桌面客户端中显示。</p>
                  </div>
                  {hasAutoLaunchApi && (
                    <label className="flex cursor-pointer items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={autoLaunch}
                        onChange={(e) => setAutoLaunch(e.target.checked)}
                        className="h-4 w-4 accent-emerald-600"
                      />
                      开机自动启动
                    </label>
                  )}
                  {hasOpenFolderApi && (
                    <Button type="button" variant="outline" onClick={() => void handleOpenFolder()} className="flex items-center gap-2">
                      <FolderOpen className="h-4 w-4" />
                      打开本地数据库目录
                    </Button>
                  )}
                </section>
              )}
            </div>
          )}

          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)} disabled={saving}>
              取消
            </Button>
            <Button onClick={() => void handleSave()} disabled={loading || saving}>
              {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}
              保存设置
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
