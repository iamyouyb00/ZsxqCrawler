'use client';

import { useEffect, useState } from 'react';
import { Activity, AlertCircle, Download, FolderOpen, Loader2, RefreshCw, Settings2, ShieldCheck, Wrench } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import CrawlSettingsDialog from '@/components/CrawlSettingsDialog';
import DownloadSettingsDialog from '@/components/DownloadSettingsDialog';
import McpPromptDialog from '@/components/McpPromptDialog';
import ProductShell from '@/components/ProductShell';
import SystemSettingsDialog from '@/components/SystemSettingsDialog';
import { apiClient, CrawlSettings, DownloaderRuntimeSettings } from '@/lib/api';

export default function SettingsPage() {
  const [crawlOpen, setCrawlOpen] = useState(false);
  const [downloadOpen, setDownloadOpen] = useState(false);
  const [crawlSettings, setCrawlSettings] = useState<CrawlSettings>({
    crawl_interval_min: 2,
    crawl_interval_max: 5,
    long_sleep_interval_min: 180,
    long_sleep_interval_max: 300,
    pages_per_batch: 15,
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
  const [settingsLoading, setSettingsLoading] = useState(true);
  const [settingsError, setSettingsError] = useState<string | null>(null);
  const [settingsReloadKey, setSettingsReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setSettingsLoading(true);
    setSettingsError(null);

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
        setSettingsError(`设置加载失败（${failures.join('；')}）`);
      }
    }).finally(() => {
      if (!cancelled) setSettingsLoading(false);
    });

    return () => {
      cancelled = true;
    };
  }, [settingsReloadKey]);

  return (
    <ProductShell title="系统设置" description="常规、采集、下载、桌面集成与高级工具">
      {settingsLoading && (
        <div role="status" className="mb-4 flex items-center gap-2 rounded-lg border border-border bg-muted/30 p-3 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          正在加载设置...
        </div>
      )}
      {!settingsLoading && settingsError && (
        <div role="alert" className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
          <span className="flex min-w-0 items-center gap-2"><AlertCircle className="h-4 w-4 shrink-0" />{settingsError}</span>
          <Button type="button" size="sm" variant="outline" onClick={() => setSettingsReloadKey((value) => value + 1)}>
            <RefreshCw className="mr-2 h-4 w-4" />
            重试
          </Button>
        </div>
      )}
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3" aria-busy={settingsLoading}>
        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Settings2 className="h-4 w-4" />常规与桌面集成</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">配置 Cookie、下载目录、数据库路径、开机自启与打开数据目录。</p>
            <SystemSettingsDialog />
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Activity className="h-4 w-4" />采集设置</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">请求间隔、长休眠、每批页数、轻量同步窗口与采集时图片保存策略；话题、评论、文件与图片请求都按这里的节奏执行。</p>
            <Button variant="outline" onClick={() => setCrawlOpen(true)} disabled={settingsLoading}>编辑采集设置</Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Download className="h-4 w-4" />下载设置</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">文件下载间隔、长休眠与批次大小。</p>
            <Button variant="outline" onClick={() => setDownloadOpen(true)} disabled={settingsLoading}>编辑下载设置</Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><FolderOpen className="h-4 w-4" />数据目录</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">数据目录、导入导出、PDF 导出统一在数据中心管理。</p>
            <Button asChild variant="outline"><a href="/data">打开数据中心</a></Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><ShieldCheck className="h-4 w-4" />授权与安全</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">查看试用状态、激活信息与版本更新入口。</p>
            <Button asChild variant="outline"><a href="/license">授权与关于</a></Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Wrench className="h-4 w-4" />高级工具</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">MCP 提示词等开发者能力集中放置，普通用户可忽略。</p>
            <McpPromptDialog compact />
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
        downloadInterval={downloadSettings.download_interval_max}
        longSleepInterval={downloadSettings.long_delay_max}
        filesPerBatch={10}
        onSettingsChange={() => undefined}
      />
    </ProductShell>
  );
}
