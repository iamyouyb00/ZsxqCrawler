'use client';

import React, { useState, useEffect } from 'react';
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
import { Loader2 } from 'lucide-react';
import { apiClient } from '@/lib/api';
import { CRAWL_DEFAULTS } from '@/lib/crawl-defaults';
import { toast } from 'sonner';

interface CrawlSettingsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  crawlInterval: number;
  longSleepInterval: number;
  pagesPerBatch: number;
  lightSyncDays?: number;
  autoSaveImages?: boolean;
  onSettingsChange: (settings: {
    crawlInterval: number;
    longSleepInterval: number;
    pagesPerBatch: number;
    crawlIntervalMin?: number;
    crawlIntervalMax?: number;
    longSleepIntervalMin?: number;
    longSleepIntervalMax?: number;
    lightSyncDays?: number;
    autoSaveImages: boolean;
  }) => void;
}

export default function CrawlSettingsDialog({
  open,
  onOpenChange,
  crawlInterval,
  longSleepInterval,
  pagesPerBatch,
  lightSyncDays = CRAWL_DEFAULTS.light_sync_days,
  autoSaveImages = CRAWL_DEFAULTS.auto_save_images,
  onSettingsChange,
}: CrawlSettingsDialogProps) {
  const [, setLocalCrawlInterval] = useState<number | ''>(crawlInterval);
  const [, setLocalLongSleepInterval] = useState<number | ''>(longSleepInterval);
  const [localPagesPerBatch, setLocalPagesPerBatch] = useState<number | ''>(pagesPerBatch);
  const [localLightSyncDays, setLocalLightSyncDays] = useState<number | ''>(lightSyncDays);
  const [localAutoSaveImages, setLocalAutoSaveImages] = useState(autoSaveImages);

  // 范围设置状态（占位值取自 lib/crawl-defaults，与后端 CRAWL_SETTING_DEFAULTS 同一份）
  const [crawlIntervalMin, setCrawlIntervalMin] = useState<number | ''>(CRAWL_DEFAULTS.crawl_interval_min);
  const [crawlIntervalMax, setCrawlIntervalMax] = useState<number | ''>(CRAWL_DEFAULTS.crawl_interval_max);
  const [longSleepIntervalMin, setLongSleepIntervalMin] = useState<number | ''>(CRAWL_DEFAULTS.long_sleep_interval_min);
  const [longSleepIntervalMax, setLongSleepIntervalMax] = useState<number | ''>(CRAWL_DEFAULTS.long_sleep_interval_max);
  const [useRandomInterval, setUseRandomInterval] = useState(true);
  const [selectedPreset, setSelectedPreset] = useState<'fast' | 'standard' | 'safe' | null>('standard');
  const [saving, setSaving] = useState(false);

  // 当对话框打开时，从后端加载已持久化的爬取设置
  useEffect(() => {
    if (!open) return;
    setLocalCrawlInterval(crawlInterval);
    setLocalLongSleepInterval(longSleepInterval);
    setLocalPagesPerBatch(pagesPerBatch);
    setLocalLightSyncDays(lightSyncDays);
    setLocalAutoSaveImages(autoSaveImages);

    let cancelled = false;
    apiClient.getCrawlSettings()
      .then((settings) => {
        if (cancelled) return;
        setCrawlIntervalMin(settings.crawl_interval_min);
        setCrawlIntervalMax(settings.crawl_interval_max);
        setLongSleepIntervalMin(settings.long_sleep_interval_min);
        setLongSleepIntervalMax(settings.long_sleep_interval_max);
        setLocalPagesPerBatch(settings.pages_per_batch);
        setLocalLightSyncDays(settings.light_sync_days ?? 5);
        setLocalAutoSaveImages(settings.auto_save_images ?? false);
        setSelectedPreset(null);
      })
      .catch((error) => {
        console.warn('加载后端爬取设置失败，使用当前页面设置:', error);
      });

    return () => {
      cancelled = true;
    };
  }, [open, crawlInterval, longSleepInterval, pagesPerBatch, lightSyncDays, autoSaveImages]);

  const handleSave = async () => {
    // 确保所有值都有默认值
    const finalCrawlIntervalMin = Number(crawlIntervalMin || CRAWL_DEFAULTS.crawl_interval_min);
    const finalCrawlIntervalMax = Number(crawlIntervalMax || CRAWL_DEFAULTS.crawl_interval_max);
    const finalLongSleepIntervalMin = Number(longSleepIntervalMin || CRAWL_DEFAULTS.long_sleep_interval_min);
    const finalLongSleepIntervalMax = Number(longSleepIntervalMax || CRAWL_DEFAULTS.long_sleep_interval_max);
    const finalPagesPerBatch = Math.max(Number(localPagesPerBatch || CRAWL_DEFAULTS.pages_per_batch), 5);
    const finalLightSyncDays = Math.min(Math.max(Number(localLightSyncDays || 5), 1), 365);

    const settingsToSend = {
      crawlInterval: useRandomInterval
        ? (finalCrawlIntervalMin + finalCrawlIntervalMax) / 2
        : Math.round((finalCrawlIntervalMin + finalCrawlIntervalMax) / 2),
      longSleepInterval: useRandomInterval
        ? (finalLongSleepIntervalMin + finalLongSleepIntervalMax) / 2
        : Math.round((finalLongSleepIntervalMin + finalLongSleepIntervalMax) / 2),
      pagesPerBatch: finalPagesPerBatch,
      lightSyncDays: finalLightSyncDays,
      autoSaveImages: localAutoSaveImages,
      crawlIntervalMin: useRandomInterval ? finalCrawlIntervalMin : undefined,
      crawlIntervalMax: useRandomInterval ? finalCrawlIntervalMax : undefined,
      longSleepIntervalMin: useRandomInterval ? finalLongSleepIntervalMin : undefined,
      longSleepIntervalMax: useRandomInterval ? finalLongSleepIntervalMax : undefined,
    };

    setSaving(true);
    try {
      await apiClient.updateCrawlSettings({
        crawl_interval_min: finalCrawlIntervalMin,
        crawl_interval_max: finalCrawlIntervalMax,
        long_sleep_interval_min: finalLongSleepIntervalMin,
        long_sleep_interval_max: finalLongSleepIntervalMax,
        pages_per_batch: finalPagesPerBatch,
        light_sync_days: finalLightSyncDays,
        auto_save_images: localAutoSaveImages,
      });
      onSettingsChange(settingsToSend);
      toast.success('爬取设置已保存到后端');
      onOpenChange(false);
    } catch (error) {
      toast.error(`保存爬取设置失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setSaving(false);
    }
  };

  const handleCancel = () => {
    // 重置为原始值
    setLocalCrawlInterval(crawlInterval);
    setLocalLongSleepInterval(longSleepInterval);
    setLocalPagesPerBatch(pagesPerBatch);
    setLocalLightSyncDays(lightSyncDays);
    setLocalAutoSaveImages(autoSaveImages);
    onOpenChange(false);
  };

  const setPreset = (preset: 'fast' | 'standard' | 'safe') => {
    setUseRandomInterval(true);
    setSelectedPreset(preset);
    switch (preset) {
      case 'fast':
        setCrawlIntervalMin(1);
        setCrawlIntervalMax(3);
        setLongSleepIntervalMin(60);
        setLongSleepIntervalMax(120);
        setLocalPagesPerBatch(20);
        break;
      case 'standard':
        setCrawlIntervalMin(2);
        setCrawlIntervalMax(5);
        setLongSleepIntervalMin(180);
        setLongSleepIntervalMax(300);
        setLocalPagesPerBatch(15);
        break;
      case 'safe':
        setCrawlIntervalMin(5);
        setCrawlIntervalMax(10);
        setLongSleepIntervalMin(300);
        setLongSleepIntervalMax(600);
        setLocalPagesPerBatch(10);
        break;
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* 弹窗按视口限高：头尾固定、中段滚动，窗口再矮也能点到「保存设置」 */}
      <DialogContent className="max-h-[calc(100dvh-2rem)] grid-rows-[auto_minmax(0,1fr)_auto] sm:max-w-[500px]">
        <DialogHeader>
          <DialogTitle>采集频率设置</DialogTitle>
          <DialogDescription>
            设置请求间隔与长休眠触发页数，降低触发平台限流的风险。图片与文件请求会按比例折算为采集页数。
          </DialogDescription>
        </DialogHeader>

        <div className="min-h-0 space-y-4 overflow-y-auto overscroll-contain py-4 pr-1">
          <label className="flex cursor-pointer items-start gap-3 rounded-lg border border-slate-200 p-3">
            <input
              type="checkbox"
              checked={localAutoSaveImages}
              onChange={(event) => setLocalAutoSaveImages(event.target.checked)}
              className="mt-1 h-4 w-4 accent-blue-600"
            />
            <span className="space-y-1">
              <span className="block text-sm font-medium">采集完成后自动入库图片（单次最多 300 张）</span>
              <span className="block text-xs leading-5 text-slate-500">
                手动与定时采集共用此设置。开启后采集结束会自动创建图片入库任务，单次最多 300 张，剩余可在「资源管理」继续；关闭时只保存话题和图片链接，浏览网络图片不会写入数据库，仍可在话题旁单独保存。
              </span>
            </span>
          </label>
          {/* 间隔模式选择 */}
          <div className="space-y-2">
            <Label>间隔模式</Label>
            <div className="flex gap-2">
              <Button
                type="button"
                variant={useRandomInterval ? "default" : "outline"}
                size="sm"
                onClick={() => setUseRandomInterval(true)}
                className="flex-1"
              >
                随机间隔 (推荐)
              </Button>
              <Button
                type="button"
                variant={!useRandomInterval ? "default" : "outline"}
                size="sm"
                onClick={() => setUseRandomInterval(false)}
                className="flex-1"
              >
                固定间隔
              </Button>
            </div>
            <p className="text-xs text-gray-500">
              随机：每次请求后在区间内取随机秒数，最接近真人翻页，最不容易被限流；固定：始终使用区间中点（下面会算出具体秒数），节奏稳定但更容易被平台识别。
            </p>
          </div>

          {/* 爬取间隔范围 */}
          <div className="space-y-2">
            <Label>页面采集间隔范围（秒）</Label>
            <div className="flex gap-2 items-center">
              <Input
                type="number"
                min="1"
                max="60"
                value={crawlIntervalMin}
                onChange={(e) => {
                  const value = e.target.value;
                  if (value === '') {
                    setCrawlIntervalMin('');
                  } else {
                    const num = parseInt(value);
                    if (!isNaN(num)) {
                      setCrawlIntervalMin(num);
                    }
                  }
                }}
                onBlur={(e) => {
                  if (e.target.value === '') {
                    setCrawlIntervalMin(2);
                  }
                }}
                placeholder="2"
                className="flex-1"
              />
              <span className="text-sm text-gray-500">-</span>
              <Input
                type="number"
                min="1"
                max="60"
                value={crawlIntervalMax}
                onChange={(e) => {
                  const value = e.target.value;
                  if (value === '') {
                    setCrawlIntervalMax('');
                  } else {
                    const num = parseInt(value);
                    if (!isNaN(num)) {
                      setCrawlIntervalMax(num);
                    }
                  }
                }}
                onBlur={(e) => {
                  if (e.target.value === '') {
                    setCrawlIntervalMax(5);
                  }
                }}
                placeholder="5"
                className="flex-1"
              />
            </div>
            <p className="text-xs text-gray-500">
              {useRandomInterval
                ? '每次爬取页面后的随机等待时间范围'
                : `每次爬取页面后的固定等待时间 (取中间值: ${Math.round(((crawlIntervalMin || 0) + (crawlIntervalMax || 0)) / 2)}秒)`
              }
            </p>
          </div>

          {/* 长休眠间隔范围 */}
          <div className="space-y-2">
            <Label>长休眠间隔范围 (秒)</Label>
            <div className="flex gap-2 items-center">
              <Input
                type="number"
                min="60"
                max="3600"
                value={longSleepIntervalMin}
                onChange={(e) => {
                  const value = e.target.value;
                  if (value === '') {
                    setLongSleepIntervalMin('');
                  } else {
                    const num = parseInt(value);
                    if (!isNaN(num)) {
                      setLongSleepIntervalMin(num);
                    }
                  }
                }}
                onBlur={(e) => {
                  if (e.target.value === '') {
                    setLongSleepIntervalMin(180);
                  }
                }}
                placeholder="180"
                className="flex-1"
              />
              <span className="text-sm text-gray-500">-</span>
              <Input
                type="number"
                min="60"
                max="3600"
                value={longSleepIntervalMax}
                onChange={(e) => {
                  const value = e.target.value;
                  if (value === '') {
                    setLongSleepIntervalMax('');
                  } else {
                    const num = parseInt(value);
                    if (!isNaN(num)) {
                      setLongSleepIntervalMax(num);
                    }
                  }
                }}
                onBlur={(e) => {
                  if (e.target.value === '') {
                    setLongSleepIntervalMax(300);
                  }
                }}
                placeholder="300"
                className="flex-1"
              />
            </div>
            <p className="text-xs text-gray-500">
              {useRandomInterval
                ? '达到长休眠触发页数后的随机等待时间范围'
                : `达到长休眠触发页数后的固定等待时间（${Math.round(((longSleepIntervalMin || 0) + (longSleepIntervalMax || 0)) / 2)} 秒）`
              }
            </p>
          </div>

          {/* 批次大小 */}
          <div className="space-y-2">
            <Label>长休眠触发页数</Label>
            <Input
              type="number"
              min="5"
              max="50"
              value={localPagesPerBatch}
              onChange={(e) => {
                const value = e.target.value;
                if (value === '') {
                  setLocalPagesPerBatch('');
                } else {
                  const num = parseInt(value);
                  if (!isNaN(num)) {
                    setLocalPagesPerBatch(num);
                  }
                }
              }}
              onBlur={(e) => {
                if (e.target.value === '' || parseInt(e.target.value) < 5) {
                  setLocalPagesPerBatch(15);
                }
              }}
              placeholder="15"
            />
            <p className="text-xs text-gray-500">
              爬取多少个页面后触发长休眠（最小值：5页）
            </p>
          </div>

          {/* 轻量同步窗口 */}
          <div className="space-y-2">
            <Label>轻量同步窗口 (天)</Label>
            <Input
              type="number"
              min="1"
              max="365"
              value={localLightSyncDays}
              onChange={(e) => {
                const value = e.target.value;
                if (value === '') {
                  setLocalLightSyncDays('');
                } else {
                  const num = parseInt(value);
                  if (!isNaN(num)) {
                    setLocalLightSyncDays(num);
                  }
                }
              }}
              onBlur={(e) => {
                const num = parseInt(e.target.value);
                if (e.target.value === '' || isNaN(num) || num < 1) {
                  setLocalLightSyncDays(5);
                }
              }}
              placeholder="5"
            />
            <p className="text-xs text-gray-500">
              增量采集只同步最近 N 天内已入库话题的图片与评论计数，更早的话题直接跳过（默认 5 天，范围 1~365）
            </p>
          </div>

          {/* 快速配置 */}
          <div className="space-y-2">
            <Label>快速配置</Label>
            <div className="flex gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setPreset('fast')}
                className={`flex-1 ${
                  selectedPreset === 'fast'
                    ? 'bg-green-100 text-green-800 border-green-300 hover:bg-green-200'
                    : 'bg-gray-50 text-gray-500 border-gray-200 hover:bg-gray-100'
                }`}
              >
                快速
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setPreset('standard')}
                className={`flex-1 ${
                  selectedPreset === 'standard'
                    ? 'bg-blue-100 text-blue-800 border-blue-300 hover:bg-blue-200'
                    : 'bg-gray-50 text-gray-500 border-gray-200 hover:bg-gray-100'
                }`}
              >
                标准
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setPreset('safe')}
                className={`flex-1 ${
                  selectedPreset === 'safe'
                    ? 'bg-orange-100 text-orange-800 border-orange-300 hover:bg-orange-200'
                    : 'bg-gray-50 text-gray-500 border-gray-200 hover:bg-gray-100'
                }`}
              >
                安全
              </Button>
            </div>
            <div className="text-xs text-gray-500 space-y-1">
              <div>• 快速: 1-3秒间隔, 1-2分钟长休眠, 20页/批次</div>
              <div>• 标准: 2-5秒间隔, 3-5分钟长休眠, 15页/批次</div>
              <div>• 安全: 5-10秒间隔, 5-10分钟长休眠, 10页/批次</div>
            </div>
          </div>
        </div>

        <DialogFooter>
          <Button type="button" variant="outline" onClick={handleCancel}>
            取消
          </Button>
          <Button type="button" onClick={() => void handleSave()} disabled={saving}>
            {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}
            保存设置
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
