'use client';

import { useEffect, useState } from 'react';
import { Activity, Download, FolderOpen, Settings2, ShieldCheck, Wrench } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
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
  });
  const [downloadSettings, setDownloadSettings] = useState<DownloaderRuntimeSettings>({
    download_interval_min: 15,
    download_interval_max: 30,
    long_delay_interval: 10,
    long_delay_min: 30,
    long_delay_max: 60,
  });

  useEffect(() => {
    apiClient.getCrawlSettings().then(setCrawlSettings).catch(() => undefined);
    apiClient.getDownloaderSettings().then(setDownloadSettings).catch(() => undefined);
  }, []);

  return (
    <ProductShell title="系统设置" description="常规、采集、下载、桌面集成与高级工具">
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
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
            <p className="text-sm text-muted-foreground">请求间隔、长休眠、每批页数与轻量同步窗口，保存后写入配置；话题、评论、文件与图片入库都按这里的节奏请求。</p>
            <Button variant="outline" onClick={() => setCrawlOpen(true)}>编辑采集设置</Button>
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Download className="h-4 w-4" />下载设置</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">文件下载间隔、长休眠与批次大小。</p>
            <Button variant="outline" onClick={() => setDownloadOpen(true)}>编辑下载设置</Button>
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
        onSettingsChange={(values) => setCrawlSettings((prev) => ({
          ...prev,
          crawl_interval_min: values.crawlIntervalMin ?? prev.crawl_interval_min,
          crawl_interval_max: values.crawlIntervalMax ?? prev.crawl_interval_max,
          long_sleep_interval_min: values.longSleepIntervalMin ?? prev.long_sleep_interval_min,
          long_sleep_interval_max: values.longSleepIntervalMax ?? prev.long_sleep_interval_max,
          pages_per_batch: values.pagesPerBatch,
          light_sync_days: values.lightSyncDays ?? prev.light_sync_days,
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
