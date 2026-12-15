'use client';

import { useEffect, useState } from 'react';
import { Activity, AlertCircle, Download, Loader2, RefreshCw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import CrawlSettingsDialog from '@/components/CrawlSettingsDialog';
import DownloadSettingsDialog from '@/components/DownloadSettingsDialog';
import RuntimeSettingsDialog from '@/components/RuntimeSettingsDialog';
import { apiClient, CrawlSettings, DownloaderRuntimeSettings } from '@/lib/api';

/**
 * 采集节奏与下载节奏设置卡：从「系统设置」页移到采集中心，
 * 与创建采集任务的入口放在一起，参数含义直接对应任务执行节奏。
 */
export default function CollectionPacingCards() {
  const [crawlOpen, setCrawlOpen] = useState(false);
  const [downloadOpen, setDownloadOpen] = useState(false);
  const [runtimeOpen, setRuntimeOpen] = useState(false);
  const [crawlSettings, setCrawlSettings] = useState<CrawlSettings>({
    crawl_interval_min: 5,
    crawl_interval_max: 10,
    long_sleep_interval_min: 300,
    long_sleep_interval_max: 600,
    pages_per_batch: 10,
    light_sync_days: 5,
    auto_save_images: false,
  });
  const [downloadSettings, setDownloadSettings] = useState<DownloaderRuntimeSettings>({
    download_interval_min: 15,
    download_interval_max: 30,
    long_delay_interval: 10,
    long_delay_min: 30,
    long_delay_max: 60,
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);

    Promise.allSettled([
      apiClient.getCrawlSettings(),
      apiClient.getDownloaderSettings(),
    ]).then(([crawlResult, downloadResult]) => {
      if (cancelled) return;

      if (crawlResult.status === 'fulfilled') {
        setCrawlSettings(crawlResult.value);
      }
      if (downloadResult.status === 'fulfilled') {
        setDownloadSettings(downloadResult.value);
      }

      const failures: string[] = [];
      if (crawlResult.status === 'rejected') {
        failures.push(`采集设置：${crawlResult.reason instanceof Error ? crawlResult.reason.message : String(crawlResult.reason)}`);
      }
      if (downloadResult.status === 'rejected') {
        failures.push(`下载设置：${downloadResult.reason instanceof Error ? downloadResult.reason.message : String(downloadResult.reason)}`);
      }
      if (failures.length > 0) {
        setError(`节奏设置加载失败（${failures.join('；')}）`);
      }
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });

    return () => {
      cancelled = true;
    };
  }, [reloadKey]);

  return (
    <div className="space-y-4" aria-busy={loading}>
      {!loading && error && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
          <span className="flex min-w-0 items-center gap-2"><AlertCircle className="h-4 w-4 shrink-0" />{error}</span>
          <Button type="button" size="sm" variant="outline" onClick={() => setReloadKey((value) => value + 1)}>
            <RefreshCw className="mr-2 h-4 w-4" />
            重试
          </Button>
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Activity className="h-4 w-4" />采集设置</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">
              请求间隔、长休眠、每批页数、轻量同步窗口与采集时图片保存策略；话题、评论、文件与图片请求都按这里的节奏执行。
              请求间隔调大＝更慢更安全，调小＝更快但更容易被平台返回 1059；每批页数相反，调小＝更早长休眠、更安全，调大＝更快但更易触发 1059。
            </p>
            {loading && (
              <div className="flex items-center gap-2 text-sm text-muted-foreground">
                <Loader2 className="h-4 w-4 animate-spin" />正在加载节奏设置…
              </div>
            )}
            <Button variant="outline" onClick={() => setCrawlOpen(true)} disabled={loading}>编辑采集设置</Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Download className="h-4 w-4" />下载设置</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">
              文件下载间隔、长休眠与多少文件触发一次长休眠（每批文件数）。调小＝单次任务更慢更安全；调大＝下得更快，更容易被限流。
            </p>
            <Button variant="outline" onClick={() => setDownloadOpen(true)} disabled={loading}>编辑下载设置</Button>
          </CardContent>
        </Card>

        <Card className="md:col-span-2">
          <CardHeader><CardTitle className="flex items-center gap-2"><RefreshCw className="h-4 w-4" />后台刷新与探测</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">
              页面轮询节奏（活跃 / 空闲）、窗口隐藏是否暂停、账号群列表与账号探测的缓存时长、手动同步冷却，
              以及「探测是否给采集让路」的闸门开关。保存后立即生效，不用重启。
            </p>
            <Button variant="outline" onClick={() => setRuntimeOpen(true)} disabled={loading}>编辑后台刷新设置</Button>
          </CardContent>
        </Card>
      </div>

      <CrawlSettingsDialog
        open={crawlOpen}
        onOpenChange={setCrawlOpen}
        crawlInterval={(crawlSettings.crawl_interval_max + crawlSettings.crawl_interval_min) / 2}
        longSleepInterval={(crawlSettings.long_sleep_interval_max + crawlSettings.long_sleep_interval_min) / 2}
        pagesPerBatch={crawlSettings.pages_per_batch}
        lightSyncDays={crawlSettings.light_sync_days}
        autoSaveImages={crawlSettings.auto_save_images}
        onSettingsChange={(values) => setCrawlSettings((prev) => ({
          ...prev,
          crawl_interval_min: values.crawlIntervalMin ?? prev.crawl_interval_min,
          crawl_interval_max: values.crawlIntervalMax ?? prev.crawl_interval_max,
          long_sleep_interval_min: values.longSleepIntervalMin ?? prev.long_sleep_interval_min,
          long_sleep_interval_max: values.longSleepIntervalMax ?? prev.long_sleep_interval_max,
          pages_per_batch: values.pagesPerBatch,
          light_sync_days: values.lightSyncDays ?? prev.light_sync_days,
          auto_save_images: values.autoSaveImages,
        }))}
      />

      <DownloadSettingsDialog
        open={downloadOpen}
        onOpenChange={setDownloadOpen}
        downloadInterval={(downloadSettings.download_interval_min + downloadSettings.download_interval_max) / 2}
        longSleepInterval={(downloadSettings.long_delay_min + downloadSettings.long_delay_max) / 2}
        filesPerBatch={downloadSettings.long_delay_interval}
        onSettingsChange={(values) => setDownloadSettings((prev) => ({
          ...prev,
          download_interval_min: values.downloadIntervalMin ?? prev.download_interval_min,
          download_interval_max: values.downloadIntervalMax ?? prev.download_interval_max,
          long_delay_min: values.longSleepIntervalMin ?? prev.long_delay_min,
          long_delay_max: values.longSleepIntervalMax ?? prev.long_delay_max,
          // 界面上只有一个「多少文件触发长休眠」，它同时就是后端的每批文件数
          long_delay_interval: values.filesPerBatch,
        }))}
      />

      <RuntimeSettingsDialog
        open={runtimeOpen}
        onOpenChange={setRuntimeOpen}
        onSaved={() => setReloadKey((value) => value + 1)}
      />
    </div>
  );
}
