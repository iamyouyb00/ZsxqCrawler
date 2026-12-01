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
import { toast } from 'sonner';

interface DownloadSettingsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  downloadInterval: number;
  longSleepInterval: number;
  filesPerBatch: number;
  onSettingsChange: (settings: {
    downloadInterval: number;
    longSleepInterval: number;
    filesPerBatch: number;
    downloadIntervalMin?: number;
    downloadIntervalMax?: number;
    longSleepIntervalMin?: number;
    longSleepIntervalMax?: number;
  }) => void;
}

export default function DownloadSettingsDialog({
  open,
  onOpenChange,
  downloadInterval,
  longSleepInterval,
  filesPerBatch,
  onSettingsChange,
}: DownloadSettingsDialogProps) {
  const [, setLocalDownloadInterval] = useState<number | ''>(downloadInterval);
  const [, setLocalLongSleepInterval] = useState<number | ''>(longSleepInterval);
  const [localFilesPerBatch, setLocalFilesPerBatch] = useState<number | ''>(filesPerBatch);

  // 新增范围设置状态
  const [downloadIntervalMin, setDownloadIntervalMin] = useState<number | ''>(15);
  const [downloadIntervalMax, setDownloadIntervalMax] = useState<number | ''>(30);
  const [longSleepIntervalMin, setLongSleepIntervalMin] = useState<number | ''>(30);
  const [longSleepIntervalMax, setLongSleepIntervalMax] = useState<number | ''>(60);
  const [longDelayInterval, setLongDelayInterval] = useState<number>(10);
  const [useRandomInterval, setUseRandomInterval] = useState(true);
  const [selectedPreset, setSelectedPreset] = useState<'fast' | 'standard' | 'safe' | null>('fast');
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  // 当对话框打开时，从后端加载下载器设置
  useEffect(() => {
    if (!open) return;
    setSaveError(null);
    setLocalDownloadInterval(downloadInterval);
    setLocalLongSleepInterval(longSleepInterval);
    setLocalFilesPerBatch(filesPerBatch);

    let cancelled = false;
    apiClient.getDownloaderSettings()
      .then((settings) => {
        if (cancelled) return;
        setDownloadIntervalMin(settings.download_interval_min);
        setDownloadIntervalMax(settings.download_interval_max);
        setLongDelayInterval(settings.long_delay_interval);
        setLongSleepIntervalMin(settings.long_delay_min);
        setLongSleepIntervalMax(settings.long_delay_max);
        setSelectedPreset(null);
      })
      .catch((error) => {
        console.warn('加载后端下载器设置失败，使用当前页面设置:', error);
      });

    return () => {
      cancelled = true;
    };
  }, [open, downloadInterval, longSleepInterval, filesPerBatch]);

  const handleSave = async () => {
    // 确保所有值都有默认值
    const finalDownloadIntervalMin = Number(downloadIntervalMin || 15);
    const finalDownloadIntervalMax = Number(downloadIntervalMax || 30);
    // 长休眠下限可能来自配置（允许低至 10 秒），不能用 30 覆盖
    const finalLongSleepIntervalMin = Number(longSleepIntervalMin || 60);
    const finalLongSleepIntervalMax = Number(longSleepIntervalMax || 120);
    const finalFilesPerBatch = Number(localFilesPerBatch || 10);

    if (finalDownloadIntervalMin >= finalDownloadIntervalMax) {
      toast.error('随机下载间隔的最小值必须小于最大值');
      return;
    }
    if (finalLongSleepIntervalMin >= finalLongSleepIntervalMax) {
      toast.error('长休眠区间的最小值必须小于最大值');
      return;
    }

    const settingsToSend = {
      downloadInterval: useRandomInterval
        ? (finalDownloadIntervalMin + finalDownloadIntervalMax) / 2
        : Math.round((finalDownloadIntervalMin + finalDownloadIntervalMax) / 2),
      longSleepInterval: useRandomInterval
        ? (finalLongSleepIntervalMin + finalLongSleepIntervalMax) / 2
        : Math.round((finalLongSleepIntervalMin + finalLongSleepIntervalMax) / 2),
      filesPerBatch: finalFilesPerBatch,
      downloadIntervalMin: useRandomInterval ? finalDownloadIntervalMin : undefined,
      downloadIntervalMax: useRandomInterval ? finalDownloadIntervalMax : undefined,
      longSleepIntervalMin: useRandomInterval ? finalLongSleepIntervalMin : undefined,
      longSleepIntervalMax: useRandomInterval ? finalLongSleepIntervalMax : undefined,
    };

    setSaving(true);
    setSaveError(null);
    try {
      await apiClient.updateDownloaderSettings({
        download_interval_min: finalDownloadIntervalMin,
        download_interval_max: finalDownloadIntervalMax,
        long_delay_interval: longDelayInterval,
        long_delay_min: finalLongSleepIntervalMin,
        long_delay_max: finalLongSleepIntervalMax,
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      console.error('更新后端下载器设置失败:', error);
      setSaveError(`保存失败：${message}`);
      toast.error(`保存下载设置失败：${message}`, { duration: 8000 });
      return;
    } finally {
      setSaving(false);
    }

    onSettingsChange(settingsToSend);
    toast.success('下载设置已保存到后端');
    onOpenChange(false);
  };

  const handleCancel = () => {
    // 重置为原始值
    setLocalDownloadInterval(downloadInterval);
    setLocalLongSleepInterval(longSleepInterval);
    setLocalFilesPerBatch(filesPerBatch);
    onOpenChange(false);
  };

  const setPreset = (preset: 'fast' | 'standard' | 'safe') => {
    setUseRandomInterval(true);
    setSelectedPreset(preset);
    switch (preset) {
      case 'fast':
        setDownloadIntervalMin(15);
        setDownloadIntervalMax(30);
        setLongSleepIntervalMin(30);
        setLongSleepIntervalMax(60);
        setLocalFilesPerBatch(30);
        break;
      case 'standard':
        setDownloadIntervalMin(30);
        setDownloadIntervalMax(60);
        setLongSleepIntervalMin(60);
        setLongSleepIntervalMax(180);
        setLocalFilesPerBatch(15);
        break;
      case 'safe':
        setDownloadIntervalMin(60);
        setDownloadIntervalMax(180);
        setLongSleepIntervalMin(180);
        setLongSleepIntervalMax(300);
        setLocalFilesPerBatch(5);
        break;
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* 与采集设置一致：视口限高，头尾固定、中段滚动 */}
      <DialogContent className="max-h-[calc(100dvh-2rem)] grid-rows-[auto_minmax(0,1fr)_auto] sm:max-w-[500px]">
        <DialogHeader>
          <DialogTitle>下载频率设置</DialogTitle>
          <DialogDescription>
            设置文件下载间隔、长休眠触发数量与每批处理数量，降低触发平台限流的风险。
          </DialogDescription>
        </DialogHeader>

        <div className="min-h-0 space-y-4 overflow-y-auto overscroll-contain py-4 pr-1">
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
          </div>

          {/* 下载间隔范围 */}
          <div className="space-y-2">
            <Label>下载间隔范围 (秒)</Label>
            <div className="flex gap-2 items-center">
              <Input
                type="number"
                min="1"
                max="300"
                value={downloadIntervalMin}
                onChange={(e) => {
                  const value = e.target.value;
                  if (value === '') {
                    setDownloadIntervalMin('');
                  } else {
                    const num = parseInt(value);
                    if (!isNaN(num)) {
                      setDownloadIntervalMin(num);
                    }
                  }
                }}
                onBlur={(e) => {
                  if (e.target.value === '') {
                    setDownloadIntervalMin(15);
                  }
                }}
                placeholder="15"
                className="flex-1"
              />
              <span className="text-sm text-gray-500">-</span>
              <Input
                type="number"
                min="1"
                max="300"
                value={downloadIntervalMax}
                onChange={(e) => {
                  const value = e.target.value;
                  if (value === '') {
                    setDownloadIntervalMax('');
                  } else {
                    const num = parseInt(value);
                    if (!isNaN(num)) {
                      setDownloadIntervalMax(num);
                    }
                  }
                }}
                onBlur={(e) => {
                  if (e.target.value === '') {
                    setDownloadIntervalMax(30);
                  }
                }}
                placeholder="30"
                className="flex-1"
              />
            </div>
            <p className="text-xs text-gray-500">
              {useRandomInterval
                ? '每次下载文件后的随机等待时间范围'
                : `每次下载文件后的固定等待时间 (取中间值: ${Math.round(((downloadIntervalMin || 0) + (downloadIntervalMax || 0)) / 2)}秒)`
              }
            </p>
          </div>

          {/* 长休眠间隔范围 */}
          <div className="space-y-2">
            <Label>长休眠间隔范围 (秒)</Label>
            <div className="flex gap-2 items-center">
              <Input
                type="number"
                min="10"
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
                    setLongSleepIntervalMin(30);
                  }
                }}
                placeholder="30"
                className="flex-1"
              />
              <span className="text-sm text-gray-500">-</span>
              <Input
                type="number"
                min="10"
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
                    setLongSleepIntervalMax(60);
                  }
                }}
                placeholder="60"
                className="flex-1"
              />
            </div>
            <p className="text-xs text-gray-500">
              {useRandomInterval
                ? '达到每批文件数量后的随机等待时间范围'
                : `达到每批文件数量后的固定等待时间（${Math.round(((longSleepIntervalMin || 0) + (longSleepIntervalMax || 0)) / 2)} 秒）`
              }
            </p>
          </div>

          <div className="space-y-2">
            <Label htmlFor="longDelayInterval">额外长休眠间隔（批次）</Label>
            <Input
              id="longDelayInterval"
              type="number"
              min="1"
              max="100"
              value={longDelayInterval}
              onChange={(e) => setLongDelayInterval(Number(e.target.value) || 10)}
            />
            <p className="text-xs text-gray-500">每完成多少个批次，额外触发一次长休眠；留空时使用默认值。</p>
          </div>

          {/* 批次大小 */}
          <div className="space-y-2">
            <Label htmlFor="filesPerBatch">每批文件数量</Label>
            <Input
              id="filesPerBatch"
              type="number"
              min="1"
              max="100"
              step="1"
              value={localFilesPerBatch}
              onChange={(e) => {
                const value = e.target.value;
                if (value === '') {
                  setLocalFilesPerBatch('');
                } else {
                  const num = parseInt(value);
                  if (!isNaN(num)) {
                    setLocalFilesPerBatch(num);
                  }
                }
              }}
              onBlur={(e) => {
                if (e.target.value === '') {
                  setLocalFilesPerBatch(10);
                }
              }}
              placeholder="10"
            />
            <p className="text-xs text-gray-500">下载多少个文件后触发长休眠</p>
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
              <div>• 快速: 15-30秒间隔, 30秒-1分钟长休眠, 30个文件/批次</div>
              <div>• 标准: 30秒-1分钟间隔, 1-3分钟长休眠, 15个文件/批次</div>
              <div>• 安全: 1-3分钟间隔, 3-5分钟长休眠, 5个文件/批次</div>
            </div>
          </div>
        </div>

        <div className="space-y-2">
          {saveError && (
            <p role="alert" className="text-sm text-destructive">{saveError}</p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={handleCancel} disabled={saving}>
              取消
            </Button>
            <Button type="button" onClick={() => void handleSave()} disabled={saving}>
              {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}
              保存设置
            </Button>
          </DialogFooter>
        </div>
      </DialogContent>
    </Dialog>
  );
}
