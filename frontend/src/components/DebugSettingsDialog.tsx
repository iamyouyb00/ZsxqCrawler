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
import { FolderOpen, Loader2, Wrench } from 'lucide-react';
import { apiClient, AppConfigUpdate, CrawlerRuntimeSettings } from '@/lib/api';
import { CRAWL_DEFAULTS, CRAWL_LIMITS } from '@/lib/crawl-defaults';
import { toast } from 'sonner';

interface DebugSettingsDialogProps {
  onSaved?: () => void | Promise<void>;
  /** 触发器文案；调试测试页用默认值，社群详情等入口可覆盖。 */
  triggerLabel?: string;
}

// 加载完成前的占位值取自 CRAWL_DEFAULTS（与采集中心同一套真值），不要再写 2/5/15。
// timestamp_offset_ms 没有对应的采集字段，是独立项，保持字面量。
const DEFAULT_RUNTIME_SETTINGS: CrawlerRuntimeSettings = {
  min_delay: CRAWL_DEFAULTS.crawl_interval_min,
  max_delay: CRAWL_DEFAULTS.crawl_interval_max,
  long_delay_interval: CRAWL_DEFAULTS.pages_per_batch,
  timestamp_offset_ms: 1,
  debug_mode: false,
};

export default function DebugSettingsDialog({ onSaved, triggerLabel = '打开调试设置' }: DebugSettingsDialogProps) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [cookie, setCookie] = useState('');
  const [cookieHint, setCookieHint] = useState('留空表示不修改已知 Cookie');
  const [groupId, setGroupId] = useState('');
  const [downloadDir, setDownloadDir] = useState('downloads');
  const [databasePath, setDatabasePath] = useState('');
  const [runtime, setRuntime] = useState<CrawlerRuntimeSettings>(DEFAULT_RUNTIME_SETTINGS);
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
        if (!cancelled) setHasOpenFolderApi(typeof electronApi?.openLocalDatabaseFolder === 'function');
      } catch (error) {
        toast.error(`加载调试设置失败: ${error instanceof Error ? error.message : '未知错误'}`);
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

      toast.success('调试设置已保存');
      setOpen(false);
      await onSaved?.();
    } catch (error) {
      toast.error(`保存调试设置失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <Button variant="outline" onClick={() => setOpen(true)} className="flex items-center gap-2">
        <Wrench className="h-4 w-4" />
        {triggerLabel}
      </Button>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-[640px]">
          <DialogHeader>
            <DialogTitle>调试测试设置</DialogTitle>
            <DialogDescription>
              直接编辑连接、目录与运行参数，属于排查与调试用途；Cookie 留空表示不修改，数据库路径留空表示恢复自动管理。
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
                  <Label htmlFor="debug-cookie">知识星球 Cookie</Label>
                  <Textarea
                    id="debug-cookie"
                    value={cookie}
                    onChange={(e) => setCookie(e.target.value)}
                    placeholder={cookieHint}
                    rows={3}
                  />
                  <p className="text-xs text-muted-foreground">{cookieHint}</p>
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-2">
                    <Label htmlFor="debug-group-id">命令行群组 ID（可选）</Label>
                    <Input
                      id="debug-group-id"
                      value={groupId}
                      onChange={(e) => setGroupId(e.target.value)}
                      placeholder="仅命令行交互模式使用"
                    />
                    <p className="text-xs text-muted-foreground">只影响命令行脚本的默认星球；桌面界面的采集目标在「社群管理」里按星球选择，改这里不会影响已建任务。</p>
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="debug-download-dir">下载目录</Label>
                    <Input
                      id="debug-download-dir"
                      value={downloadDir}
                      onChange={(e) => setDownloadDir(e.target.value)}
                      placeholder="downloads"
                    />
                    <p className="text-xs text-muted-foreground">文件与导出件的落盘位置，相对路径基于数据目录。改这里只影响之后新建的下载，已下载文件不会被搬动，也不会重新下载。</p>
                  </div>
                </div>
                <div className="space-y-2">
                  <Label htmlFor="debug-database-path">自定义数据库路径（可选）</Label>
                  <Input
                    id="debug-database-path"
                    value={databasePath}
                    onChange={(e) => setDatabasePath(e.target.value)}
                    placeholder="留空则由程序自动管理数据库目录"
                  />
                  <p className="text-xs text-muted-foreground">留空＝沿用数据目录下的三套库；填写后只对新打开连接生效（需重启应用），旧库不会自动迁移，切错路径会显示成「空库」。</p>
                </div>
              </section>

              <section className="space-y-4">
                <div>
                  <h3 className="text-sm font-semibold">爬虫运行参数</h3>
                  <p className="text-xs text-muted-foreground">
                    这里是进程内立即生效的底层参数；采集节奏（请求间隔、长休眠、每批页数）在「采集中心 → 采集设置」统一调整。
                    <span className="block mt-1 text-amber-600">
                      批量采集任务启动时会按采集中心的值覆盖这两项，因此改这里只影响单帖补采等未走采集节奏的临时请求。
                    </span>
                  </p>
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-2">
                    <Label htmlFor="debug-min-delay">最小请求延迟（秒）</Label>
                    <Input
                      id="debug-min-delay"
                      type="number"
                      min={CRAWL_LIMITS.crawl_interval.min}
                      max={CRAWL_LIMITS.crawl_interval.max}
                      step={0.5}
                      value={runtime.min_delay}
                      onChange={(e) => setRuntime((prev) => ({ ...prev, min_delay: Number(e.target.value) }))}
                    />
                    <p className="text-xs text-muted-foreground">两次平台请求之间的下限。调小会更快但更容易触发 1059；必须小于最大值。</p>
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="debug-max-delay">最大请求延迟（秒）</Label>
                    <Input
                      id="debug-max-delay"
                      type="number"
                      min={CRAWL_LIMITS.crawl_interval.min}
                      max={CRAWL_LIMITS.crawl_interval.max}
                      step={0.5}
                      value={runtime.max_delay}
                      onChange={(e) => setRuntime((prev) => ({ ...prev, max_delay: Number(e.target.value) }))}
                    />
                    <p className="text-xs text-muted-foreground">两次平台请求之间的上限，实际等待会在最小与最大之间随机。调大更安全但更慢。</p>
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="debug-long-interval">长休眠间隔（请求数）</Label>
                    <Input
                      id="debug-long-interval"
                      type="number"
                      min={CRAWL_LIMITS.pages_per_batch.min}
                      max={CRAWL_LIMITS.pages_per_batch.max}
                      value={runtime.long_delay_interval}
                      onChange={(e) => setRuntime((prev) => ({ ...prev, long_delay_interval: Number(e.target.value) }))}
                    />
                    <p className="text-xs text-muted-foreground">每发多少个请求就长休眠一次。调小＝更早休息更稳；调大＝连发更多，长任务更容易被限流打断。</p>
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="debug-timestamp-offset">时间校正（毫秒）</Label>
                    <Input
                      id="debug-timestamp-offset"
                      type="number"
                      min={0}
                      max={1000}
                      value={runtime.timestamp_offset_ms}
                      onChange={(e) => setRuntime((prev) => ({ ...prev, timestamp_offset_ms: Number(e.target.value) }))}
                    />
                    <p className="text-xs text-muted-foreground">给本地时间加一点偏移，用来兜住与本机时钟的细微差；一般保持 1 毫秒即可，调大会让增量判断偏向漏采。</p>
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
                <p className="text-xs text-muted-foreground">打开后平台请求会打印完整请求与响应摘要，排障时有用；日常开着会明显增大日志体积，排查完建议关掉。</p>
              </section>

              {hasOpenFolderApi && (
                <section className="space-y-3">
                  <div>
                    <h3 className="text-sm font-semibold">维护</h3>
                    <p className="text-xs text-muted-foreground">仅在桌面客户端中显示。</p>
                  </div>
                  <Button type="button" variant="outline" onClick={() => void handleOpenFolder()} className="flex items-center gap-2">
                    <FolderOpen className="h-4 w-4" />
                    打开本地数据库目录
                  </Button>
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
