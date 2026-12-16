'use client';

import React from 'react';
import { useSearchParams, useRouter } from 'next/navigation';
import { useState, useEffect, useRef, memo, useCallback, useMemo } from 'react';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger } from '@/components/ui/alert-dialog';
import { ArrowLeft, MessageSquare, Clock, Search, Download, BarChart3, FileText, RefreshCw, Heart, MessageCircle, TrendingUp, Calendar, Trash2, Settings, File, FileImage, FileVideo, FileAudio, Archive, ExternalLink, RotateCcw, BookOpen, Loader2, Star, Sparkles, Database, FolderOpen, ChevronDown, ListFilter, Play, Image as ImageIcon } from 'lucide-react';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { apiClient, Group, GroupStats, Topic, FileStatus, FileStats, Account, AccountSelf, GapCandidate, Task, TopicImageStatus } from '@/lib/api';
import { getTaskStatusLabel, getTaskTypeLabel } from '@/lib/task-utils';
import { toast } from 'sonner';
import SafeImage from '@/components/SafeImage';
import Avatar from '@/components/Avatar';
import TaskLogViewer from '@/components/TaskLogViewer';
import { ScrollArea } from '@/components/ui/scroll-area';
import { createSafeHtmlWithHighlight, extractPlainText } from '@/lib/zsxq-content-renderer';
import { getSafeHttpUrl } from '@/lib/safe-url';
import DownloadSettingsDialog from '@/components/DownloadSettingsDialog';
import SchedulePanel from '@/components/SchedulePanel';
import CrawlSettingsDialog from '@/components/CrawlSettingsDialog';
import ImageGallery from '@/components/ImageGallery';
import ProductShell from '@/components/ProductShell';
import GroupOverviewTab from '@/components/group-detail/GroupOverviewTab';
import GroupFilesTab from '@/components/group-detail/GroupFilesTab';
import GroupSettingsTab from '@/components/group-detail/GroupSettingsTab';
import GroupStatsTab from '@/components/group-detail/GroupStatsTab';
import { createSerialPoller } from '@/lib/serial-poller';

interface TopicTag {
  tag_id: number;
  tag_name: string;
  topic_count: number;
}

interface FileDownloadOperation {
  groupId: number;
  fileId: number;
  taskId?: string;
  controller: AbortController;
  stopPolling?: () => void;
}

const TAG_ROW_HEIGHT = 28;
const TAG_ROW_OVERSCAN = 5;
const TAG_ROW_GAP = 6;
const DEFAULT_TAG_LIST_WIDTH = 288;

// 标签是可换行 chip，按估算宽度预先分行，再只渲染可视行，避免大量标签撑高左侧卡片。
const estimateTagChipWidth = (tag: TopicTag): number => {
  const text = `${tag.tag_name} (${tag.topic_count})`;
  let textWidth = 0;

  for (const char of Array.from(text)) {
    if (/[\u4e00-\u9fff]/.test(char)) {
      textWidth += 12;
    } else if (/[A-Z]/.test(char)) {
      textWidth += 8;
    } else {
      textWidth += 7;
    }
  }

  // 额外空间包含左右 padding、边框和计数前的间距。
  return Math.ceil(textWidth + 24);
};

const buildVirtualTagRows = (tags: TopicTag[], containerWidth: number): TopicTag[][] => {
  const safeWidth = Math.max(120, containerWidth || DEFAULT_TAG_LIST_WIDTH);
  const rows: TopicTag[][] = [];
  let currentRow: TopicTag[] = [];
  let currentWidth = 0;

  tags.forEach((tag) => {
    const chipWidth = Math.min(estimateTagChipWidth(tag), safeWidth);
    const nextWidth = currentRow.length === 0
      ? chipWidth
      : currentWidth + TAG_ROW_GAP + chipWidth;

    if (currentRow.length > 0 && nextWidth > safeWidth) {
      rows.push(currentRow);
      currentRow = [tag];
      currentWidth = chipWidth;
      return;
    }

    currentRow.push(tag);
    currentWidth = nextWidth;
  });

  if (currentRow.length > 0) {
    rows.push(currentRow);
  }

  return rows;
};

const VirtualizedTagList = memo(function VirtualizedTagList({
  tags,
  selectedTag,
  onSelectTag,
}: {
  tags: TopicTag[];
  selectedTag: number | null;
  onSelectTag: (tagId: number) => void;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportSize, setViewportSize] = useState({
    height: 0,
    width: DEFAULT_TAG_LIST_WIDTH,
  });

  useEffect(() => {
    const node = scrollRef.current;
    if (!node) {
      return;
    }

    const updateSize = () => {
      setViewportSize({
        height: node.clientHeight,
        width: node.clientWidth || DEFAULT_TAG_LIST_WIDTH,
      });
    };

    updateSize();

    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', updateSize);
      return () => window.removeEventListener('resize', updateSize);
    }

    const resizeObserver = new ResizeObserver(updateSize);
    resizeObserver.observe(node);
    return () => resizeObserver.disconnect();
  }, []);

  const rows = useMemo(
    () => buildVirtualTagRows(tags, viewportSize.width),
    [tags, viewportSize.width],
  );

  const totalHeight = rows.length * TAG_ROW_HEIGHT;
  const maxScrollTop = Math.max(0, totalHeight - viewportSize.height);
  const effectiveScrollTop = Math.min(scrollTop, maxScrollTop);

  useEffect(() => {
    if (scrollTop === effectiveScrollTop) {
      return;
    }

    setScrollTop(effectiveScrollTop);
    if (scrollRef.current) {
      scrollRef.current.scrollTop = effectiveScrollTop;
    }
  }, [effectiveScrollTop, scrollTop]);

  const startIndex = Math.max(
    0,
    Math.floor(effectiveScrollTop / TAG_ROW_HEIGHT) - TAG_ROW_OVERSCAN,
  );
  const visibleRowCount = Math.ceil(viewportSize.height / TAG_ROW_HEIGHT) + TAG_ROW_OVERSCAN * 2;
  const endIndex = Math.min(rows.length, startIndex + visibleRowCount);
  const visibleRows = rows.slice(startIndex, endIndex);

  return (
    <div
      ref={scrollRef}
      className="min-h-[120px] flex-1 overflow-y-auto pr-1"
      onScroll={(event) => setScrollTop(event.currentTarget.scrollTop)}
    >
      <div className="relative" style={{ height: totalHeight }}>
        <div
          className="absolute left-0 right-0 top-0"
          style={{ transform: `translateY(${startIndex * TAG_ROW_HEIGHT}px)` }}
        >
          {visibleRows.map((row, rowOffset) => {
            const rowIndex = startIndex + rowOffset;

            return (
              <div
                key={`${rowIndex}-${row[0]?.tag_id ?? 'empty'}`}
                className="flex items-start gap-1.5"
                style={{ height: TAG_ROW_HEIGHT }}
              >
                {row.map((tag) => (
                  <button
                    type="button"
                    key={tag.tag_id}
                    title={`${tag.tag_name} (${tag.topic_count})`}
                    onClick={() => onSelectTag(tag.tag_id)}
                    className={`inline-flex max-w-full items-center rounded border px-1.5 py-0.5 text-xs font-medium transition-colors ${
                      selectedTag === tag.tag_id
                        ? 'border-blue-200 bg-blue-100 text-blue-800'
                        : 'border-gray-200 bg-gray-100 text-gray-700 hover:bg-gray-200'
                    }`}
                  >
                    <span className="truncate">{tag.tag_name}</span>
                    <span className="ml-1 flex-shrink-0 text-xs opacity-75">({tag.topic_count})</span>
                  </button>
                ))}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
});

export default function GroupDetailPage() {
  return (
    <React.Suspense fallback={<div className="p-6 text-sm text-muted-foreground">加载中...</div>}>
      <GroupDetailPageContent />
    </React.Suspense>
  );
}

function GroupDetailPageContent() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const groupId = parseInt(searchParams.get('groupId') || '0');

  const [group, setGroup] = useState<Group | null>(null);
  const [groupStats, setGroupStats] = useState<GroupStats | null>(null);
  const [topics, setTopics] = useState<Topic[]>([]);
  const [loading, setLoading] = useState(true);
  const [topicsLoading, setTopicsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searchTerm, setSearchTerm] = useState('');
  const [currentPage, setCurrentPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [crawlLoading, setCrawlLoading] = useState<string | null>(null);
  const [fileLoading, setFileLoading] = useState<string | null>(null);
  const [recentTasks, setRecentTasks] = useState<any[]>([]);
  // 当前群组的全部任务（含采集中心创建的任务），用于任务日志页选择与自动关联
  const [groupTasks, setGroupTasks] = useState<Task[]>([]);
  const [currentTaskId, setCurrentTaskId] = useState<string | null>(null);
  const [activeMode, setActiveMode] = useState<'crawl' | 'download' | 'resources'>('crawl');
  const [activeTab, setActiveTab] = useState('topics');
  const [scheduleDialogOpen, setScheduleDialogOpen] = useState(false);
  const [retryCount, setRetryCount] = useState(0);
  const [isRetrying, setIsRetrying] = useState(false);
  // 注意：topic_id 可能超过 JS 安全整数范围，这里统一按字符串处理 ID
  const [expandedComments, setExpandedComments] = useState<Set<string>>(new Set());
  const [expandedContent, setExpandedContent] = useState<Set<string>>(new Set());

  const [localFileCount, setLocalFileCount] = useState<number>(0);
  const [fileStats, setFileStats] = useState<FileStats | null>(null);
  const [singleFileIds, setSingleFileIds] = useState<string>('');
  const [tags, setTags] = useState<any[]>([]);
  const [selectedTag, setSelectedTag] = useState<number | null>(null);
  // 本地收藏（仅保存在本地数据库，与知识星球平台的“收藏”无关）
  const [localFavoriteFilter, setLocalFavoriteFilter] = useState(false);
  // 精华主题筛选：平台标记 digested=true 的话题（scope=digests 采集入库）
  const [digestFilter, setDigestFilter] = useState(false);
  const [digestCount, setDigestCount] = useState(0);
  const [fetchingDigests, setFetchingDigests] = useState(false);
  // 收藏合计数量（本地 ∪ 平台），以及平台侧的数量与最近同步时间
  const [localFavoriteCount, setLocalFavoriteCount] = useState(0);
  const [favoritePlatformCount, setFavoritePlatformCount] = useState(0);
  const [favoriteLastSync, setFavoriteLastSync] = useState<string | null>(null);
  // snapshot of the browse state before entering the favorite-only view
  const favoriteViewRestoreRef = useRef<{
    page: number;
    selectedTag: number | null;
    digest: boolean;
    search: string;
  } | null>(null);
  const [favoriteSyncing, setFavoriteSyncing] = useState(false);
  // 平台收藏里「本地还没有正文」的条数：同步只缓存 ID，正文要靠补采任务逐条拉
  const [favoriteMissingCount, setFavoriteMissingCount] = useState(0);
  const [favoriteFetching, setFavoriteFetching] = useState(false);
  const [favoritePending, setFavoritePending] = useState<Set<string>>(new Set());
  const [selectedTopics, setSelectedTopics] = useState<Set<string>>(new Set());
  const [printDialogOpen, setPrintDialogOpen] = useState(false);
  const [pdfMode, setPdfMode] = useState<'selected' | 'first' | 'all'>('selected');
  const [pdfFirstCount, setPdfFirstCount] = useState(20);
  const [pdfIncludeComments, setPdfIncludeComments] = useState(true);
  const [pdfExporting, setPdfExporting] = useState(false);
  // 导出格式：pdf（默认）、docx（Word）或 csv（一行一个话题的表格）
  const [exportFormat, setExportFormat] = useState<'pdf' | 'docx' | 'csv'>('pdf');
  // 仅 Word 支持把图片嵌入文档；默认开启，便于离线单文件阅读
  const [exportIncludeImages, setExportIncludeImages] = useState(true);
  const [tagsLoading, setTagsLoading] = useState(false);
  const [fetchingComments, setFetchingComments] = useState<Set<string>>(new Set());
  const [refreshingTopics, setRefreshingTopics] = useState<Set<string>>(new Set());
  const [imageSavePending, setImageSavePending] = useState<Set<string>>(new Set());
  const [imageSaveTasks, setImageSaveTasks] = useState<Map<string, string>>(new Map());
  const imageSavePollingRef = useRef(false);
  const [deletingTopics, setDeletingTopics] = useState<Set<string>>(new Set());
  const [cacheInfo, setCacheInfo] = useState<any>(null);
  const [blobStats, setBlobStats] = useState<Record<string, Record<string, number>> | null>(null);
  const [backfillingBlobs, setBackfillingBlobs] = useState(false);
  const [retryingSkippedBlobs, setRetryingSkippedBlobs] = useState(false);
  const [repairingPlaceholders, setRepairingPlaceholders] = useState(false);
  const [clearingCache, setClearingCache] = useState(false);
  const [fileStatuses, setFileStatuses] = useState<Map<number, FileStatus>>(new Map());
  const [downloadingFiles, setDownloadingFiles] = useState<Set<number>>(new Set());

  // 账号相关
  const [groupAccount, setGroupAccount] = useState<Account | null>(null);
  const [accountSelf, setAccountSelf] = useState<AccountSelf | null>(null);

  // 专栏相关
  const [hasColumns, setHasColumns] = useState<boolean>(false);
  const [columnsTitle, setColumnsTitle] = useState<string | null>(null);
  // 跳转到专栏页时的过渡状态：用于在点击瞬间显示全屏加载遮罩，
  // 避免 Next.js 路由 chunk 加载或专栏页接口请求期间出现"点击无反应"。
  const [navigatingToColumns, setNavigatingToColumns] = useState<boolean>(false);






  // 话题详情缓存：key 使用字符串形式的 topic_id，避免大整数精度问题
  const [topicDetails, setTopicDetails] = useState<Map<string, any>>(new Map());
  const topicDetailsRef = useRef<Map<string, any>>(new Map());
  const topicsGroupIdRef = useRef<number | null>(null);
  const inFlightRef = useRef<Map<string, Promise<any>>>(new Map());
  const groupRequestGenerationRef = useRef(0);
  const topicsRequestGenerationRef = useRef(0);
  const recentTasksGenerationRef = useRef(0);
  const groupIdRef = useRef(groupId);
  groupIdRef.current = groupId;
  const mountedRef = useRef(true);
  const pdfOperationRef = useRef<{
    controller: AbortController;
    timer: number | null;
    loadingToast?: string | number;
  } | null>(null);
  const scrollAreaRef = useRef<HTMLDivElement>(null);
  const fileDownloadOperationsRef = useRef(new Map<string, FileDownloadOperation>());
  const recentTasksInFlightRef = useRef<Promise<void> | null>(null);
  const recentTasksControllerRef = useRef<AbortController | null>(null);
  const recentTasksSignalRef = useRef<AbortSignal | null>(null);

  const clearFileDownloadOperations = useCallback(() => {
    for (const operation of fileDownloadOperationsRef.current.values()) {
      operation.stopPolling?.();
      operation.controller.abort();
    }
    fileDownloadOperationsRef.current.clear();
  }, []);

  const cancelPdfOperation = () => {
    const operation = pdfOperationRef.current;
    if (!operation) return;
    operation.controller.abort();
    if (operation.timer !== null) window.clearTimeout(operation.timer);
    if (operation.loadingToast !== undefined) toast.dismiss(operation.loadingToast);
    pdfOperationRef.current = null;
  };

  const handleSelectTag = useCallback((tagId: number) => {
    // 标签筛选与“只看收藏”互斥，避免筛选条件互相覆盖
    setLocalFavoriteFilter(false);
    setSelectedTag((currentTag) => (currentTag === tagId ? null : tagId));
    setCurrentPage(1);
  }, []);



  // 估算评论高度的函数
  const estimateCommentHeight = (comment: any): number => {
    const baseHeight = 40; // 头像和用户名行的基础高度
    const textContent = extractPlainText(comment.text);
    const lineCount = Math.max(1, textContent.split('\n').length);
    const textHeight = lineCount * 16; // 每行大约16px
    const imageHeight = comment.images && comment.images.length > 0 ? 72 : 0; // 图片高度64px + margin 8px
    const padding = 16; // 内边距

    return baseHeight + textHeight + imageHeight + padding;
  };

  // 计算在指定高度内能完全显示的评论数量
  const calculateVisibleComments = (comments: any[], maxHeight: number = 180): number => {
    let totalHeight = 0;
    let visibleCount = 0;

    for (let i = 0; i < comments.length; i++) {
      const commentHeight = estimateCommentHeight(comments[i]);
      if (totalHeight + commentHeight <= maxHeight) {
        totalHeight += commentHeight;
        visibleCount++;
      } else {
        break;
      }
    }

    // 确保至少显示3条评论，除非总评论数少于3条
    const minComments = Math.min(3, comments.length);
    visibleCount = Math.max(minComments, visibleCount);

    return visibleCount;
  };

  // 下载间隔控制配置：初值先占位，挂载时从后端配置（config.toml [crawl]）同步，
// 避免页面硬编码值作为显式参数覆盖系统设置。
  const [downloadInterval, setDownloadInterval] = useState<number>(1.0);
  const [longSleepInterval, setLongSleepInterval] = useState<number>(60.0);
  const [filesPerBatch, setFilesPerBatch] = useState<number>(10);
  const [showSettingsDialog, setShowSettingsDialog] = useState<boolean>(false);

  // 随机间隔范围设置
  const [downloadIntervalMin, setDownloadIntervalMin] = useState<number>(15);
  const [downloadIntervalMax, setDownloadIntervalMax] = useState<number>(30);
  const [longSleepIntervalMin, setLongSleepIntervalMin] = useState<number>(30);
  const [longSleepIntervalMax, setLongSleepIntervalMax] = useState<number>(60);
  const [useRandomInterval, setUseRandomInterval] = useState<boolean>(true);

  // 把后端保存的下载节奏同步到页面状态，使「采集中心 → 下载设置」对任务生效
  useEffect(() => {
    let cancelled = false;
    apiClient.getDownloaderSettings()
      .then((settings) => {
        if (cancelled) return;
        setDownloadIntervalMin(settings.download_interval_min);
        setDownloadIntervalMax(settings.download_interval_max);
        setLongSleepIntervalMin(settings.long_delay_min);
        setLongSleepIntervalMax(settings.long_delay_max);
        setFilesPerBatch(settings.long_delay_interval);
        setDownloadInterval(Math.round((settings.download_interval_min + settings.download_interval_max) / 2));
        setLongSleepInterval(Math.round((settings.long_delay_min + settings.long_delay_max) / 2));
        setUseRandomInterval(true);
      })
      .catch((error) => {
        console.warn('加载下载节奏设置失败，使用页面默认值:', error);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // 话题爬取设置状态
  const [crawlSettingsOpen, setCrawlSettingsOpen] = useState(false);
  const [crawlInterval, setCrawlInterval] = useState(3.5);
  const [crawlLongSleepInterval, setCrawlLongSleepInterval] = useState(240);
  const [crawlPagesPerBatch, setCrawlPagesPerBatch] = useState(15);
  const [crawlIntervalMin, setCrawlIntervalMin] = useState<number>(2);
  const [crawlIntervalMax, setCrawlIntervalMax] = useState<number>(5);
  const [crawlLongSleepIntervalMin, setCrawlLongSleepIntervalMin] = useState<number>(180);
  const [crawlLongSleepIntervalMax, setCrawlLongSleepIntervalMax] = useState<number>(300);
// 时间区间采集（最近N天 或 自定义日期）
const [quickLastDays, setQuickLastDays] = useState<number>(30);
const [rangeStartDate, setRangeStartDate] = useState<string>('');
const [rangeEndDate, setRangeEndDate] = useState<string>('');
const [latestDialogOpen, setLatestDialogOpen] = useState<boolean>(false);
const [gapDialogOpen, setGapDialogOpen] = useState<boolean>(false);
const [gapCandidates, setGapCandidates] = useState<GapCandidate[]>([]);
const [gapCandidatesLoading, setGapCandidatesLoading] = useState<boolean>(false);
const [selectedGapIndex, setSelectedGapIndex] = useState<number | null>(null);
const [downloadTimeDialogOpen, setDownloadTimeDialogOpen] = useState<boolean>(false);
const [pagedCrawlMode, setPagedCrawlMode] = useState<'historical' | 'incremental' | null>(null);
const [pagedPages, setPagedPages] = useState<number>(10);
const [pagedPerPage, setPagedPerPage] = useState<number>(20);

  const hasLocalTopics = (groupStats?.topics_count || 0) > 0;
  const hasActiveGroupTask = groupTasks.some((task) =>
    task.status === 'running' || task.status === 'pending' || task.status === 'paused',
  );
  const taskActionDisabled = !!crawlLoading || !!fileLoading || hasActiveGroupTask;
  const resourceActionDisabled = backfillingBlobs || retryingSkippedBlobs
    || repairingPlaceholders || clearingCache;
  const imageBlobTotal = blobStats
    ? Object.values(blobStats).reduce((total, stats) => total + (stats.total || 0), 0)
    : 0;
  // 「已入库」只数真图 BLOB：total 还包含只有链接、尚未入库的图，混用会让人以为全都存下来了
  const imageBlobStored = blobStats
    ? Object.values(blobStats).reduce((total, stats) => total + (stats.stored || 0), 0)
    : 0;
  const imageCacheFiles = Number(cacheInfo?.file_count ?? cacheInfo?.total_files ?? 0);
  const imageCacheSizeMb = Number(
    cacheInfo?.total_size_mb
      ?? (Number(cacheInfo?.total_size ?? 0) / (1024 * 1024)),
  ).toFixed(1);
  const allCrawlDialogDescription = hasLocalTopics
    ? '当前群组已有本地话题数据，将从数据库中最老话题时间继续向更早历史爬取，直到没有更多数据。'
    : '当前群组暂无本地话题数据，将从最新话题开始持续向历史爬取，直到没有更多数据。首次采集推荐使用此模式。';

  // 单个话题采集状态
  const [singleTopicId, setSingleTopicId] = useState<string>('');
  const [fetchingSingle, setFetchingSingle] = useState<boolean>(false);

  useEffect(() => {
    const generation = ++groupRequestGenerationRef.current;
    const topicsGeneration = ++topicsRequestGenerationRef.current;
    clearFileDownloadOperations();
    recentTasksControllerRef.current?.abort();
    recentTasksInFlightRef.current = null;
    recentTasksSignalRef.current = null;
    setDownloadingFiles(new Set());
    cancelPdfOperation();
    setPdfExporting(false);
    setSelectedTopics(new Set());
    setCurrentTaskId(null);
    setTopicDetails(new Map());
    setImageSavePending(new Set());
    setImageSaveTasks(new Map());
    topicDetailsRef.current = new Map();
    topicsGroupIdRef.current = null;
    loadGroupDetail();
    loadGroupStats();
    loadTopics();
    loadRecentTasks();

    loadLocalFileCount();
    loadTags();
    loadLocalFavoriteCount();
    loadCacheInfo();
    loadGroupAccount();
    loadGroupAccountSelf();
    loadColumnsSummary();
    return () => {
      clearFileDownloadOperations();
      recentTasksControllerRef.current?.abort();
      recentTasksControllerRef.current = null;
      recentTasksInFlightRef.current = null;
      if (groupRequestGenerationRef.current === generation) groupRequestGenerationRef.current += 1;
      if (topicsRequestGenerationRef.current === topicsGeneration) {
        topicsRequestGenerationRef.current = topicsGeneration + 1;
      }
    };
  }, [groupId, clearFileDownloadOperations]);

  useEffect(() => {
    loadTopics();
  }, [currentPage, searchTerm, selectedTag, localFavoriteFilter]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearFileDownloadOperations();
      recentTasksControllerRef.current?.abort();
      recentTasksControllerRef.current = null;
      cancelPdfOperation();
    };
  }, [clearFileDownloadOperations]);

  // 批量预取当前页话题详情：全局最多 4 个请求，切页/卸载时取消队列并忽略过期结果。
  useEffect(() => {
    if (!topics || topics.length === 0 || topicsGroupIdRef.current !== groupId) return;

    let cancelled = false;
    const controller = new AbortController();
    const queue: Array<{ tid: string; key: string }> = [];
    const queuedKeys = new Set<string>();

    topics.forEach((topic) => {
      // 直接使用后端返回的 topic_id 字符串，避免 Number 精度丢失。
      const tid = String(topic.topic_id || '');
      if (!tid || topicDetailsRef.current.has(tid)) return;
      const key = `${groupId}-${tid}`;
      if (queuedKeys.has(key)) return;
      queuedKeys.add(key);
      queue.push({ tid, key });
    });

    const pump = () => {
      if (cancelled) return;

      while (queue.length > 0 && inFlightRef.current.size < 4) {
        const item = queue.shift()!;
        if (topicDetailsRef.current.has(item.tid)) continue;

        let request = inFlightRef.current.get(item.key);
        if (!request) {
          request = apiClient.getTopicDetail(item.tid, groupId, controller.signal)
            .finally(() => {
              inFlightRef.current.delete(item.key);
            });
          inFlightRef.current.set(item.key, request);
        }

        void request
          .then((detail) => {
            if (cancelled) return;
            const next = new Map(topicDetailsRef.current);
            next.set(item.tid, detail);
            topicDetailsRef.current = next;
            setTopicDetails(next);
          })
          .catch((err) => {
            if (!cancelled) {
              console.error('预取话题详情失败:', err);
            }
          })
          .finally(() => {
            if (!cancelled) pump();
          });
      }
    };

    pump();
    return () => {
      cancelled = true;
      controller.abort();
      queue.length = 0;
    };
  }, [topics, groupId]);





  const loadGroupDetail = async (currentRetryCount = 0) => {
    const generation = groupRequestGenerationRef.current;
    // 本地快照是否已渲染：决定网络失败时是「整页报错」还是「静默保留本地内容」
    let hasLocalSnapshot = false;
    try {
      if (currentRetryCount === 0) {
        setLoading(true);
        setError(null);
        setRetryCount(0);
        setIsRetrying(false);
      } else {
        setIsRetrying(true);
        setRetryCount(currentRetryCount);
      }

      // 本地优先：先读纯本地的群元信息（毫秒级，不触发账号探测）。
      // Cookie 失效时 /api/groups 需要等 1~10s 的网络探测，若直接等它，
      // 点进社群会先卡一段空白。本地拿到后立刻渲染标题/封面，网络数据随后补齐。
      try {
        const localMeta = await apiClient.getGroupMeta(groupId);
        if (!mountedRef.current || generation !== groupRequestGenerationRef.current) return;
        if (localMeta && localMeta.name) {
          hasLocalSnapshot = true;
          setGroup((prev) => ({
            ...(prev || ({} as Group)),
            ...localMeta,
            group_id: groupId,
            source: prev?.source || localMeta.source || 'local',
          } as Group));
          setLoading(false);
        }
      } catch (metaErr) {
        console.warn('读取本地群信息失败，回退到完整列表:', metaErr);
      }
      if (!mountedRef.current || generation !== groupRequestGenerationRef.current) return;

      // 获取群组列表，然后找到对应的群组
      const data = await apiClient.getGroups();
      if (!mountedRef.current || generation !== groupRequestGenerationRef.current) return;

      // 检查是否获取到有效数据
      if (!data || !data.groups || data.groups.length === 0) {
        throw new Error('API返回空数据，可能是反爬虫机制');
      }

      const foundGroup = data.groups.find(g => g.group_id === groupId);

      if (foundGroup) {
        setGroup(foundGroup);
        setError(null);
        setRetryCount(0);
        setIsRetrying(false);
        setLoading(false);
      } else if (hasLocalSnapshot) {
        // 本地快照已经渲染出来了，网络侧暂时没有这个群不应该整页报错
        setIsRetrying(false);
        setLoading(false);
      } else {
        setError('未找到指定的群组');
        setIsRetrying(false);
        setLoading(false);
      }
    } catch (err) {
      if (!mountedRef.current || generation !== groupRequestGenerationRef.current) return;
      const errorMessage = err instanceof Error ? err.message : '加载群组详情失败';

      // 本地快照已在展示时，网络侧的临时失败不该打断阅读，也不再无限重试
      if (hasLocalSnapshot) {
        console.warn('完整群组信息获取失败，继续使用本地快照:', errorMessage);
        setIsRetrying(false);
        setLoading(false);
        return;
      }

      // 如果是API保护机制导致的错误，持续重试
      if (errorMessage.includes('未知错误') || errorMessage.includes('空数据') || errorMessage.includes('反爬虫')) {
        const nextRetryCount = currentRetryCount + 1;
        const delay = Math.min(1000 + (nextRetryCount * 500), 5000); // 递增延迟，最大5秒

        setTimeout(() => {
          if (mountedRef.current && generation === groupRequestGenerationRef.current) {
            void loadGroupDetail(nextRetryCount);
          }
        }, delay);
        return;
      }

      // 其他错误，停止重试
      setError(errorMessage);
      setIsRetrying(false);
      setLoading(false);
    }
  };

  const loadGroupStats = async () => {
    try {
      const generation = groupRequestGenerationRef.current;
      const stats = await apiClient.getGroupStats(groupId);
      if (mountedRef.current && generation === groupRequestGenerationRef.current) {
        setGroupStats(stats);
        // 精华角标在未进入精华筛选时也能显示（本地 digested=1 数量）
        if (typeof stats.digest_count === 'number') setDigestCount(stats.digest_count);
      }
    } catch (err) {
      console.error('加载群组统计失败:', err);
    }
  };

  const loadTopics = async (currentRetryCount = 0) => {
    const generation = ++topicsRequestGenerationRef.current;
    try {
      if (currentRetryCount === 0) {
        setTopicsLoading(true);
      }

      let data;
      if (localFavoriteFilter) {
        // 只看收藏（本地 ∪ 平台合集）
        data = await apiClient.getLocalFavoriteTopics(groupId, currentPage, 20);
      } else if (digestFilter) {
        // 只看精华主题（平台 digested=true，由 scope=digests 采集入库）
        const digestData = await apiClient.getGroupDigests(groupId, currentPage, 20);
        data = { data: digestData.topics, pagination: digestData.pagination };
        if (mountedRef.current) setDigestCount(digestData.digest_count ?? 0);
      } else if (selectedTag) {
        // 如果选择了标签，使用标签过滤API
        data = await apiClient.getTagTopics(groupId, selectedTag, currentPage, 20);
      } else {
        // 否则使用原有的API
        data = await apiClient.getGroupTopics(groupId, currentPage, 20, searchTerm || undefined);
      }

       // 检查是否获取到有效数据
      if (!data || !data.data) {
        throw new Error('API返回空数据，可能是反爬虫机制');
      }

      if (!mountedRef.current || generation !== topicsRequestGenerationRef.current) return;

      // 🧪 调试输出：loadTopics 收到的数据
      try {
        const offerTopic = (data.data || []).find((t: any) =>
          typeof t.title === 'string' && t.title.startsWith('Offer选择')
        );
        if (offerTopic) {
          console.log('[GroupDetailPage.loadTopics] Offer topic from API client:', {
            topic_id: (offerTopic as any).topic_id,
            title: offerTopic.title,
          });
        } else {
          console.log('[GroupDetailPage.loadTopics] Offer topic not found in API client data');
        }
      } catch (e) {
        console.warn('[GroupDetailPage.loadTopics] debug Offer topic failed:', e);
      }

      topicsGroupIdRef.current = groupId;
      setTopics(data.data);
      setTotalPages(data.pagination.pages);
      setTopicsLoading(false);

    } catch (err) {
      if (!mountedRef.current || generation !== topicsRequestGenerationRef.current) return;
      const errorMessage = err instanceof Error ? err.message : '加载话题列表失败';

      // 如果是API保护机制导致的错误，自动重试
      if (errorMessage.includes('未知错误') || errorMessage.includes('空数据') || errorMessage.includes('反爬虫')) {
        const nextRetryCount = currentRetryCount + 1;
        const delay = Math.min(1000 + (nextRetryCount * 300), 3000); // 递增延迟，最大3秒



        setTimeout(() => {
          if (mountedRef.current && generation === topicsRequestGenerationRef.current) {
            void loadTopics(nextRetryCount);
          }
        }, delay);
        return;
      }

      console.error('加载话题列表失败:', err);
      setTopicsLoading(false);
    }
  };

  // 收藏数量：本地 ∪ 平台合集（平台收藏需先同步）
  const loadFavoriteStats = async () => {
    const generation = groupRequestGenerationRef.current;
    const isCurrent = () => mountedRef.current
      && groupIdRef.current === groupId
      && generation === groupRequestGenerationRef.current;
    try {
      const stats = await apiClient.getFavoriteStats(groupId);
      if (isCurrent()) {
        setLocalFavoriteCount(stats.count);
        setFavoritePlatformCount(stats.platform_count);
        setFavoriteLastSync(stats.platform_last_sync);
      }
    } catch (err) {
      if (isCurrent()) console.error('加载收藏数量失败:', err);
    }
  };

  // 兼容旧调用名
  const loadLocalFavoriteCount = loadFavoriteStats;

  // 平台收藏里本地缺正文的条数（只读本地库，不发平台请求）
  const loadFavoriteMissing = async () => {
    try {
      const result = await apiClient.getMissingPlatformFavorites(groupId);
      if (mountedRef.current) setFavoriteMissingCount(result.missing_count);
    } catch (err) {
      if (mountedRef.current) console.error('统计缺失收藏失败:', err);
    }
  };

  // 按正常采集节奏补采缺失收藏的正文（每条一次详情请求，走节流与冷却）
  const handleFetchMissingFavorites = async () => {
    if (favoriteFetching) return;
    setFavoriteFetching(true);
    try {
      const result = await apiClient.fetchMissingPlatformFavorites(groupId);
      toast.success(`已创建补采任务（${result.task_id}），可在任务日志查看进度`);
    } catch (err: any) {
      toast.error(err?.message || '创建补采任务失败');
    } finally {
      setFavoriteFetching(false);
    }
  };

  // 从知识星球同步平台收藏，然后刷新合集数量
  const handleSyncPlatformFavorites = async () => {
    if (favoriteSyncing) return;
    setFavoriteSyncing(true);
    try {
      const result = await apiClient.syncPlatformFavorites(groupId);
      toast.success(`平台收藏已同步：本轮写入 ${result.synced} 条，收藏合计 ${result.favorites_count} 条（只增不减）`);
      await loadFavoriteStats();
      await loadFavoriteMissing();
      if (localFavoriteFilter) {
        setCurrentPage(1);
        await loadTopics();
      }
    } catch (err: any) {
      toast.error(err?.message || '同步平台收藏失败');
    } finally {
      setFavoriteSyncing(false);
    }
  };

  const toggleLocalFavoriteFilter = () => {
    if (!localFavoriteFilter) {
      // entering: remember page/tag/digest/search so exiting can restore them
      favoriteViewRestoreRef.current = {
        page: currentPage,
        selectedTag,
        digest: digestFilter,
        search: searchTerm,
      };
      // 与标签、精华筛选互斥
      setSelectedTag(null);
      setDigestFilter(false);
      // 首次进入收藏视图时自动同步一次平台收藏，保证看到的是合集
      if (!favoriteLastSync) void handleSyncPlatformFavorites();
      void loadFavoriteMissing();
      setLocalFavoriteFilter(true);
      setCurrentPage(1);
      return;
    }
    // exiting: restore the view the user came from
    const restore = favoriteViewRestoreRef.current;
    favoriteViewRestoreRef.current = null;
    setLocalFavoriteFilter(false);
    if (restore) {
      setSelectedTag(restore.selectedTag);
      setDigestFilter(restore.digest);
      setSearchTerm(restore.search);
      setCurrentPage(Math.max(1, restore.page));
    } else {
      setCurrentPage(1);
    }
  };

  const toggleDigestFilter = () => {
    // 与标签、收藏筛选互斥
    if (!digestFilter) {
      setSelectedTag(null);
      setLocalFavoriteFilter(false);
    }
    setDigestFilter(!digestFilter);
    setCurrentPage(1);
  };

  const handleFetchDigests = async () => {
    if (fetchingDigests) return;
    setFetchingDigests(true);
    try {
      const result = await apiClient.fetchGroupDigests(groupId, {});
      if (result.success) {
        toast.success('精华主题采集任务已启动');
        setActiveTab('logs');
        if (result.task_id) setCurrentTaskId(result.task_id);
      } else {
        toast.error(result.message || '启动精华主题采集失败');
      }
    } catch (err: any) {
      toast.error(err?.message || '启动精华主题采集失败');
    } finally {
      setFetchingDigests(false);
    }
  };

  const toggleLocalFavorite = async (topicId: number | string) => {
    const id = String(topicId);
    if (favoritePending.has(id)) return;

    const currentTopic = topics.find((t: any) => String(t.topic_id) === id);
    // 收藏合集 = 本地收藏 ∪ 平台收藏：任一来源已收藏，按钮就显示为「取消收藏」
    const wasFavorite = Boolean(currentTopic?.is_local_favorite || currentTopic?.is_platform_favorite);

    setFavoritePending((prev) => new Set(prev).add(id));
    try {
      const result = wasFavorite
        ? await apiClient.removeFavorite(groupId, id)
        : await apiClient.addLocalFavorite(groupId, id);

      const nextCount = typeof result?.favorites_count === 'number'
        ? result.favorites_count
        : (wasFavorite ? Math.max(0, localFavoriteCount - 1) : localFavoriteCount + 1);
      setLocalFavoriteCount(nextCount);
      if (localFavoriteFilter) {
        setTotalPages(Math.max(1, Math.ceil(nextCount / 20)));
      }

      const nextIsLocal = !wasFavorite;
      const nextIsPlatform = wasFavorite ? false : Boolean((result as any)?.is_platform_favorite);
      const nextSource = nextIsLocal
        ? (nextIsPlatform ? 'local+platform' : 'local')
        : (nextIsPlatform ? 'platform' : null);

      setTopics((prev) => {
        const nextList = prev.map((t: any) => (
          String(t.topic_id) === id
            ? {
              ...t,
              is_local_favorite: nextIsLocal,
              is_platform_favorite: nextIsPlatform,
              favorite_source: nextSource,
            }
            : t
        ));
        // 在“只看收藏”视图里，取消收藏后该话题即从合集列表移除（本地已取消，同步不会再加回）
        return localFavoriteFilter && wasFavorite
          ? nextList.filter((t: any) => String(t.topic_id) !== id)
          : nextList;
      });
      void loadFavoriteStats();

      toast.success(wasFavorite ? '已取消收藏（仅本地移除，不影响网页端）' : '已加入本地收藏（仅保存在本地数据库）');
    } catch (err: any) {
      toast.error(err?.message || (wasFavorite ? '取消收藏失败' : '加入本地收藏失败'));
      console.error('切换收藏失败:', err);
    } finally {
      setFavoritePending((prev) => {
        const nextSet = new Set(prev);
        nextSet.delete(id);
        return nextSet;
      });
    }
  };

  const loadRecentTasks = (signal?: AbortSignal): Promise<void> => {
    if (recentTasksInFlightRef.current && !recentTasksSignalRef.current?.aborted) {
      return recentTasksInFlightRef.current;
    }
    const controller = signal ? null : new AbortController();
    const requestSignal = signal || controller!.signal;
    recentTasksSignalRef.current = requestSignal;
    if (controller) recentTasksControllerRef.current = controller;
    const generation = ++recentTasksGenerationRef.current;
    const groupGeneration = groupRequestGenerationRef.current;
    const isCurrent = () => mountedRef.current
      && !requestSignal.aborted
      && groupIdRef.current === groupId
      && generation === recentTasksGenerationRef.current
      && groupGeneration === groupRequestGenerationRef.current;
    const request = (async () => {
      try {
        const tasks = await apiClient.getTasks({ signal: requestSignal, timeoutMs: 12_000 });
        if (!isCurrent()) return;
        const groupKey = String(groupId);
        // 采集中心与社群详情共用同一任务队列；多群定时任务用 group_ids 记录全部归属
        const mine = tasks
          .filter((task) => {
            const ids = String(task.group_id || '').split(/[\s,，、]+/).filter(Boolean);
            if (ids.includes(groupKey)) return true;
            return Array.isArray(task.group_ids)
              && task.group_ids.map(String).includes(groupKey);
          })
          .sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
        // 统计页“最近任务”只展示当前群组最近 5 条
        setRecentTasks(mine.slice(0, 5));
        setGroupTasks(mine);
      } catch (err) {
        if (isCurrent()) console.error('加载任务列表失败:', err);
      }
    })().finally(() => {
      if (recentTasksInFlightRef.current === request) recentTasksInFlightRef.current = null;
      if (recentTasksSignalRef.current === requestSignal) recentTasksSignalRef.current = null;
      if (controller && recentTasksControllerRef.current === controller) recentTasksControllerRef.current = null;
    });
    recentTasksInFlightRef.current = request;
    return request;
  };

  // 进入任务日志页时自动关联当前群组最新的活跃任务（包括采集中心创建的任务）
  useEffect(() => {
    if (activeTab !== 'logs' || currentTaskId || groupTasks.length === 0) return;
    const activeTask = groupTasks.find(
      (task) => task.status === 'running' || task.status === 'pending' || task.status === 'paused'
    );
    setCurrentTaskId((activeTask || groupTasks[0]).task_id);
  }, [activeTab, currentTaskId, groupTasks]);

  // 停留在任务日志页时轮询，及时同步其他页面（如采集中心）新建的任务
  useEffect(() => {
    if (activeTab !== 'logs') return;
    const poller = createSerialPoller({
      intervalMs: 5_000,
      task: (signal) => loadRecentTasks(signal),
    });
    poller.start();
    return () => poller.stop();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab, groupId]);

  // 任务运行时持续同步状态，避免其他页面启动的任务让按钮长期保持禁用或提前解锁。
  useEffect(() => {
    if (!hasActiveGroupTask) return;
    const poller = createSerialPoller({
      intervalMs: 5_000,
      task: (signal) => loadRecentTasks(signal),
    });
    poller.start();
    return () => poller.stop();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasActiveGroupTask, groupId]);

  const loadLocalFileCount = async () => {
    const generation = groupRequestGenerationRef.current;
    const isCurrent = () => mountedRef.current
      && groupIdRef.current === groupId
      && generation === groupRequestGenerationRef.current;
    try {
      const stats = await apiClient.getFileStats(groupId);
      // 使用特定群组的文件统计数据
      if (isCurrent()) {
        setFileStats(stats);
        setLocalFileCount(stats.download_stats.total_files || 0);
      }
    } catch (error) {
      if (isCurrent()) console.error('加载本地文件数量失败:', error);
      // 如果API调用失败，设置为0
      if (isCurrent()) setLocalFileCount(0);
    }
  };

  const loadTags = async () => {
    const generation = groupRequestGenerationRef.current;
    const isCurrent = () => mountedRef.current
      && groupIdRef.current === groupId
      && generation === groupRequestGenerationRef.current;
    setTagsLoading(true);
    try {
      const data = await apiClient.getGroupTags(groupId);
      if (isCurrent()) setTags(data.tags || []);
    } catch (error) {
      if (isCurrent()) console.error('Failed to load tags:', error);
    } finally {
      if (isCurrent()) setTagsLoading(false);
    }
  };

  // 加载群组当前自动匹配到的账号
  const loadGroupAccount = async () => {
    const generation = groupRequestGenerationRef.current;
    const isCurrent = () => mountedRef.current
      && groupIdRef.current === groupId
      && generation === groupRequestGenerationRef.current;
    try {
      const res = await apiClient.getGroupAccount(groupId);
      if (!isCurrent()) return;
      const acc = (res as any)?.account || null;
      setGroupAccount(acc);
    } catch (err) {
      if (isCurrent()) console.error('加载群组账号失败:', err);
    }
  };

  // 加载群组所属账号的自我信息（持久化）
  const loadGroupAccountSelf = async () => {
    const generation = groupRequestGenerationRef.current;
    const isCurrent = () => mountedRef.current
      && groupIdRef.current === groupId
      && generation === groupRequestGenerationRef.current;
    try {
      const res = await apiClient.getGroupAccountSelf(groupId);
      if (isCurrent()) setAccountSelf((res as any)?.self || null);
    } catch (err) {
      if (isCurrent()) console.error('加载账号用户信息失败:', err);
    }
  };

  // 爬取操作函数
  const handleCrawlLatest = async () => {
    try {
      setLatestDialogOpen(false);
      setCrawlLoading('latest');

      // 构建爬取设置参数
      const crawlSettings = {
        crawlIntervalMin,
        crawlIntervalMax,
        longSleepIntervalMin: crawlLongSleepIntervalMin,
        longSleepIntervalMax: crawlLongSleepIntervalMax,
        pagesPerBatch: Math.max(crawlPagesPerBatch, 5)
      };

      const response = await apiClient.crawlLatestUntilComplete(groupId, crawlSettings);
      toast.success(`任务已创建: ${(response as any).task_id}`);

      // 设置当前任务ID以显示日志
      setCurrentTaskId((response as any).task_id);
      // 自动切换到日志标签页
      setActiveTab('logs');

      setTimeout(() => {
        loadGroupStats();
        loadTopics();
        loadRecentTasks();
      }, 2000);
    } catch (error) {
      toast.error(`创建任务失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setCrawlLoading(null);
    }
  };

  const handleCrawlAll = async () => {
    try {
      setCrawlLoading('all');

      // 构建爬取设置参数
      const crawlSettings = {
        crawlIntervalMin,
        crawlIntervalMax,
        longSleepIntervalMin: crawlLongSleepIntervalMin,
        longSleepIntervalMax: crawlLongSleepIntervalMax,
        pagesPerBatch: Math.max(crawlPagesPerBatch, 5)
      };

      const response = await apiClient.crawlAll(groupId, crawlSettings);
      toast.success(`任务已创建: ${(response as any).task_id}`);

      // 设置当前任务ID以显示日志
      setCurrentTaskId((response as any).task_id);
      // 自动切换到日志标签页
      setActiveTab('logs');

      setTimeout(() => {
        loadGroupStats();
        loadTopics();
        loadRecentTasks();
      }, 2000);
    } catch (error) {
      toast.error(`创建任务失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setCrawlLoading(null);
    }
  };

  const toggleTopicSelection = (topicId: number | string) => {
    const id = String(topicId || '');
    if (!id) return;
    setSelectedTopics((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const selectAllCurrentTopics = () => {
    setSelectedTopics(new Set(topics.map((topic: any) => String(topic.topic_id || '')).filter(Boolean)));
  };

  const handleExportTopicsPdf = async () => {
    const topicIds = Array.from(selectedTopics);
    if (pdfMode === 'selected' && topicIds.length === 0) {
      toast.error('请先选择要导出的话题');
      return;
    }
    if (pdfMode === 'first' && (!Number.isInteger(pdfFirstCount) || pdfFirstCount < 1 || pdfFirstCount > 5000)) {
      toast.error('导出数量需在 1 到 5000 之间');
      return;
    }

    const isCsv = exportFormat === 'csv';
    const docFormat: 'pdf' | 'docx' = exportFormat === 'docx' ? 'docx' : 'pdf';
    // CSV 与 PDF/Word 共用范围与筛选口径，只是不产出文档，所以单独一份请求体
    const tablePayload = {
      group_id: String(groupId),
      mode: pdfMode,
      topic_ids: pdfMode === 'selected' ? topicIds : undefined,
      count: pdfMode === 'first' ? pdfFirstCount : undefined,
      search: searchTerm.trim() || undefined,
      tag_id: selectedTag ?? undefined,
    };
    const payload = {
      ...tablePayload,
      include_comments: pdfIncludeComments,
      format: docFormat,
      // 图片内嵌只对 Word 生效；PDF 保持原有纯文本输出
      include_images: docFormat === 'docx' ? exportIncludeImages : false,
    };
    const formatLabel = isCsv ? '表格（CSV）' : docFormat === 'docx' ? 'Word' : 'PDF';
    const rangeLabel = pdfMode === 'selected'
      ? `已选 ${topicIds.length} 个话题`
      : pdfMode === 'first'
        ? `最新 ${pdfFirstCount} 个话题`
        : '全部话题';
    // CSV 生成在百毫秒级（本地库直接读），不需要后台任务
    const useBackgroundTask = !isCsv && (
      pdfMode === 'all'
      || (pdfMode === 'first' && pdfFirstCount > 100)
      || (pdfMode === 'selected' && topicIds.length > 100)
    );

    if (pdfOperationRef.current) return;
    const generation = groupRequestGenerationRef.current;
    const operation = { controller: new AbortController(), timer: null as number | null, loadingToast: undefined as string | number | undefined };
    pdfOperationRef.current = operation;
    const isActive = () => mountedRef.current
      && generation === groupRequestGenerationRef.current
      && pdfOperationRef.current === operation
      && !operation.controller.signal.aborted;
    const finish = () => {
      if (operation.timer !== null) window.clearTimeout(operation.timer);
      if (operation.loadingToast !== undefined) toast.dismiss(operation.loadingToast);
      if (pdfOperationRef.current === operation) pdfOperationRef.current = null;
      if (mountedRef.current && generation === groupRequestGenerationRef.current) setPdfExporting(false);
    };

    setPdfExporting(true);
    try {
      if (useBackgroundTask) {
        const created = await apiClient.createTopicsPdfTask(payload, operation.controller.signal);
        if (!isActive()) return;
        setPrintDialogOpen(false);
        toast.success(`${formatLabel} 导出任务已创建：${rangeLabel}，完成后会自动下载`);

        operation.loadingToast = toast.loading(`正在后台生成 ${formatLabel}（任务 ${created.task_id}）`);
        let attempts = 0;
        const pollTask = async () => {
          if (!isActive()) return;
          attempts += 1;
          try {
            const task = await apiClient.getTask(created.task_id, { signal: operation.controller.signal, timeoutMs: 15_000 });
            if (!isActive()) return;
            if (task.status === 'completed') {
              const link = document.createElement('a');
              link.href = apiClient.getTopicsPdfDownloadUrl(created.task_id);
              document.body.appendChild(link);
              link.click();
              link.remove();
              toast.success(`${formatLabel} 已生成：${rangeLabel}`);
              finish();
              return;
            }
            if (task.status === 'failed' || task.status === 'cancelled') {
              toast.error(`生成 ${formatLabel} 失败: ${task.message || '任务失败或已取消'}`);
              finish();
              return;
            }
          } catch {
            // 轮询期间网络短暂异常不中断任务；卸载/切换群组会 abort 并清理。
          }
          if (!isActive()) return;
          if (attempts >= 3600) {
            toast.error(`生成 ${formatLabel} 时间过长，请稍后在任务日志中查看结果`);
            finish();
            return;
          }
          operation.timer = window.setTimeout(() => void pollTask(), 1000);
        };
        operation.timer = window.setTimeout(() => void pollTask(), 1000);
      } else {
        const blob = isCsv
          ? await apiClient.exportTopicsCsv(tablePayload, operation.controller.signal)
          : await apiClient.exportTopicsPdf(payload, operation.controller.signal);
        if (!isActive()) return;
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        const extension = isCsv ? 'csv' : docFormat;
        link.download = `zsxq_topics_${groupId}_${new Date().toISOString().replace(/[:.]/g, '-')}.${extension}`;
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(url);
        toast.success(`已生成 ${formatLabel}：${rangeLabel}`);
        setPrintDialogOpen(false);
        finish();
      }
    } catch (error) {
      if (isActive()) toast.error(`${formatLabel} 导出失败: ${error instanceof Error ? error.message : '未知错误'}`);
      finish();
    }
  };

  const handlePagedCrawl = async () => {
    if (!pagedCrawlMode) return;
    try {
      setPagedCrawlMode(null);
      setCrawlLoading(pagedCrawlMode);
      const crawlSettings = {
        crawlIntervalMin,
        crawlIntervalMax,
        longSleepIntervalMin: crawlLongSleepIntervalMin,
        longSleepIntervalMax: crawlLongSleepIntervalMax,
        pagesPerBatch: Math.max(crawlPagesPerBatch, 5),
      };
      const response = pagedCrawlMode === 'historical'
        ? await apiClient.crawlHistorical(groupId, pagedPages, pagedPerPage, crawlSettings)
        : await apiClient.crawlIncremental(groupId, pagedPages, pagedPerPage, crawlSettings);

      toast.success(`任务已创建: ${(response as any).task_id}`);
      setCurrentTaskId((response as any).task_id);
      setActiveTab('logs');
      setTimeout(() => {
        loadGroupStats();
        loadTopics();
        loadRecentTasks();
      }, 2000);
    } catch (error) {
      toast.error(`创建任务失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setCrawlLoading(null);
    }
  };

  const handleCrawlRange = async () => {
    try {
      setLatestDialogOpen(false);
      setCrawlLoading('range');

      const params: any = {};

      // 优先使用自定义日期范围；否则使用最近N天
      if (rangeStartDate || rangeEndDate) {
        if (rangeStartDate) params.startTime = rangeStartDate; // YYYY-MM-DD
        if (rangeEndDate) params.endTime = rangeEndDate;       // YYYY-MM-DD
      } else {
        params.lastDays = Math.max(1, quickLastDays || 1);
      }

      // 传递当前的爬取间隔设置
      params.crawlIntervalMin = crawlIntervalMin;
      params.crawlIntervalMax = crawlIntervalMax;
      params.longSleepIntervalMin = crawlLongSleepIntervalMin;
      params.longSleepIntervalMax = crawlLongSleepIntervalMax;
      params.pagesPerBatch = Math.max(crawlPagesPerBatch, 5);

      const response = await apiClient.crawlByTimeRange(groupId, params);
      toast.success(`任务已创建: ${(response as any).task_id}`);

      // 日志联动
      setCurrentTaskId((response as any).task_id);
      setActiveTab('logs');

      setTimeout(() => {
        loadGroupStats();
        loadTopics();
        loadRecentTasks();
      }, 2000);
    } catch (error) {
      toast.error(`创建任务失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setCrawlLoading(null);
    }
  };

  const loadGapCandidates = async () => {
    try {
      setGapCandidatesLoading(true);
      const res = await apiClient.getGroupGapCandidates(groupId, {
        minGapHours: 72,
        maxGaps: 8,
        paddingHours: 12,
      });
      const gaps = (res?.gaps || []) as GapCandidate[];
      setGapCandidates(gaps);
      setSelectedGapIndex(gaps.length > 0 ? gaps[0].gap_index : null);
      return gaps;
    } catch (error) {
      toast.error(`检测断层失败: ${error instanceof Error ? error.message : '未知错误'}`);
      setGapCandidates([]);
      setSelectedGapIndex(null);
      return [];
    } finally {
      setGapCandidatesLoading(false);
    }
  };

  const handleOpenGapDialog = async () => {
    setGapDialogOpen(true);
    await loadGapCandidates();
  };

  const handleFillGap = async () => {
    const selectedGap = gapCandidates.find((gap) => gap.gap_index === selectedGapIndex) || null;
    if (!selectedGap) {
      toast.error('请先选择一个断层区间');
      return;
    }

    try {
      setGapDialogOpen(false);
      setCrawlLoading('gap');

      const response = await apiClient.crawlByTimeRange(groupId, {
        startTime: selectedGap.suggested_start_time,
        endTime: selectedGap.suggested_end_time,
        crawlIntervalMin,
        crawlIntervalMax,
        longSleepIntervalMin: crawlLongSleepIntervalMin,
        longSleepIntervalMax: crawlLongSleepIntervalMax,
        pagesPerBatch: Math.max(crawlPagesPerBatch, 5),
      });

      toast.success(`补全断层任务已创建: ${(response as any).task_id}`);
      setCurrentTaskId((response as any).task_id);
      setActiveTab('logs');

      setTimeout(() => {
        loadGroupStats();
        loadTopics();
        loadRecentTasks();
      }, 2000);
    } catch (error) {
      toast.error(`创建补全任务失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setCrawlLoading(null);
    }
  };

  // 单个话题采集
  const handleFetchSingleTopic = async () => {
    const tid = singleTopicId.trim();
    if (!/^\d+$/.test(tid)) {
      toast.error('请输入有效的话题 ID');
      return;
    }
    setFetchingSingle(true);
    try {
      const res = await apiClient.fetchSingleTopic(groupId, tid, false);
      toast.success(`已采集话题 ${tid}（${(res as any)?.imported || 'ok'}）`);
      // 采集完成后刷新话题列表/统计
      setTimeout(() => {
        loadGroupStats();
        loadTopics();
      }, 800);
    } catch (error) {
      toast.error(`采集失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setFetchingSingle(false);
    }
  };

  // 文件操作函数
  const handleDownloadByTime = async (mode: 'latest' | 'range' = 'range') => {
    try {
      setDownloadTimeDialogOpen(false);
      setFileLoading('download-time');
      const timeRange = mode === 'range'
        ? (
            rangeStartDate || rangeEndDate
              ? {
                  collectMode: 'range' as const,
                  startTime: rangeStartDate || undefined,
                  endTime: rangeEndDate || undefined,
                }
              : { collectMode: 'range' as const, lastDays: Math.max(1, quickLastDays || 1) }
          )
        : { collectMode: 'latest' as const };

      const response = await apiClient.downloadFiles(
        groupId,
        undefined,
        'create_time',
        downloadInterval,
        longSleepInterval,
        filesPerBatch,
        useRandomInterval ? downloadIntervalMin : undefined,
        useRandomInterval ? downloadIntervalMax : undefined,
        useRandomInterval ? longSleepIntervalMin : undefined,
        useRandomInterval ? longSleepIntervalMax : undefined,
        timeRange
      );
      toast.success(`文件下载任务已创建: ${(response as any).task_id}`);
      // 设置当前任务ID以显示日志
      setCurrentTaskId((response as any).task_id);
      // 自动切换到日志标签页
      setActiveTab('logs');
    } catch (error) {
      toast.error(`文件下载失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setFileLoading(null);
    }
  };

  const startFileTask = async (
    loadingKey: string,
    options: { sortBy?: string; collectMode?: 'latest' | 'range' | 'none'; statusFilter?: string; fileIds?: string[]; timeRange?: { startTime?: string; endTime?: string; lastDays?: number } } = {},
  ) => {
    setFileLoading(loadingKey);
    try {
      const response = await apiClient.downloadFiles(
        groupId,
        undefined,
        options.sortBy || 'create_time',
        downloadInterval,
        longSleepInterval,
        filesPerBatch,
        useRandomInterval ? downloadIntervalMin : undefined,
        useRandomInterval ? downloadIntervalMax : undefined,
        useRandomInterval ? longSleepIntervalMin : undefined,
        useRandomInterval ? longSleepIntervalMax : undefined,
        {
          collectMode: options.collectMode,
          statusFilter: options.statusFilter,
          fileIds: options.fileIds,
          startTime: options.timeRange?.startTime,
          endTime: options.timeRange?.endTime,
          lastDays: options.timeRange?.lastDays,
        },
      );
      toast.success(`文件任务已创建：${response.task_id}`);
      setCurrentTaskId(response.task_id);
      setActiveTab('logs');
      setTimeout(() => { void loadLocalFileCount(); void loadRecentTasks(); }, 1500);
    } catch (error) {
      toast.error(`文件任务创建失败：${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setFileLoading(null);
    }
  };

  const handleCollectFiles = async (mode: 'latest' | 'incremental') => {
    setFileLoading('collect');
    try {
      const response = await apiClient.collectFiles(groupId, mode);
      toast.success(`文件列表更新任务已创建：${response.task_id}`);
      setCurrentTaskId(response.task_id);
      setActiveTab('logs');
      setTimeout(() => { void loadLocalFileCount(); void loadRecentTasks(); }, 1500);
    } catch (error) {
      toast.error(`更新文件列表失败：${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setFileLoading(null);
    }
  };

  const handleDownloadSpecificFiles = async () => {
    const fileIds = singleFileIds.split(/[\s,，;；]+/).filter(Boolean);
    if (fileIds.length === 0 || fileIds.some((id) => !/^\d+$/.test(id))) {
      toast.error('请输入有效的文件 ID，多个 ID 可用逗号或换行分隔');
      return;
    }
    await startFileTask('download-specific', { collectMode: 'none', statusFilter: 'pending', fileIds });
  };

  const handleOpenDownloadFolder = async () => {
    const electronApi = (window as any).electron;
    if (typeof electronApi?.openGroupDownloadFolder !== 'function') {
      toast.error('当前为 Web 模式，请在桌面端打开下载目录');
      return;
    }
    try {
      const opened = await electronApi.openGroupDownloadFolder(String(groupId));
      if (!opened) toast.error('下载目录打开失败');
    } catch (error) {
      toast.error(`下载目录打开失败：${error instanceof Error ? error.message : '未知错误'}`);
    }
  };

  const handleClearFileDatabase = async () => {
    try {
      setFileLoading('clear');
      await apiClient.clearFileDatabase(groupId);
      toast.success(`文件数据库已删除`);
      // 重新加载本地文件数量
      loadLocalFileCount();
    } catch (error) {
      toast.error(`删除文件数据库失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setFileLoading(null);
    }
  };

  const handleSettingsChange = (settings: {
    downloadInterval: number;
    longSleepInterval: number;
    filesPerBatch: number;
    downloadIntervalMin?: number;
    downloadIntervalMax?: number;
    longSleepIntervalMin?: number;
    longSleepIntervalMax?: number;
  }) => {
    setDownloadInterval(settings.downloadInterval);
    setLongSleepInterval(settings.longSleepInterval);
    setFilesPerBatch(settings.filesPerBatch);

    // 更新随机间隔设置
    if (settings.downloadIntervalMin !== undefined) {
      setDownloadIntervalMin(settings.downloadIntervalMin);
      setDownloadIntervalMax(settings.downloadIntervalMax || 30);
      setLongSleepIntervalMin(settings.longSleepIntervalMin || 30);
      setLongSleepIntervalMax(settings.longSleepIntervalMax || 60);
      setUseRandomInterval(true);
    } else {
      setUseRandomInterval(false);
    }

    toast.success('下载设置已更新');
  };

  // 删除话题数据库
  const handleDeleteTopics = async () => {
    try {
      // 使用正确的清除话题数据库API
      await apiClient.clearTopicDatabase(groupId);

      toast.success('话题数据已删除');

      // 重新加载数据
      loadGroupStats();
      loadTopics();
      loadTags(); // 重新加载标签

      // 重置选择状态
      setSelectedTag(null); // 重置标签选择
    } catch (error) {
      toast.error(`删除失败: ${error instanceof Error ? error.message : '未知错误'}`);
    }
  };

  // 切换评论展开状态
  const toggleComments = (topicId: number | string) => {
    const key = String(topicId);
    setExpandedComments(prev => {
      const newSet = new Set(prev);
      if (newSet.has(key)) {
        newSet.delete(key);
      } else {
        newSet.add(key);
      }
      return newSet;
    });
  };



  const applyTopicImageStatus = useCallback((status: TopicImageStatus) => {
    const id = String(status.topic_id);
    setTopics((prev) => prev.map((topic) => String(topic.topic_id) === id ? {
      ...topic,
      image_total: status.total,
      image_local_count: status.local,
      image_network_count: status.network,
      image_save_enabled: status.enabled,
      image_save_partial: status.partial,
      image_save_saving: status.saving,
      image_save_task_id: status.task_id,
    } : topic));
  }, []);

  const reloadTopicImageDetail = useCallback(async (topicId: number | string) => {
    const id = String(topicId);
    try {
      const detail = await apiClient.getTopicDetail(id, groupId);
      const next = new Map(topicDetailsRef.current);
      next.set(id, detail);
      topicDetailsRef.current = next;
      setTopicDetails(next);
    } catch (error) {
      console.error('刷新话题图片详情失败:', error);
    }
  }, [groupId]);

  const toggleTopicImageSave = async (topicId: number | string, enabled: boolean) => {
    const id = String(topicId);
    if (imageSavePending.has(id)) return;
    setImageSavePending((prev) => new Set(prev).add(id));
    try {
      const status = await apiClient.setTopicImageSave(groupId, id, enabled);
      applyTopicImageStatus(status);
      setImageSaveTasks((prev) => {
        const next = new Map(prev);
        if (status.saving && status.task_id) next.set(id, status.task_id);
        else next.delete(id);
        return next;
      });
      if (!enabled) {
        toast.success(`已关闭该话题图片保存，删除 ${status.deleted ?? 0} 张本地图片`);
        await reloadTopicImageDetail(id);
      } else if (!status.saving) {
        toast.success('该话题图片已保存到本地');
        await reloadTopicImageDetail(id);
      }
    } catch (error) {
      toast.error(error instanceof Error ? error.message : '切换话题图片保存失败');
    } finally {
      setImageSavePending((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  };

  useEffect(() => {
    if (imageSaveTasks.size === 0) return;
    const timer = window.setInterval(async () => {
      if (imageSavePollingRef.current) return;
      imageSavePollingRef.current = true;
      try {
        for (const [id] of imageSaveTasks) {
          const status = await apiClient.getTopicImageStatus(groupId, id);
          applyTopicImageStatus(status);
          if (!status.saving) {
            setImageSaveTasks((prev) => {
              const next = new Map(prev);
              next.delete(id);
              return next;
            });
            await reloadTopicImageDetail(id);
          }
        }
      } catch (error) {
        console.error('查询话题图片保存状态失败:', error);
      } finally {
        imageSavePollingRef.current = false;
      }
    }, 4000);
    return () => window.clearInterval(timer);
  }, [imageSaveTasks, groupId, applyTopicImageStatus, reloadTopicImageDetail]);

  // 刷新单个话题
  const refreshSingleTopic = async (topicId: number | string) => {
    const id = String(topicId);
    if (refreshingTopics.has(id)) {
      return; // 防止重复请求
    }

    setRefreshingTopics(prev => new Set(prev).add(id));

    try {
      const response = await apiClient.refreshTopic(id, groupId);

      if (response.success) {
        toast.success(`${response.message} - 点赞:${response.updated_data.likes_count} 评论:${response.updated_data.comments_count}`);

        // 更新当前话题列表中的数据，而不是重新加载整个列表
        setTopics(prevTopics =>
          prevTopics.map(topic =>
            String(topic.topic_id) === id
              ? {
                  ...topic,
                  likes_count: response.updated_data.likes_count,
                  comments_count: response.updated_data.comments_count,
                  reading_count: response.updated_data.reading_count,
                  readers_count: response.updated_data.readers_count,
                  imported_at: new Date().toISOString() // 更新获取时间
                }
              : topic
          )
        );
      } else {
        toast.error(response.message || '刷新话题失败');
      }
    } catch (error) {
      toast.error('刷新话题失败');
      console.error('刷新话题失败:', error);
    } finally {
      setRefreshingTopics(prev => {
        const newSet = new Set(prev);
        newSet.delete(id);
        return newSet;
      });
    }
  };

  // 删除单个话题（自定义弹窗调用，无浏览器确认）
  const deleteSingleTopicConfirmed = async (topicId: number | string) => {
    const id = String(topicId);
    setDeletingTopics(prev => new Set(prev).add(id));
    try {
      const res = await apiClient.deleteSingleTopic(groupId, id) as any;
      if (res && res.success) {
        // 从当前列表移除
        setTopics(prev =>
          prev.filter(t => String(t.topic_id) !== id)
        );
        toast.success('话题已删除');
        // 刷新统计、标签与本地收藏数量
        loadGroupStats();
        loadTags();
        loadLocalFavoriteCount();
      } else {
        toast.error(res?.message || '删除失败');
      }
    } catch (err) {
      toast.error('删除失败');
      console.error('删除话题失败:', err);
    } finally {
      setDeletingTopics(prev => {
        const s = new Set(prev);
        s.delete(id);
        return s;
      });
    }
  };

  // 加载缓存信息
  const loadCacheInfo = async () => {
    const generation = groupRequestGenerationRef.current;
    const isCurrent = () => mountedRef.current
      && groupIdRef.current === groupId
      && generation === groupRequestGenerationRef.current;
    try {
      const info = await apiClient.getImageCacheInfo(groupId.toString());
      if (isCurrent()) setCacheInfo(info);
    } catch (error) {
      if (isCurrent()) console.error('加载缓存信息失败:', error);
    }
    if (!isCurrent()) return;
    try {
      const stats = await apiClient.getImageBlobStats(groupId.toString());
      if (isCurrent()) setBlobStats(stats);
    } catch (error) {
      if (isCurrent()) console.error('加载图片入库统计失败:', error);
    }
  };

  // 启动图片入库任务
  const handleBackfillBlobs = async () => {
    setBackfillingBlobs(true);
    try {
      const result = await apiClient.backfillImageBlobs(groupId.toString());
      toast.success(result.message || '图片入库任务已创建');
      setTimeout(() => void loadCacheInfo(), 3000);
    } catch (error: any) {
      toast.error(error?.message || '启动图片入库失败');
    } finally {
      setBackfillingBlobs(false);
    }
  };

  // 重试已标记不可恢复的图片（清零跳过标记后重新入库）
  const handleRetrySkippedBlobs = async () => {
    setRetryingSkippedBlobs(true);
    try {
      const result = await apiClient.retrySkippedImages(groupId.toString());
      toast.success(result.message || '已重新启动图片入库');
      setTimeout(() => void loadCacheInfo(), 3000);
    } catch (error: any) {
      toast.error(error?.message || '重试跳过图片失败');
    } finally {
      setRetryingSkippedBlobs(false);
    }
  };

  const handleRepairPlaceholders = async () => {
    setRepairingPlaceholders(true);
    try {
      const result = await apiClient.repairPlaceholderBlobs(groupId.toString());
      toast.success(result.message || '占位图修复任务已创建，可在任务列表中查看进度');
      setTimeout(() => void loadCacheInfo(), 5000);
    } catch (error: any) {
      toast.error(error?.message || '启动修复任务失败');
    } finally {
      setRepairingPlaceholders(false);
    }
  };

  // 加载专栏摘要信息
  const loadColumnsSummary = async () => {
    const generation = groupRequestGenerationRef.current;
    const isCurrent = () => mountedRef.current
      && groupIdRef.current === groupId
      && generation === groupRequestGenerationRef.current;
    try {
      const summary = await apiClient.getGroupColumnsSummary(groupId);
      if (!isCurrent()) return;
      setHasColumns(summary.has_columns);
      setColumnsTitle(summary.title);
    } catch (error) {
      if (!isCurrent()) return;
      console.error('加载专栏信息失败:', error);
      setHasColumns(false);
      setColumnsTitle(null);
    }
  };

  // 一旦确认有专栏，立即预取专栏页路由 chunk，缩短点击后的"白屏"时间。
  useEffect(() => {
    if (!hasColumns) return;
    try {
      router.prefetch(`/groups/columns/?groupId=${groupId}`);
    } catch {
      // prefetch 失败不影响功能
    }
  }, [hasColumns, groupId, router]);

  // 用户从专栏页通过浏览器后退/BFCache 返回时，清理"正在跳转专栏"遮罩状态，避免残留。
  useEffect(() => {
    const handlePageShow = () => setNavigatingToColumns(false);
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') setNavigatingToColumns(false);
    };
    window.addEventListener('pageshow', handlePageShow);
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      window.removeEventListener('pageshow', handlePageShow);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
    };
  }, []);

  // 点击"专栏"按钮：立即开启遮罩并跳转
  const handleOpenColumns = () => {
    if (navigatingToColumns) return;
    setNavigatingToColumns(true);
    router.push(`/groups/columns/?groupId=${groupId}`);
  };

  // 清空图片缓存（使用自定义弹窗，不再重复浏览器确认）
  const clearImageCache = async () => {
    setClearingCache(true);
    try {
      const response = await apiClient.clearImageCache(groupId.toString());
      if (response.success) {
        toast.success(response.message);
        await loadCacheInfo(); // 重新加载缓存信息
      } else {
        toast.error('清空缓存失败');
      }
    } catch (error) {
      toast.error('清空缓存失败');
      console.error('清空缓存失败:', error);
    } finally {
      setClearingCache(false);
    }
  };

  // 处理话题爬取设置变更
  const handleCrawlSettingsChange = (settings: {
    crawlInterval: number;
    longSleepInterval: number;
    pagesPerBatch: number;
    crawlIntervalMin?: number;
    crawlIntervalMax?: number;
    longSleepIntervalMin?: number;
    longSleepIntervalMax?: number;
  }) => {
    setCrawlInterval(settings.crawlInterval);
    setCrawlLongSleepInterval(settings.longSleepInterval);
    setCrawlPagesPerBatch(settings.pagesPerBatch);

    // 保存间隔参数
    setCrawlIntervalMin(settings.crawlIntervalMin || 2);
    setCrawlIntervalMax(settings.crawlIntervalMax || 5);
    setCrawlLongSleepIntervalMin(settings.longSleepIntervalMin || 180);
    setCrawlLongSleepIntervalMax(settings.longSleepIntervalMax || 300);

    toast.success('话题爬取设置已更新');
  };

  // 获取更多评论
  const fetchMoreComments = async (topicId: number | string) => {
    const id = String(topicId);
    if (fetchingComments.has(id)) {
      return; // 防止重复请求
    }

    setFetchingComments(prev => new Set(prev).add(id));

    try {
      const result = await apiClient.fetchTopicComments(groupId, id);
      toast.success(result.message);

      // 重新加载话题数据以显示新评论
      if (result.comments_fetched > 0) {
        await loadTopics();
      }
    } catch (error) {
      toast.error('获取评论失败');
      console.error('获取评论失败:', error);
    } finally {
      setFetchingComments(prev => {
        const newSet = new Set(prev);
        newSet.delete(id);
        return newSet;
      });
    }
  };

  // 获取文件状态
  const getFileStatus = useCallback(async (fileId: number, fileName?: string, fileSize?: number, signal?: AbortSignal) => {
    const throwIfAborted = () => {
      if (signal?.aborted) throw signal.reason ?? new DOMException('Aborted', 'AbortError');
    };
    const getLocalStatus = async (): Promise<FileStatus | null> => {
      if (!fileName || fileSize === undefined) {
        return null;
      }

      const localStatus = await apiClient.checkLocalFileStatus(groupId, fileName, fileSize, {
        signal,
        timeoutMs: 10_000,
      }) as any;
      return {
        file_id: fileId,
        name: fileName,
        size: fileSize,
        download_status: localStatus.is_complete ? 'downloaded' : 'pending',
        local_exists: localStatus.local_exists,
        local_size: localStatus.local_size,
        local_path: localStatus.local_path,
        is_complete: localStatus.is_complete
      };
    };

    try {
      // 首先尝试从数据库获取文件状态
      const status = await apiClient.getFileStatus(groupId, fileId, { signal, timeoutMs: 10_000 }) as FileStatus;

      if (status.download_status === 'not_collected') {
        try {
          const localStatus = await getLocalStatus();
          if (localStatus) {
            setFileStatuses(prev => new Map(prev).set(fileId, localStatus));
            return localStatus;
          }
        } catch (localError) {
          if (signal?.aborted) throw localError;
          console.error('检查本地文件失败:', localError);
        }
      }

      setFileStatuses(prev => new Map(prev).set(fileId, status));
      return status;
    } catch (error) {
      throwIfAborted();
      console.error('从数据库获取文件状态失败:', error);

      // 如果数据库中没有文件，但有文件名和大小，检查本地文件
      if (fileName && fileSize !== undefined) {
        try {
          const status = await getLocalStatus();
          if (!status) {
            throw new Error('Local status unavailable');
          }
          setFileStatuses(prev => new Map(prev).set(fileId, status));
          return status;
        } catch (localError) {
          if (signal?.aborted) throw localError;
          console.error('检查本地文件失败:', localError);
        }
      }

      // 如果都失败了，设置默认状态
      const defaultStatus: FileStatus = {
        file_id: fileId,
        name: fileName || '',
        size: fileSize || 0,
        download_status: fileName ? 'pending' : 'not_collected',
        local_exists: false,
        local_size: 0,
        is_complete: false
      };
      setFileStatuses(prev => new Map(prev).set(fileId, defaultStatus));
      return defaultStatus;
    }
  }, [groupId]);

  // 下载单个文件：创建请求与状态轮询都按群组 + 文件隔离，切群/卸载时统一取消。
  const downloadSingleFile = async (fileId: number, fileName: string, fileSize?: number) => {
    const key = `${groupId}:${fileId}`;
    if (fileDownloadOperationsRef.current.has(key)) {
      return; // 防止重复下载
    }

    const operation: FileDownloadOperation = {
      groupId,
      fileId,
      controller: new AbortController(),
    };
    fileDownloadOperationsRef.current.set(key, operation);
    setDownloadingFiles(prev => new Set(prev).add(fileId));

    const isCurrent = () => mountedRef.current
      && groupIdRef.current === groupId
      && fileDownloadOperationsRef.current.get(key) === operation;
    const finish = () => {
      operation.stopPolling?.();
      operation.controller.abort();
      if (fileDownloadOperationsRef.current.get(key) === operation) {
        fileDownloadOperationsRef.current.delete(key);
        setDownloadingFiles(prev => {
          const next = new Set(prev);
          next.delete(fileId);
          return next;
        });
      }
    };

    try {
      const response = await apiClient.downloadSingleFile(groupId, fileId, fileName, fileSize, {
        signal: operation.controller.signal,
        timeoutMs: 20_000,
      });
      if (!isCurrent()) return;
      if (!response.task_id) throw new Error('下载任务创建响应缺少 task_id');
      operation.taskId = response.task_id;
      toast.success(`文件下载任务已创建: ${response.task_id}`);

      // 记录任务ID用于日志标签页查看，保持当前话题列表不跳转。
      setCurrentTaskId(response.task_id);

      let attempts = 0;
      const poller = createSerialPoller({
        intervalMs: 5_000,
        task: async (signal) => {
          attempts += 1;
          let taskStatus: string | undefined;
          try {
            const task = await apiClient.getTask(response.task_id, { signal, timeoutMs: 10_000 });
            if (!isCurrent() || signal.aborted) return;
            taskStatus = task.status;
            if (['failed', 'cancelled', 'unknown'].includes(task.status)) {
              finish();
              return;
            }

            const status = await getFileStatus(fileId, fileName, fileSize, signal);
            if (!isCurrent() || signal.aborted) return;
            if (status.is_complete) {
              toast.success(`文件下载完成: ${fileName}`);
              finish();
            } else if (task.status === 'completed' || attempts >= 12) {
              finish();
            }
          } catch (error) {
            if (!isCurrent() || signal.aborted) return;
            if (attempts >= 12 || ['failed', 'cancelled', 'unknown'].includes(taskStatus || '')) {
              console.warn('停止单文件状态轮询:', error);
              finish();
            }
          }
        },
      });
      operation.stopPolling = () => poller.stop();
      poller.start();
    } catch (error) {
      if (isCurrent() && !operation.controller.signal.aborted) {
        toast.error(`文件下载失败: ${error instanceof Error ? error.message : '未知错误'}`);
      }
      finish();
    }
  };

  // 切换内容展开状态
  const toggleContent = (topicId: number | string) => {
    const key = String(topicId);
    setExpandedContent(prev => {
      const newSet = new Set(prev);
      if (newSet.has(key)) {
        newSet.delete(key);
      } else {
        newSet.add(key);
      }
      return newSet;
    });
  };



  const getTypeBadge = (type: string) => {
    switch (type) {
      case 'private':
        return <Badge variant="secondary" className="text-xs px-1.5 py-0.5">私密</Badge>;
      case 'public':
        return <Badge variant="secondary" className="text-xs px-1.5 py-0.5">公开</Badge>;
      case 'pay':
        return <Badge variant="outline" className="border-blue-200 bg-blue-50 text-blue-700 text-xs px-1.5 py-0.5">付费</Badge>;
      default:
        return <Badge variant="secondary" className="text-xs px-1.5 py-0.5">未知</Badge>;
    }
  };

  const getStatusBadge = (status?: string) => {
    switch (status) {
      case 'active':
        return <Badge className="bg-green-100 text-green-800 text-xs">活跃</Badge>;
      case 'expiring_soon':
        return <Badge className="bg-yellow-100 text-yellow-800 text-xs">即将到期</Badge>;
      case 'expired':
        return <Badge className="bg-red-100 text-red-800 text-xs">已过期</Badge>;
      default:
        return null;
    }
  };

  const formatDate = (dateString?: string) => {
    if (!dateString) return '';
    try {
      return new Date(dateString).toLocaleDateString('zh-CN');
    } catch {
      return '';
    }
  };

  const formatDateTime = (dateString: string) => {
    if (!dateString) return '未知时间';
    try {
      const date = new Date(dateString);
      return date.toLocaleString('zh-CN', {
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit'
      });
    } catch {
      return '时间格式错误';
    }
  };

  const formatGapDuration = (gap: GapCandidate) => {
    if (gap.gap_days >= 1) {
      return `${gap.gap_days} 天`;
    }
    return `${gap.gap_hours} 小时`;
  };

  // 格式化获取时间
  const formatImportedTime = (importedAt: string) => {
    if (!importedAt) return '';
    try {
      const date = new Date(importedAt);
      return date.toLocaleString('zh-CN', {
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit'
      });
    } catch {
      return importedAt;
    }
  };

  // 话题卡片组件
  const TopicCard = ({ topic, searchTerm, topicDetail, selected, onToggleSelected, onToggleFavorite, favoritePending, onToggleImageSave, imageSavePending, imageSaveSaving }: {
    topic: any;
    searchTerm?: string;
    topicDetail?: any;
    selected: boolean;
    onToggleSelected: (topicId: number | string) => void;
    onToggleFavorite: (topicId: number | string) => void;
    favoritePending: boolean;
    onToggleImageSave: (topicId: number | string, enabled: boolean) => void;
    imageSavePending: boolean;
    imageSaveSaving: boolean;
  }) => {
    const cardRef = useRef<HTMLDivElement>(null);
    const contentRef = useRef<HTMLDivElement>(null);

    // 详情由父组件预取并通过 props 提供
    const article = topicDetail?.talk?.article;
    const articleUrl = getSafeHttpUrl(article?.article_url || article?.inline_article_url);
    const imageSaveEnabled = Boolean(topic.image_save_enabled || imageSaveSaving);
    const imageSaveLabel = imageSavePending
      ? '处理中'
      : imageSaveSaving
        ? '保存中'
        : topic.image_save_partial
          ? '部分保存'
          : imageSaveEnabled
            ? '已保存'
            : '保存图片';
    const imageSaveTitle = topic.image_save_partial
      ? `已保存 ${topic.image_local_count ?? 0} 张，网络 ${topic.image_network_count ?? 0} 张；关闭将删除已保存图片。仅对该话题生效，不受全局开关影响`
      : imageSaveEnabled
        ? '关闭保存并删除该话题已保存的本地图片（仅对该话题生效，不受全局开关影响）'
        : '后台保存该话题的全部图片到本地数据库：仅对该话题生效，不受全局开关影响';

    return (
      <div ref={cardRef} className="w-full max-w-full overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm transition-colors hover:border-slate-300" style={{width: '100%', maxWidth: '100%', boxSizing: 'border-box'}}>
        <div className="p-4 w-full max-w-full" style={{width: '100%', maxWidth: '100%', boxSizing: 'border-box'}}>
          <div className="space-y-3 w-full">
            {/* 作者信息和徽章 */}
            <div className="flex items-start justify-between">
              <div className="flex items-center gap-2">
                {/* 根据话题类型显示不同的作者信息 */}
                {topic.type === 'q&a' ? (
                  // 问答类型显示回答者信息
                  topicDetail?.answer?.owner && (
                    <>
                      <Avatar
                        src={apiClient.getProxyImageUrl(topicDetail.answer.owner.avatar_url, groupId.toString())}
                        name={topicDetail.answer.owner.name}
                        className="h-8 w-8"
                      />
                      <div className="flex-1">
                        <div className="flex items-center gap-2">
                          <span className="text-sm font-medium text-gray-900">
                            {topicDetail.answer.owner.name}
                          </span>
                          {/* IP信息放在姓名右边 */}
                          {topicDetail.answer.owner.location && (
                            <span className="text-xs text-gray-400">
                              来自 {topicDetail.answer.owner.location}
                            </span>
                          )}
                        </div>
                        <div className="text-xs text-gray-500">
                          {formatDateTime(topic.create_time)}
                        </div>
                      </div>
                    </>
                  )
                ) : (
                  // 其他类型显示原作者信息
                  topic.author && (
                    <>
                      <Avatar
                        src={apiClient.getProxyImageUrl(topic.author.avatar_url, groupId.toString())}
                        name={topic.author.name}
                        className="h-8 w-8"
                      />
                      <div className="flex-1">
                        <div className="flex items-center gap-2">
                          <span className="text-sm font-medium text-gray-900">
                            {topic.author.name}
                          </span>
                          {/* IP信息放在姓名右边 */}
                          {topicDetail?.talk?.owner?.location && (
                            <span className="text-xs text-gray-400">
                              来自 {topicDetail.talk.owner.location}
                            </span>
                          )}
                        </div>
                        <div className="text-xs text-gray-500">
                          {formatDateTime(topic.create_time)}
                        </div>
                      </div>
                    </>
                  )
                )}
              </div>
              <div className="flex flex-col items-end gap-1">
                {/* 徽章和刷新按钮 */}
                <div className="flex items-center gap-2">
                  <label className="flex cursor-pointer items-center gap-1 text-xs text-gray-600" title="选择该话题用于导出">
                    <input
                      type="checkbox"
                      checked={selected}
                      onChange={() => onToggleSelected(topic.topic_id)}
                      className="h-3.5 w-3.5 accent-blue-600"
                    />
                    导出
                  </label>
                  <Badge variant="secondary" className="text-xs">
                    {topic.type}
                  </Badge>
                  {topic.sticky && (
                    <Badge variant="outline" className="text-xs text-red-600 border-red-200">
                      置顶
                    </Badge>
                  )}
                  {topic.digested && (
                    <Badge variant="outline" className="text-xs text-green-600 border-green-200">
                      精华
                    </Badge>
                  )}

                  {/* 收藏来源标记：本地 / 平台 / 两者都有 */}
                  {topic.favorite_source === 'platform' && (
                    <Badge variant="outline" className="text-xs text-sky-600 border-sky-300 bg-sky-50">
                      平台收藏
                    </Badge>
                  )}
                  {topic.favorite_source === 'local+platform' && (
                    <Badge variant="outline" className="text-xs text-amber-700 border-amber-300 bg-amber-50">
                      本地+平台
                    </Badge>
                  )}
                  {topic.favorite_source === 'local' && (
                    <Badge variant="outline" className="text-xs text-amber-600 border-amber-300 bg-amber-50">
                      本地收藏
                    </Badge>
                  )}
                  <button
                    type="button"
                    onClick={() => onToggleFavorite(topic.topic_id)}
                    disabled={favoritePending}
                    className={`flex items-center gap-1 text-xs transition-colors ml-2 disabled:text-gray-400 ${
                      topic.is_local_favorite
                        ? 'text-amber-600 hover:text-amber-800'
                        : topic.is_platform_favorite
                          ? 'text-sky-600 hover:text-sky-800'
                          : 'text-gray-500 hover:text-amber-600'
                    }`}
                    title={
                      topic.is_local_favorite || topic.is_platform_favorite
                        ? '取消收藏（从本地收藏列表移除；不影响网页端，后续同步也不会再加回）'
                        : '加入本地收藏（仅保存在本地数据库）'
                    }
                  >
                    <Star className={`w-3 h-3 ${topic.is_local_favorite ? 'fill-amber-400' : topic.is_platform_favorite ? 'fill-sky-300' : ''}`} />
                    {favoritePending
                      ? '处理中'
                      : topic.is_local_favorite || topic.is_platform_favorite
                        ? '取消收藏'
                        : '本地收藏'}
                  </button>

                  {/* 话题级图片按需保存 */}
                  {imageSaveEnabled ? (
                    <AlertDialog>
                      <AlertDialogTrigger asChild>
                        <button
                          type="button"
                          role="switch"
                          aria-checked="true"
                          disabled={imageSavePending}
                          className="flex items-center gap-1 text-xs text-emerald-700 hover:text-emerald-900 disabled:text-gray-400 transition-colors ml-2"
                          title={imageSaveTitle}
                        >
                          <ImageIcon className="w-3 h-3" />
                          {imageSaveLabel}
                        </button>
                      </AlertDialogTrigger>
                      <AlertDialogContent>
                        <AlertDialogHeader>
                          <AlertDialogTitle>关闭该话题的图片保存？</AlertDialogTitle>
                          <AlertDialogDescription>
                            将停止正在进行的保存任务，并删除该话题已保存的 {topic.image_local_count ?? 0} 张本地图片。图片链接和话题内容会保留，之后仍可从网络加载。
                          </AlertDialogDescription>
                        </AlertDialogHeader>
                        <AlertDialogFooter>
                          <AlertDialogCancel>取消</AlertDialogCancel>
                          <AlertDialogAction onClick={() => onToggleImageSave(topic.topic_id, false)}>
                            关闭并删除本地图片
                          </AlertDialogAction>
                        </AlertDialogFooter>
                      </AlertDialogContent>
                    </AlertDialog>
                  ) : (
                    <button
                      type="button"
                      role="switch"
                      aria-checked="false"
                      onClick={() => onToggleImageSave(topic.topic_id, true)}
                      disabled={imageSavePending || !topic.image_total}
                      className="flex items-center gap-1 text-xs text-gray-500 hover:text-emerald-700 disabled:text-gray-300 transition-colors ml-2"
                      title={topic.image_total ? imageSaveTitle : '该话题没有图片'}
                    >
                      {imageSaveSaving ? <Loader2 className="w-3 h-3 animate-spin" /> : <ImageIcon className="w-3 h-3" />}
                      {imageSaveLabel}
                    </button>
                  )}

                  {/* 刷新按钮 */}
                  <button type="button"
                    onClick={() => refreshSingleTopic(topic.topic_id)}
                    disabled={refreshingTopics.has(topic.topic_id)}
                    className="flex items-center gap-1 text-xs text-blue-600 hover:text-blue-800 disabled:text-gray-400 transition-colors ml-2"
                    title="从服务器重新获取最新数据"
                  >
                    <RotateCcw className={`w-3 h-3 ${refreshingTopics.has(topic.topic_id) ? 'animate-spin' : ''}`} />
                    {refreshingTopics.has(topic.topic_id) ? '获取中' : '远程刷新'}
                  </button>

                  {/* 导出 ZIP（含 README.md 与 assets/，离线可看） */}
                  <a
                    href={apiClient.getTopicMarkdownExportUrl(topic.topic_id, groupId)}
                    className="flex items-center gap-1 text-xs text-emerald-600 hover:text-emerald-800 transition-colors ml-2"
                    title="导出为 ZIP 包（含 Markdown + 图片）"
                  >
                    <Download className="w-3 h-3" />
                    ZIP
                  </a>

                  <AlertDialog>
                    <AlertDialogTrigger asChild>
                      <button
                        type="button"
                        disabled={deletingTopics.has(topic.topic_id)}
                        className="flex items-center gap-1 text-xs text-red-600 hover:text-red-800 disabled:text-gray-400 transition-colors ml-2"
                        title="删除该话题（本地数据库）"
                      >
                        <Trash2 className="w-3 h-3" />
                        {deletingTopics.has(topic.topic_id) ? '删除中' : '删除'}
                      </button>
                    </AlertDialogTrigger>
                    <AlertDialogContent>
                      <AlertDialogHeader>
                        <AlertDialogTitle className="text-red-600">确认删除该话题</AlertDialogTitle>
                        <AlertDialogDescription className="text-red-700">
                          此操作将永久删除该话题及其所有关联数据（评论、用户信息等），且不可恢复。确定要继续吗？
                        </AlertDialogDescription>
                      </AlertDialogHeader>
                      <AlertDialogFooter>
                        <AlertDialogCancel>取消</AlertDialogCancel>
                        <AlertDialogAction
                          onClick={() => deleteSingleTopicConfirmed(topic.topic_id)}
                          className="bg-red-600 hover:bg-red-700 focus:ring-red-600"
                        >
                          确认删除
                        </AlertDialogAction>
                      </AlertDialogFooter>
                    </AlertDialogContent>
                  </AlertDialog>
                </div>

                {/* 获取时间信息 */}
                {topic.imported_at && (
                  <div className="text-xs text-gray-400 flex items-center gap-1">
                    <Clock className="w-3 h-3" />
                    <span>获取于: {formatImportedTime(topic.imported_at)}</span>
                  </div>
                )}
              </div>
            </div>

            {/* 话题内容 */}
            <div className="space-y-3 w-full overflow-hidden">
              {topic.type === 'q&a' ? (
                // 问答类型话题 - 采用官网样式
                <div className="space-y-4">
                  {/* 问题部分 */}
                  {(topic.question_text || topicDetail?.question?.text) && (
                    <div className="w-full max-w-full overflow-hidden" style={{minWidth: 0}}>
                      {/* 提问者信息 */}
                      <div className="text-sm text-gray-600 mb-2">
                        <span className="font-medium">
                          {topicDetail?.question?.anonymous ? '匿名用户' :
                           topicDetail?.question?.owner?.name || '用户'} 提问：
                        </span>
                        {/* 匿名用户的IP信息 */}
                        {topicDetail?.question?.anonymous && topicDetail?.question?.owner_location && (
                          <span className="text-xs text-gray-400 ml-2">
                            来自 {topicDetail.question.owner_location}
                          </span>
                        )}
                      </div>

                      {/* 问题内容 - 使用引用样式，文字颜色更淡 */}
                      <div className="bg-gray-50 border-l-4 border-gray-300 pl-4 py-3 rounded-r-lg w-full max-w-full overflow-hidden" style={{minWidth: 0}}>
                        <div
                          className="text-sm text-gray-500 whitespace-pre-wrap break-words break-all leading-relaxed prose prose-sm max-w-none prose-p:my-1 prose-strong:text-gray-700 prose-a:text-blue-500 prose-a:align-middle"
                          style={{wordBreak: 'break-all', overflowWrap: 'anywhere'}}
                          dangerouslySetInnerHTML={createSafeHtmlWithHighlight(topic.question_text || topicDetail?.question?.text || '', searchTerm)}
                        />
                        {/* 提问图片：仅展示已入库 BLOB */}
                        {topicDetail?.question?.images && topicDetail.question.images.length > 0 && (
                          <div className="mt-2">
                            <ImageGallery
                              images={topicDetail.question.images}
                              size="small"
                              groupId={groupId.toString()}
                            />
                          </div>
                        )}
                      </div>
                    </div>
                  )}

                  {/* 回答部分 - 不再显示头像，因为已经在顶部显示了 */}
                  {(topic.answer_text || topicDetail?.answer?.text) && (
                    <div className="w-full">
                      <div className="w-full max-w-full overflow-hidden" style={{minWidth: 0}}>
                        <div
                          className={`text-sm text-gray-800 whitespace-pre-wrap break-words break-all leading-relaxed prose prose-sm max-w-none prose-p:my-1 prose-strong:text-gray-900 prose-a:text-blue-600 ${
                            !expandedContent.has(topic.topic_id) ? 'line-clamp-8' : ''
                          }`}
                          style={{
                            wordBreak: 'break-all',
                            overflowWrap: 'anywhere'
                          }}
                          dangerouslySetInnerHTML={createSafeHtmlWithHighlight(topic.answer_text || topicDetail?.answer?.text || '', searchTerm)}
                        />
                        {/* 回答图片：仅展示已入库 BLOB */}
                        {topicDetail?.answer?.images && topicDetail.answer.images.length > 0 && (
                          <div className="mt-2">
                            <ImageGallery
                              images={topicDetail.answer.images}
                              size="small"
                              groupId={groupId.toString()}
                            />
                          </div>
                        )}
                      </div>
                      {(extractPlainText(topic.answer_text || topicDetail?.answer?.text || '').split('\n').length > 4 || extractPlainText(topic.answer_text || topicDetail?.answer?.text || '').length > 300) && (
                        <div className="text-center mt-2">
                          <button type="button"
                            onClick={() => toggleContent(topic.topic_id)}
                            className="text-xs text-blue-600 hover:text-blue-800 font-medium transition-colors"
                          >
                            {expandedContent.has(topic.topic_id) ? '收起' : '展开全部'}
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              ) : (
                // 其他类型话题
                <div className="w-full">
                  {topic.talk_text ? (
                    <div className="w-full">
                      <div ref={contentRef} className="bg-gray-50 rounded-lg p-3 w-full max-w-full overflow-hidden" style={{minWidth: 0}}>
                        <div
                          className={`text-sm text-gray-800 whitespace-pre-wrap break-words break-all prose prose-sm max-w-none prose-p:my-1 prose-strong:text-gray-900 prose-a:text-blue-600 ${
                            !expandedContent.has(topic.topic_id) ? 'line-clamp-8' : ''
                          }`}
                          style={{wordBreak: 'break-all', overflowWrap: 'anywhere'}}
                          dangerouslySetInnerHTML={createSafeHtmlWithHighlight(topic.talk_text, searchTerm)}
                        />
                      </div>
                      {(extractPlainText(topic.talk_text).split('\n').length > 4 || extractPlainText(topic.talk_text).length > 300) && (
                        <div className="text-center mt-2">
                          <button type="button"
                            onClick={() => toggleContent(topic.topic_id)}
                            className="text-xs text-blue-600 hover:text-blue-800 font-medium transition-colors"
                          >
                            {expandedContent.has(topic.topic_id) ? '收起' : '展开全部'}
                          </button>
                        </div>
                      )}
                    </div>
                  ) : topic.title ? (
                    <div className="w-full">
                      <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 w-full max-w-full overflow-hidden">
                        <div
                          className={`text-sm text-gray-800 break-words prose prose-sm max-w-none prose-p:my-1 prose-strong:text-gray-900 prose-a:text-blue-600 ${
                            !expandedContent.has(topic.topic_id) ? 'line-clamp-8' : ''
                          }`}
                          dangerouslySetInnerHTML={createSafeHtmlWithHighlight(topic.title, searchTerm)}
                        />
                      </div>
                      {topic.title && (extractPlainText(topic.title).split('\n').length > 4 || extractPlainText(topic.title).length > 300) && (
                        <div className="text-center mt-2">
                          <button type="button"
                            onClick={() => toggleContent(topic.topic_id)}
                            className="text-xs text-blue-600 hover:text-blue-800 font-medium transition-colors"
                          >
                            {expandedContent.has(topic.topic_id) ? '收起' : '展开全部'}
                          </button>
                        </div>
                      )}
                    </div>
                  ) : null}
                </div>
              )}
            </div>

            {/* 文章链接（适配 talk.article） */}
            {article && (
              <div className="bg-blue-50 border border-blue-200 rounded-md p-2 mt-2">
                {articleUrl ? (
                  <a
                    href={articleUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-sm text-blue-600 hover:text-blue-800 inline-flex items-center gap-1"
                    title={article.title || '查看文章'}
                  >
                    <ExternalLink className="w-3 h-3" />
                    {article.title || '查看文章'}
                  </a>
                ) : (
                  <span className="text-sm text-blue-800">{article.title || '查看文章'}</span>
                )}
              </div>
            )}

            {/* 话题图片 */}
            {topicDetail?.talk?.images && topicDetail.talk.images.length > 0 && (
              <ImageGallery
                images={topicDetail.talk.images}
                className="w-full max-w-full"
                groupId={groupId.toString()}
              />
            )}

            {/* 话题文件 */}
            {topicDetail?.talk?.files && topicDetail.talk.files.length > 0 && (
              <div className="space-y-2 w-full max-w-full overflow-hidden" style={{width: '100%', maxWidth: '100%', boxSizing: 'border-box'}}>
                <div className="space-y-2">
                  {topicDetail.talk.files.map((file: any) => {
                    // 根据文件扩展名获取图标组件
                    const getFileIcon = (fileName: string) => {
                      const ext = fileName.split('.').pop()?.toLowerCase();
                      const iconProps = { className: "w-6 h-6 text-gray-600" };

                      switch (ext) {
                        case 'pdf':
                          return <FileText {...iconProps} className="w-6 h-6 text-red-600" />;
                        case 'doc':
                        case 'docx':
                          return <FileText {...iconProps} className="w-6 h-6 text-blue-600" />;
                        case 'xls':
                        case 'xlsx':
                          return <FileText {...iconProps} className="w-6 h-6 text-green-600" />;
                        case 'ppt':
                        case 'pptx':
                          return <FileText {...iconProps} className="w-6 h-6 text-orange-600" />;
                        case 'zip':
                        case 'rar':
                        case '7z':
                          return <Archive {...iconProps} className="w-6 h-6 text-purple-600" />;
                        case 'jpg':
                        case 'jpeg':
                        case 'png':
                        case 'gif':
                          return <FileImage {...iconProps} className="w-6 h-6 text-pink-600" />;
                        case 'mp4':
                        case 'avi':
                        case 'mov':
                          return <FileVideo {...iconProps} className="w-6 h-6 text-indigo-600" />;
                        case 'mp3':
                        case 'wav':
                        case 'flac':
                          return <FileAudio {...iconProps} className="w-6 h-6 text-yellow-600" />;
                        case 'txt':
                          return <FileText {...iconProps} />;
                        default:
                          return <File {...iconProps} />;
                      }
                    };

                    const formatFileSize = (bytes: number) => {
                      if (bytes === 0) return '0 B';
                      const k = 1024;
                      const sizes = ['B', 'KB', 'MB', 'GB'];
                      const i = Math.floor(Math.log(bytes) / Math.log(k));
                      return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
                    };

                    const fileStatus = fileStatuses.get(file.file_id);
                    const isDownloading = downloadingFiles.has(file.file_id);
                    const isDownloaded = fileStatus?.is_complete || false;

                    return (
                      <div key={file.file_id} className={`flex items-center gap-3 p-3 rounded-lg border ${
                        isDownloaded
                          ? 'bg-green-50 border-green-200'
                          : 'bg-gray-50 border-gray-200'
                      }`}>
                        <div className="flex-shrink-0">
                          {getFileIcon(file.name)}
                        </div>
                        <div className="flex-1 min-w-0">
                          <div className="text-sm font-medium text-gray-900 truncate" title={file.name}>
                            {file.name}
                          </div>
                          <div className="text-xs text-gray-500 flex items-center gap-2">
                            <span>{formatFileSize(file.size)}</span>
                            {file.download_count > 0 && (
                              <span>• 下载 {file.download_count} 次</span>
                            )}
                            {file.create_time && (
                              <span>• {formatDateTime(file.create_time)}</span>
                            )}
                            {/* 文件状态显示 */}
                            {fileStatus && (
                              <span className={`• ${
                                fileStatus.download_status === 'not_collected' ? 'text-gray-500' :
                                fileStatus.is_complete ? 'text-green-600' : 'text-orange-600'
                              }`}>
                                {fileStatus.download_status === 'not_collected' ? '未收集' :
                                 fileStatus.is_complete ? '已下载' : '未下载'}
                              </span>
                            )}
                          </div>
                          {/* 文件路径显示 */}
                          {fileStatus?.local_path && (
                            <div className="text-xs text-green-600 mt-1 truncate" title={fileStatus.local_path}>
                              📁 {fileStatus.local_path}
                            </div>
                          )}
                        </div>
                        <div className="flex-shrink-0">
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={async () => {
                              // 点击时检查文件状态
                              const latestStatus = await getFileStatus(file.file_id, file.name, file.size);

                              // 如果文件已经下载完成，显示提示
                              if (latestStatus?.is_complete) {
                                toast.info(`文件已存在: ${latestStatus.local_path}`);
                                return;
                              }

                              downloadSingleFile(file.file_id, file.name, file.size);
                            }}
                            disabled={isDownloading}
                            className="flex items-center gap-1"
                          >
                            {isDownloading ? (
                              <>
                                <RefreshCw className="w-3 h-3 animate-spin" />
                                下载中
                              </>
                            ) : (
                              <>
                                <Download className="w-3 h-3" />
                                下载
                              </>
                            )}
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* 评论 */}
            {topicDetail?.show_comments && topicDetail.show_comments.length > 0 && (() => {
              const isExpanded = expandedComments.has(topic.topic_id);
              const visibleCommentCount = isExpanded
                ? topicDetail.show_comments.length
                : calculateVisibleComments(topicDetail.show_comments);
              const commentsToShow = topicDetail.show_comments.slice(0, visibleCommentCount);

              return (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <h4 className="text-xs font-medium text-gray-600">
                      评论 ({topicDetail.comments_count || 0})
                    </h4>
                    {/* 获取更多评论按钮 */}
                    {(topicDetail.comments_count || 0) > 8 && (
                      <button type="button"
                        onClick={() => fetchMoreComments(topic.topic_id)}
                        disabled={fetchingComments.has(topic.topic_id)}
                        className="text-xs text-blue-600 hover:text-blue-800 disabled:text-gray-400 flex items-center gap-1"
                      >
                        {fetchingComments.has(topic.topic_id) ? (
                          <>
                            <RefreshCw className="w-3 h-3 animate-spin" />
                            获取中...
                          </>
                        ) : (
                          <>
                            <RefreshCw className="w-3 h-3" />
                            获取更多
                          </>
                        )}
                      </button>
                    )}
                  </div>
                  <div className="space-y-2">
                    {commentsToShow.map((comment: any) => (
                    <div key={comment.comment_id} className="bg-gray-50 rounded-lg p-2">
                      <div className="flex items-center gap-2 mb-1">
                        <Avatar
                          src={apiClient.getProxyImageUrl(comment.owner.avatar_url, groupId.toString())}
                          name={comment.owner.name}
                          className="h-4 w-4"
                        />
                        <span className="text-xs font-medium text-gray-700">
                          {comment.owner.name}
                        </span>
                        {/* 显示回复关系 */}
                        {comment.repliee && (
                          <>
                            <span className="text-xs text-gray-400">回复</span>
                            <span className="text-xs font-medium text-blue-600">
                              {comment.repliee.name}
                            </span>
                          </>
                        )}
                        <span className="text-xs text-gray-500">
                          {formatDateTime(comment.create_time)}
                        </span>
                      </div>
                      <div
                        className="text-xs text-gray-600 ml-6 break-words prose prose-xs max-w-none prose-a:text-blue-600"
                        dangerouslySetInnerHTML={createSafeHtmlWithHighlight(comment.text, searchTerm)}
                      />

                      {/* 评论图片 */}
                      {comment.images && comment.images.length > 0 && (
                        <div className="ml-6 mt-2">
                          <ImageGallery
                            images={comment.images}
                            className="comment-images"
                            size="small"
                            groupId={groupId.toString()}
                          />
                        </div>
                      )}

                      {/* 嵌套回复评论（二级评论） */}
                      {comment.replied_comments && comment.replied_comments.length > 0 && (
                        <div className="ml-6 mt-2 space-y-2 border-l-2 border-gray-200 pl-3">
                          {comment.replied_comments.map((reply: any) => (
                            <div key={reply.comment_id} className="bg-white rounded p-2">
                              <div className="flex items-center gap-2 mb-1">
                                {reply.owner && (
                                  <Avatar
                                    src={apiClient.getProxyImageUrl(reply.owner.avatar_url || '', groupId.toString())}
                                    name={reply.owner.name}
                                    className="h-3 w-3"
                                  />
                                )}
                                <span className="text-xs font-medium text-gray-600">
                                  {reply.owner?.name || '未知用户'}
                                </span>
                                {reply.repliee && (
                                  <>
                                    <span className="text-xs text-gray-400">回复</span>
                                    <span className="text-xs font-medium text-blue-500">
                                      {reply.repliee.name}
                                    </span>
                                  </>
                                )}
                                <span className="text-xs text-gray-400">
                                  {formatDateTime(reply.create_time)}
                                </span>
                              </div>
                              <div
                                className="text-xs text-gray-500 ml-5 break-words prose prose-xs max-w-none prose-a:text-blue-600"
                                dangerouslySetInnerHTML={createSafeHtmlWithHighlight(reply.text || '', searchTerm)}
                              />
                              {/* 嵌套回复图片 */}
                              {reply.images && reply.images.length > 0 && (
                                <div className="ml-5 mt-1">
                                  <ImageGallery
                                    images={reply.images}
                                    className="reply-images"
                                    size="small"
                                    groupId={groupId.toString()}
                                  />
                                </div>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
                    {(() => {
                      // 修复展开收起按钮逻辑
                      const isExpanded = expandedComments.has(topic.topic_id);
                      const hasMoreComments = topicDetail.show_comments.length > visibleCommentCount;
                      const shouldShowToggle = isExpanded || hasMoreComments;

                      return shouldShowToggle && (
                        <div className="text-center mt-2">
                          <button type="button"
                            onClick={(e) => {
                              e.preventDefault();
                              e.stopPropagation();
                              toggleComments(topic.topic_id);
                            }}
                            className="text-xs text-blue-600 hover:text-blue-800 font-medium transition-colors"
                          >
                            {isExpanded ? '收起' : `展开全部 (${topicDetail.show_comments.length - visibleCommentCount}条)`}
                          </button>
                        </div>
                      );
                    })()}
                  </div>
              );
            })()}

            {/* 统计信息 */}
            <div className="flex items-center justify-between text-sm text-gray-500 pt-2 border-t border-gray-100">
              <div className="flex items-center gap-4">
                <span className="flex items-center gap-1">
                  <Heart className="w-4 h-4" />
                  {topic.likes_count || 0}
                </span>
                <span className="flex items-center gap-1">
                  <MessageCircle className="w-4 h-4" />
                  {topic.comments_count || 0}
                </span>
              </div>
            </div>

            {/* 点赞信息 */}
            {topicDetail?.latest_likes && topicDetail.latest_likes.length > 0 && (
              <div className="mt-2 text-xs text-gray-500">
                <span>
                  {topicDetail.latest_likes.map((like: any) => like.owner.name).join('、')}
                  {topicDetail.latest_likes.length === 1 ? ' 觉得很赞' : ' 等人觉得很赞'}
                </span>
              </div>
            )}
          </div>
        </div>
      </div>
    );
  };



  if (loading || isRetrying) {
    return (
      <div className="min-h-screen bg-gray-50 flex items-center justify-center p-4">
        <div className="flex flex-col items-center gap-3 px-6 py-5 rounded-xl border border-border bg-card shadow-sm">
          <Loader2 className="h-8 w-8 animate-spin text-primary" />
          <div className="text-sm font-medium text-foreground">
            {isRetrying ? `正在重试获取群组信息（第 ${retryCount} 次）` : '正在加载社群数据'}
          </div>
          <div className="text-xs text-muted-foreground">
            {isRetrying ? '检测到 API 防护机制，正在自动重试' : '首次进入需向后端请求群组信息，请稍候…'}
          </div>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="min-h-screen bg-gray-50 p-4">
        <div className="max-w-4xl mx-auto">
          <div className="mb-6">
            <Button
              variant="ghost"
              onClick={() => router.push('/groups')}
              className="flex items-center gap-2"
            >
              <ArrowLeft className="h-4 w-4" />
              返回社群管理
            </Button>
          </div>

          <Card className="max-w-md mx-auto border border-gray-200 shadow-none">
            <CardContent className="pt-6">
              <div className="text-center">
                <p className="text-red-600 mb-4">{error}</p>
                <Button onClick={() => loadGroupDetail()}>重试</Button>
              </div>
            </CardContent>
          </Card>
        </div>
      </div>
    );
  }

  if (!group) {
    return (
      <div className="min-h-screen bg-gray-50 p-4">
        <div className="max-w-4xl mx-auto">
          <div className="mb-6">
            <Button
              variant="ghost"
              onClick={() => router.push('/groups')}
              className="flex items-center gap-2"
            >
              <ArrowLeft className="h-4 w-4" />
              返回社群管理
            </Button>
          </div>

          <Card className="max-w-md mx-auto border border-gray-200 shadow-none">
            <CardContent className="pt-6">
              <div className="text-center">
                <p className="text-muted-foreground">未找到群组信息</p>
              </div>
            </CardContent>
          </Card>
        </div>
      </div>
    );
  }

  return (
    <ProductShell
      title={group.name}
      description="社群数据工作台 · 采集、下载与本地资源管理"
      actions={
        <>
          <Button variant="ghost" size="sm" onClick={() => router.push('/groups')} className="gap-1.5">
            <ArrowLeft className="h-4 w-4" />
            <span className="hidden sm:inline">返回社群管理</span>
          </Button>
          <Button variant="outline" size="sm" onClick={() => setScheduleDialogOpen(true)}>
            <Clock className="h-4 w-4" />
            <span className="hidden sm:inline">定时任务</span>
          </Button>
          <div className="relative hidden md:block">
            <Search className="absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              aria-label="搜索话题"
              placeholder="搜索话题..."
              value={searchTerm}
              onChange={(event) => { setSearchTerm(event.target.value); setCurrentPage(1); }}
              className="h-8 w-44 pl-8 text-xs lg:w-56"
            />
          </div>
          <Button variant="outline" size="sm" onClick={() => void loadTopics()} disabled={topicsLoading}>
            <RefreshCw className={`h-4 w-4 ${topicsLoading ? 'animate-spin' : ''}`} />
            {topicsLoading ? '加载中' : '刷新列表'}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Card className="overflow-hidden rounded-xl border-slate-200 shadow-sm">
          <div className="flex flex-col gap-5 p-5 lg:flex-row lg:items-center lg:justify-between">
            <div className="flex min-w-0 items-start gap-4">
              <SafeImage
                src={apiClient.getProxyImageUrl(group.background_url || '', groupId.toString())}
                alt={group.name}
                className="h-14 w-14 shrink-0 rounded-xl object-cover ring-1 ring-slate-200"
                fallbackClassName="h-14 w-14 rounded-xl"
                fallbackText={group.name.slice(0, 2)}
                fallbackGradient="from-blue-500 to-slate-700"
              />
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="truncate text-xl font-semibold tracking-tight text-slate-900">{group.name}</h2>
                  {getTypeBadge(group.type)}
                  {getStatusBadge(group.status)}
                </div>
                <p className="mt-1 line-clamp-2 max-w-2xl text-sm text-slate-500">
                  {group.description || '管理当前社群的本地话题、文件与采集任务。'}
                </p>
                <div className="mt-2 flex flex-wrap items-center gap-3 text-xs text-slate-500">
                  {hasColumns && (
                    <button type="button" onClick={handleOpenColumns} disabled={navigatingToColumns} className="inline-flex items-center gap-1 font-medium text-blue-600 hover:text-blue-700">
                      <BookOpen className="h-3.5 w-3.5" />{columnsTitle || '专栏'}
                    </button>
                  )}
                  {group.expiry_time && <span>到期时间：{formatDate(group.expiry_time)}</span>}
                  <span className="inline-flex items-center gap-1"><Database className="h-3.5 w-3.5" />本地数据工作区</span>
                </div>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:min-w-[430px]">
              {[
                { label: '本地话题', value: groupStats?.topics_count ?? 0 },
                { label: '文件记录', value: localFileCount },
                { label: '已下载', value: fileStats?.download_stats.downloaded ?? 0 },
                { label: '待下载', value: fileStats?.download_stats.pending ?? 0 },
              ].map((metric) => (
                <div key={metric.label} className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2.5">
                  <div className="text-xs text-slate-500">{metric.label}</div>
                  <div className="mt-1 text-lg font-semibold tabular-nums text-slate-900">{metric.value}</div>
                </div>
              ))}
            </div>
          </div>
        </Card>

        <div className="grid items-start gap-4 xl:grid-cols-[210px_minmax(0,1fr)_300px] 2xl:grid-cols-[240px_minmax(0,1fr)_340px]">
          <Card className="rounded-xl border-slate-200 shadow-sm xl:sticky xl:top-0">
            <CardContent className="space-y-5 p-4">
              <section>
                <div className="mb-3 flex items-center justify-between">
                  <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-900"><ListFilter className="h-4 w-4" />浏览筛选</h3>
                  {(selectedTag || localFavoriteFilter || digestFilter) && (
                    <button type="button" className="text-xs text-blue-600 hover:underline" onClick={() => { setSelectedTag(null); setLocalFavoriteFilter(false); setDigestFilter(false); setCurrentPage(1); }}>重置</button>
                  )}
                </div>
                <div className="relative mb-3 md:hidden">
                  <Search className="absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                  <Input aria-label="搜索话题" placeholder="搜索话题..." value={searchTerm} onChange={(event) => { setSearchTerm(event.target.value); setCurrentPage(1); }} className="h-9 pl-8 text-sm" />
                </div>
                <Button variant={localFavoriteFilter ? 'default' : 'outline'} size="sm" className="w-full justify-start" onClick={toggleLocalFavoriteFilter}>
                  <Star className={`h-4 w-4 ${localFavoriteFilter ? 'fill-current' : ''}`} />
                  {localFavoriteFilter ? '查看全部话题' : '只看收藏'}
                  <span className="ml-auto text-xs opacity-70">{localFavoriteCount}</span>
                </Button>
                <Button
                  variant={digestFilter ? 'default' : 'outline'}
                  size="sm"
                  className="mt-2 w-full justify-start"
                  onClick={toggleDigestFilter}
                >
                  <Sparkles className={`h-4 w-4 ${digestFilter ? 'fill-current' : ''}`} />
                  {digestFilter ? '查看全部话题' : '只看精华主题'}
                  <span className="ml-auto text-xs opacity-70">{digestCount}</span>
                </Button>
                <div className="mt-2 flex items-center justify-between gap-2">
                  <p className="text-xs leading-5 text-slate-500">
                    收藏 = 本地收藏 ∪ 平台收藏（同步只增不减，可在桌面端取消收藏）
                    {favoritePlatformCount > 0 ? `（平台 ${favoritePlatformCount} 条）` : ''}
                  </p>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-6 shrink-0 px-2 text-xs text-blue-600"
                    onClick={() => void handleSyncPlatformFavorites()}
                    disabled={favoriteSyncing}
                    title={favoriteLastSync ? `上次同步：${favoriteLastSync}` : '尚未同步平台收藏'}
                  >
                    {favoriteSyncing ? <Loader2 className="mr-1 h-3 w-3 animate-spin" /> : <RefreshCw className="mr-1 h-3 w-3" />}
                    同步平台收藏
                  </Button>
                </div>
                <div className="mt-2 flex items-center justify-between gap-2">
                  <p className="text-xs leading-5 text-slate-500">
                    {favoriteMissingCount > 0
                      ? `平台收藏中有 ${favoriteMissingCount} 条本地还没有正文，点开会是空白`
                      : '平台收藏的话题本地都已有正文'}
                  </p>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-6 shrink-0 px-2 text-xs text-blue-600"
                    onClick={() => void handleFetchMissingFavorites()}
                    disabled={favoriteFetching || favoriteMissingCount === 0}
                    title="按正常采集节奏逐条补采（走节流，命中限流会等待），不在同步时批量拉正文"
                  >
                    {favoriteFetching ? <Loader2 className="mr-1 h-3 w-3 animate-spin" /> : <Download className="mr-1 h-3 w-3" />}
                    {favoriteFetching ? '创建中' : '补采缺失收藏'}
                  </Button>
                </div>
                <div className="mt-2 flex items-center justify-between gap-2">
                  <p className="text-xs leading-5 text-slate-500">精华由平台标记，需先采集才能看到</p>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-6 shrink-0 px-2 text-xs text-amber-600"
                    onClick={() => void handleFetchDigests()}
                    disabled={fetchingDigests}
                    title="从平台拉取本群的精华主题"
                  >
                    {fetchingDigests ? <Loader2 className="mr-1 h-3 w-3 animate-spin" /> : <Sparkles className="mr-1 h-3 w-3" />}
                    {fetchingDigests ? '采集中' : '采集精华'}
                  </Button>
                </div>
              </section>

              <section className="border-t border-slate-200 pt-4">
                <h3 className="mb-3 text-sm font-semibold text-slate-900">话题标签</h3>
                {tagsLoading ? (
                  <div className="flex items-center gap-2 text-xs text-slate-500"><Loader2 className="h-3.5 w-3.5 animate-spin" />加载标签中...</div>
                ) : tags.length === 0 ? (
                  <div className="rounded-lg border border-dashed border-slate-200 px-3 py-5 text-center text-xs text-slate-500">暂无标签</div>
                ) : (
                  <div className="max-h-72 overflow-y-auto pr-1">
                    <VirtualizedTagList tags={tags} selectedTag={selectedTag} onSelectTag={handleSelectTag} />
                  </div>
                )}
              </section>

              <section className="border-t border-slate-200 pt-4 text-xs text-slate-500">
                <div className="mb-2 flex items-center justify-between">
                  <span className="font-medium text-slate-700">所属账号</span>
                  <Badge variant="outline" className="text-[10px]">自动匹配</Badge>
                </div>
                <div className="flex items-center gap-2">
                  {accountSelf?.avatar_url ? (
                    <Avatar
                      src={apiClient.getProxyImageUrl(accountSelf.avatar_url, groupId.toString())}
                      name={accountSelf?.name || groupAccount?.name || '默认账号'}
                      className="h-5 w-5"
                    />
                  ) : <span className="h-5 w-5 rounded-full bg-slate-200" />}
                  <span className="truncate text-slate-700">{accountSelf?.name || groupAccount?.name || '默认账号'}</span>
                </div>
                <div className="mt-3 flex justify-between"><span>加入时间</span><span className="text-slate-700">{formatDate(group.join_time) || '—'}</span></div>
              </section>
            </CardContent>
          </Card>

        {/* 中间：话题和日志 - 可滚动区域 */}
        <div className="flex-1 flex flex-col min-w-0 min-h-0">
          <Tabs value={activeTab} onValueChange={setActiveTab} className="flex flex-col h-full">
            {/* 固定的标签页头部 */}
            <div className="mb-4 flex-shrink-0 overflow-x-auto">
              <TabsList className="grid h-auto w-full min-w-0 grid-cols-3 gap-1 2xl:grid-cols-6">
                <TabsTrigger value="overview" className="flex items-center gap-2 text-xs">
                  <BarChart3 className="h-4 w-4" />
                  概览
                </TabsTrigger>
                <TabsTrigger value="topics" className="flex items-center gap-2 text-xs">
                  <MessageSquare className="h-4 w-4" />
                  话题
                </TabsTrigger>
                <TabsTrigger value="files" className="flex items-center gap-2 text-xs">
                  <FileImage className="h-4 w-4" />
                  文件与图片
                </TabsTrigger>
                <TabsTrigger value="settings" className="flex items-center gap-2 text-xs">
                  <Settings className="h-4 w-4" />
                  采集设置
                </TabsTrigger>
                <TabsTrigger value="stats" className="flex items-center gap-2 text-xs">
                  <BarChart3 className="h-4 w-4" />
                  统计
                </TabsTrigger>
                <TabsTrigger value="logs" className="flex items-center gap-2 text-xs">
                  <FileText className="h-4 w-4" />
                  任务日志
                </TabsTrigger>
              </TabsList>
            </div>

            {/* 概览 */}
            <TabsContent value="overview" className="flex-1 min-h-0 space-y-4 overflow-y-auto p-1">
              <GroupOverviewTab
                groupStats={groupStats}
                localFileCount={localFileCount}
                group={group}
                formatDate={formatDate}
                getStatusBadge={getStatusBadge}
              />
            </TabsContent>

            {/* 文件与图片 */}
            <TabsContent value="files" className="flex-1 min-h-0 space-y-4 overflow-y-auto p-1">
              <GroupFilesTab
                localFileCount={localFileCount}
                fileStatusCount={fileStatuses.size}
                blobStats={blobStats}
                onOpenDownload={() => setActiveMode('download')}
              />
            </TabsContent>

            {/* 采集设置 */}
            <TabsContent value="settings" className="flex-1 min-h-0 space-y-4 overflow-y-auto p-1">
              <GroupSettingsTab
                onOpenSchedule={() => setScheduleDialogOpen(true)}
                onSaved={() => { loadGroupStats(); loadTopics(); }}
              />
            </TabsContent>

            {/* 统计 */}
            <TabsContent value="stats" className="flex-1 min-h-0 space-y-4 overflow-y-auto p-1">
              <GroupStatsTab groupStats={groupStats} recentTasks={recentTasks} />
            </TabsContent>

            {/* 话题内容区域 */}
            <TabsContent value="topics" className="flex-1 flex flex-col min-h-0">
              {/* 可滚动的话题列表区域 */}
              <div className="flex-1 flex flex-col min-h-0">
                {topicsLoading ? (
                  <div className="flex-1 flex items-center justify-center">
                    <p className="text-muted-foreground">加载中...</p>
                  </div>
                ) : topics.length === 0 ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-3">
                    <p className="text-muted-foreground">
                      {localFavoriteFilter
                        ? '暂无本地收藏的话题'
                        : searchTerm
                          ? '没有找到匹配的话题'
                          : '暂无话题数据，请先进行数据采集'}
                    </p>
                    {localFavoriteFilter && (
                      <Button size="sm" variant="outline" className="h-7 text-xs" onClick={toggleLocalFavoriteFilter}>
                        查看全部话题
                      </Button>
                    )}
                  </div>
                ) : (
                  <>
                    {/* 导出范围选择栏 */}
                    <div className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-gray-200 bg-white px-3 py-2">
                      <div className="text-xs text-gray-600">
                        {localFavoriteFilter && (
                          <span className="mr-2 inline-flex items-center gap-1 rounded border border-amber-200 bg-amber-50 px-1.5 py-0.5 text-amber-700">
                            <Star className="h-3 w-3 fill-amber-400" />
                            仅显示本地收藏
                          </span>
                        )}
                        已选择 <span className="font-semibold text-blue-700">{selectedTopics.size}</span> 个话题
                        <span className="ml-2 text-gray-400">可导出选中、最新前 N 个或全部话题</span>
                      </div>
                      <div className="flex items-center gap-2">
                        <Button size="sm" variant="outline" className="h-7 text-xs" onClick={selectAllCurrentTopics}>
                          全选本页
                        </Button>
                        <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={() => setSelectedTopics(new Set())} disabled={selectedTopics.size === 0}>
                          清空选择
                        </Button>
                        <Dialog open={printDialogOpen} onOpenChange={setPrintDialogOpen}>
                          <DialogTrigger asChild>
                            <Button size="sm" className="h-7 text-xs">
                              <FileText className="mr-1 h-3 w-3" />
                              导出
                            </Button>
                          </DialogTrigger>
                          <DialogContent className="sm:max-w-[460px]">
                            <DialogHeader>
                              <DialogTitle>导出话题文档</DialogTitle>
                              <DialogDescription>
                                选择导出格式与范围；当前搜索词与标签筛选会同时生效。
                                {localFavoriteFilter && '“只看收藏”不参与范围计算，如需只导出收藏话题请在列表中勾选。'}
                              </DialogDescription>
                            </DialogHeader>
                            <div className="space-y-3 py-2">
                              {/* 格式选择 */}
                              <div className="space-y-2">
                                <Label className="text-xs">导出格式</Label>
                                <div className="grid grid-cols-3 gap-2">
                                  {([
                                    ['pdf', 'PDF', '纯文本，便于直接分享或打印'],
                                    ['docx', 'Word (.docx)', '可继续编辑，支持嵌入图片'],
                                    ['csv', '表格 (.csv)', '一行一个话题，可在 Excel 筛选统计'],
                                  ] as const).map(([value, label, desc]) => (
                                    <button
                                      key={value}
                                      type="button"
                                      disabled={pdfExporting}
                                      onClick={() => setExportFormat(value)}
                                      className={`rounded-lg border p-2 text-left transition-colors disabled:opacity-50 ${
                                        exportFormat === value ? 'border-blue-400 bg-blue-50' : 'border-gray-200 hover:bg-gray-50'
                                      }`}
                                    >
                                      <div className="text-sm font-medium">{label}</div>
                                      <div className="text-xs text-gray-500">{desc}</div>
                                    </button>
                                  ))}
                                </div>
                                {exportFormat === 'csv' && (
                                  <p className="text-xs text-gray-500">
                                    列含话题 ID、类型、标题、作者、创建时间、点赞/评论/阅读、标签与正文摘要（200 字）。UTF-8 带 BOM，Excel 双击打开不乱码。
                                  </p>
                                )}
                              </div>

                              <div className="space-y-2">
                                {([
                                  { value: 'selected', label: '导出选中话题', desc: `已选 ${selectedTopics.size} 个` },
                                  { value: 'first', label: '导出最新前 N 个话题', desc: '按话题时间从新到旧' },
                                  { value: 'all', label: '导出所有话题', desc: `当前群组约 ${groupStats?.topics_count ?? '全部'} 个` },
                                ] as const).map((option) => (
                                  <label key={option.value} className="flex cursor-pointer items-start gap-2 rounded-lg border border-gray-200 p-2 text-sm hover:bg-gray-50">
                                    <input
                                      type="radio"
                                      name="pdf-range"
                                      checked={pdfMode === option.value}
                                      onChange={() => setPdfMode(option.value)}
                                      className="mt-0.5 h-4 w-4 accent-blue-600"
                                    />
                                    <span>
                                      <span className="block font-medium">{option.label}</span>
                                      <span className="block text-xs text-gray-500">{option.desc}</span>
                                    </span>
                                  </label>
                                ))}
                              </div>

                              {pdfMode === 'first' && (
                                <div className="space-y-2">
                                  <label className="text-xs font-medium text-gray-700" htmlFor="pdf-first-count">导出数量</label>
                                  <Input
                                    id="pdf-first-count"
                                    type="number"
                                    min={1}
                                    max={5000}
                                    value={pdfFirstCount}
                                    onChange={(e) => setPdfFirstCount(Number(e.target.value) || 1)}
                                    className="h-8 text-xs"
                                  />
                                </div>
                              )}

                              <label
                                className={`flex cursor-pointer items-center gap-2 text-sm ${exportFormat === 'csv' ? 'opacity-50' : ''}`}
                                title={exportFormat === 'csv' ? '表格只导出话题本身，不含评论正文' : '文档中附上话题下的回答/评论'}
                              >
                                <input
                                  type="checkbox"
                                  checked={pdfIncludeComments && exportFormat !== 'csv'}
                                  disabled={exportFormat === 'csv'}
                                  onChange={(e) => setPdfIncludeComments(e.target.checked)}
                                  className="h-4 w-4 accent-blue-600"
                                />
                                包含话题下的回答/评论
                              </label>

                              {/* 图片仅 Word 支持 */}
                              <label
                                className={`flex cursor-pointer items-center gap-2 text-sm ${exportFormat === 'docx' ? '' : 'opacity-50'}`}
                                title={exportFormat === 'docx' ? '把话题图片嵌入 Word 文档' : 'PDF 暂不支持嵌入图片'}
                              >
                                <input
                                  type="checkbox"
                                  checked={exportFormat === 'docx' && exportIncludeImages}
                                  disabled={exportFormat !== 'docx'}
                                  onChange={(e) => setExportIncludeImages(e.target.checked)}
                                  className="h-4 w-4 accent-blue-600"
                                />
                                把话题中的图片一并导出（仅 Word）
                              </label>

                              <p className="text-xs text-gray-500">
                                {exportFormat === 'csv'
                                  ? '表格导出只读本地库，一行一个话题；范围、搜索词与标签筛选与文档导出一致，不含评论正文与图片。'
                                  : exportFormat === 'docx'
                                    ? 'Word 使用本地已采集内容生成；图片优先读取已入库的数据库图片，未入库的会临时下载。图片缺失不影响其余内容。'
                                    : 'PDF 使用本地已采集的文本内容生成，不含图片与外链文章抓取。全部话题可能耗时较长。'}
                              </p>
                            </div>
                            <DialogFooter>
                              <Button variant="outline" onClick={() => setPrintDialogOpen(false)} disabled={pdfExporting}>
                                取消
                              </Button>
                              <Button
                                onClick={() => void handleExportTopicsPdf()}
                                disabled={pdfExporting || (pdfMode === 'selected' && selectedTopics.size === 0)}
                              >
                                {pdfExporting ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}
                                生成 {exportFormat === 'csv' ? '表格' : exportFormat === 'docx' ? 'Word' : 'PDF'}
                              </Button>
                            </DialogFooter>
                          </DialogContent>
                        </Dialog>
                      </div>
                    </div>

                    {/* 使用ScrollArea组件实现美化的滚动条 */}
                    <ScrollArea ref={scrollAreaRef} className="flex-1 w-full">
                      <div className="topic-cards-container space-y-3 pr-4 max-w-full" style={{width: '100%', maxWidth: '100%', boxSizing: 'border-box'}}>
                        {topics.map((topic: any) => (
                          <div key={topic.topic_id} style={{width: '100%', maxWidth: '100%', boxSizing: 'border-box'}}>
                            <TopicCard
                              topic={topic}
                              searchTerm={searchTerm}
                              // 这里同样使用字符串形式的 topic_id 作为索引
                              topicDetail={topicDetails.get(String((topic as any).topic_id || ''))}
                              selected={selectedTopics.has(String((topic as any).topic_id || ''))}
                              onToggleSelected={toggleTopicSelection}
                              onToggleFavorite={toggleLocalFavorite}
                              favoritePending={favoritePending.has(String((topic as any).topic_id || ''))}
                              onToggleImageSave={toggleTopicImageSave}
                              imageSavePending={imageSavePending.has(String((topic as any).topic_id || ''))}
                              imageSaveSaving={imageSaveTasks.has(String((topic as any).topic_id || '')) || Boolean((topic as any).image_save_saving)}
                            />
                          </div>
                        ))}
                      </div>
                    </ScrollArea>

                    {/* 固定的分页控件 */}
                    {totalPages > 1 && (
                      <div className="flex-shrink-0 flex items-center justify-center gap-3 pt-4 border-t border-gray-200 mt-4">
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => setCurrentPage(Math.max(1, currentPage - 1))}
                          disabled={currentPage === 1}
                        >
                          上一页
                        </Button>

                        <div className="flex items-center gap-2">
                          <span className="text-sm text-gray-600">第</span>
                          <input
                            type="number"
                            min="1"
                            max={totalPages}
                            defaultValue={currentPage}
                            key={currentPage} // 强制重新渲染以更新defaultValue
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') {
                                const value = e.currentTarget.value;
                                if (value === '') {
                                  return;
                                }
                                const page = parseInt(value);
                                if (!isNaN(page) && page >= 1 && page <= totalPages) {
                                  setCurrentPage(page);
                                }
                              }
                            }}
                            onBlur={(e) => {
                              const value = e.target.value;
                              // 失去焦点时进行页面跳转或恢复
                              if (value === '' || isNaN(parseInt(value))) {
                                // 输入为空或无效，恢复到当前页
                                e.target.value = currentPage.toString();
                              } else {
                                const page = parseInt(value);
                                if (page >= 1 && page <= totalPages) {
                                  // 有效页面，进行跳转
                                  setCurrentPage(page);
                                } else {
                                  // 超出范围，恢复到当前页
                                  e.target.value = currentPage.toString();
                                }
                              }
                            }}
                            className="w-16 px-2 py-1 text-sm text-center border border-gray-300 rounded focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent"
                          />
                          <span className="text-sm text-gray-600">页，共 {totalPages} 页</span>
                        </div>

                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => setCurrentPage(Math.min(totalPages, currentPage + 1))}
                          disabled={currentPage === totalPages}
                        >
                          下一页
                        </Button>
                      </div>
                    )}
                  </>
                )}
              </div>
            </TabsContent>

            {/* 任务日志区域 */}
            <TabsContent value="logs" className="flex-1 flex flex-col min-h-0">
              {/* 本群任务选择：与采集中心共用任务队列，采集中心创建的任务会出现在这里 */}
              <div className="mb-2 flex flex-shrink-0 items-center gap-2 overflow-x-auto pb-1">
                <span className="flex-shrink-0 text-xs text-gray-500">本群任务</span>
                {groupTasks.length === 0 ? (
                  <span className="text-xs text-gray-400">暂无任务记录</span>
                ) : (
                  groupTasks.slice(0, 10).map((task) => {
                    const selected = currentTaskId === task.task_id;
                    return (
                      <button
                        key={task.task_id}
                        type="button"
                        onClick={() => setCurrentTaskId(task.task_id)}
                        title={task.message}
                        className={`flex-shrink-0 rounded-md border px-2 py-1 text-left text-xs transition-colors ${
                          selected
                            ? 'border-blue-400 bg-blue-50 text-blue-700'
                            : 'border-gray-200 bg-white text-gray-600 hover:bg-gray-50'
                        }`}
                      >
                        <div className="font-medium">{getTaskTypeLabel(task.type)}</div>
                        <div className="text-[10px]">
                          {getTaskStatusLabel(task.status)} · {formatDateTime(task.created_at)}
                        </div>
                      </button>
                    );
                  })
                )}
                <Button
                  variant="ghost"
                  size="sm"
                  className="ml-auto h-6 flex-shrink-0 text-xs"
                  onClick={() => void loadRecentTasks()}
                >
                  刷新
                </Button>
              </div>
              <div className="flex-1 min-h-0">
                <div className="h-full bg-gradient-to-br from-slate-50 to-gray-100 rounded-lg border border-gray-200 overflow-hidden">
                  <TaskLogViewer
                    taskId={currentTaskId}
                    onClose={() => setCurrentTaskId(null)}
                    inline={true}
                    onTaskStop={() => {
                      setTimeout(() => {
                        loadGroupStats();
                        loadTopics();
                        loadRecentTasks();
                      }, 1000);
                    }}
                  />
                </div>
              </div>
            </TabsContent>
          </Tabs>
        </div>



        {/* 右侧：采集、下载与资源管理 */}
        <div className="min-w-0 xl:sticky xl:top-0">
          <Card className="min-w-0 rounded-xl border-slate-200 shadow-sm">
            <CardContent className="min-w-0 p-3">
                {/* 模式切换 */}
                <Tabs
                  value={activeMode}
                  onValueChange={(value) => setActiveMode(value as 'crawl' | 'download' | 'resources')}
                  className="min-w-0 space-y-4"
                >
                  <TabsList className="grid h-auto w-full grid-cols-3 gap-1 p-1">
                    <TabsTrigger value="crawl" className="gap-1 px-1 text-xs">
                      <MessageSquare className="h-3.5 w-3.5" />采集
                    </TabsTrigger>
                    <TabsTrigger value="download" className="gap-1 px-1 text-xs">
                      <Download className="h-3.5 w-3.5" />下载
                    </TabsTrigger>
                    <TabsTrigger value="resources" className="gap-1 px-1 text-xs">
                      <FolderOpen className="h-3.5 w-3.5" />资源管理
                    </TabsTrigger>
                  </TabsList>

                  {/* 话题采集选项 */}
                  <TabsContent value="crawl" className="mt-4 space-y-4">
                    <div>
                      <div className="mb-3 flex items-center justify-between">
                        <h3 className="text-sm font-semibold text-slate-900">话题采集</h3>
                        <Badge variant="outline" className="text-[10px]">{hasLocalTopics ? '增量工作区' : '尚未归档'}</Badge>
                      </div>
                      <p className="mb-4 text-xs leading-5 text-slate-500">
                        {hasLocalTopics ? '从最新话题向后更新，遇到本地已有数据后停止。' : '首次使用将从最新话题持续采集，直到没有更早数据。'}
                      </p>

                      {hasLocalTopics ? (
                        <AlertDialog>
                          <AlertDialogTrigger asChild>
                            <Button className="h-10 w-full" disabled={taskActionDisabled || fetchingSingle}>
                              <RefreshCw className={`h-4 w-4 ${crawlLoading === 'latest' ? 'animate-spin' : ''}`} />
                              {crawlLoading === 'latest' ? '正在创建任务...' : '获取最新更新'}
                            </Button>
                          </AlertDialogTrigger>
                          <AlertDialogContent>
                            <AlertDialogHeader>
                              <AlertDialogTitle>确认获取最新更新</AlertDialogTitle>
                              <AlertDialogDescription>从平台最新话题开始向后采集，直到与本地数据衔接。空库状态不会使用此按钮。</AlertDialogDescription>
                            </AlertDialogHeader>
                            <AlertDialogFooter>
                              <AlertDialogCancel>取消</AlertDialogCancel>
                              <AlertDialogAction onClick={handleCrawlLatest}>开始更新</AlertDialogAction>
                            </AlertDialogFooter>
                          </AlertDialogContent>
                        </AlertDialog>
                      ) : (
                        <AlertDialog>
                          <AlertDialogTrigger asChild>
                            <Button className="h-10 w-full" disabled={taskActionDisabled || fetchingSingle}>
                              <Archive className="h-4 w-4" />首次完整归档
                            </Button>
                          </AlertDialogTrigger>
                          <AlertDialogContent>
                            <AlertDialogHeader>
                              <AlertDialogTitle>确认首次完整归档</AlertDialogTitle>
                              <AlertDialogDescription>{allCrawlDialogDescription}</AlertDialogDescription>
                            </AlertDialogHeader>
                            <AlertDialogFooter>
                              <AlertDialogCancel>取消</AlertDialogCancel>
                              <AlertDialogAction onClick={handleCrawlAll}>开始归档</AlertDialogAction>
                            </AlertDialogFooter>
                          </AlertDialogContent>
                        </AlertDialog>
                      )}

                      <AlertDialog>
                        <AlertDialogTrigger asChild>
                          <Button variant="outline" className="mt-2 h-10 w-full" disabled={!hasLocalTopics || taskActionDisabled || fetchingSingle}>
                            <Clock className="h-4 w-4" />继续采集更早历史
                          </Button>
                        </AlertDialogTrigger>
                        <AlertDialogContent>
                          <AlertDialogHeader>
                            <AlertDialogTitle>确认继续采集更早历史</AlertDialogTitle>
                            <AlertDialogDescription>{allCrawlDialogDescription}</AlertDialogDescription>
                          </AlertDialogHeader>
                          <AlertDialogFooter>
                            <AlertDialogCancel>取消</AlertDialogCancel>
                            <AlertDialogAction onClick={handleCrawlAll}>继续采集</AlertDialogAction>
                          </AlertDialogFooter>
                        </AlertDialogContent>
                      </AlertDialog>
                    </div>

                    <details className="group rounded-lg border border-slate-200 bg-slate-50/60 open:bg-white">
                      <summary className="flex cursor-pointer list-none items-center justify-between px-3 py-2.5 text-xs font-medium text-slate-700">
                        <span className="flex items-center gap-2"><ListFilter className="h-3.5 w-3.5" />更多采集方式</span>
                        <ChevronDown className="h-3.5 w-3.5 transition-transform group-open:rotate-180" />
                      </summary>
                      <div className="space-y-3 border-t border-slate-200 p-3">
                        <Button variant="outline" size="sm" className="w-full justify-start" disabled={taskActionDisabled} onClick={() => setPagedCrawlMode('historical')}>
                          <BookOpen className="h-4 w-4" />按页数采集
                        </Button>
                        <Button variant="outline" size="sm" className="w-full justify-start" disabled={taskActionDisabled} onClick={() => setLatestDialogOpen(true)}>
                          <Calendar className="h-4 w-4" />按时间范围采集
                        </Button>
                        <Button variant="outline" size="sm" className="w-full justify-start" disabled={taskActionDisabled || !hasLocalTopics} onClick={() => void handleOpenGapDialog()}>
                          <RotateCcw className="h-4 w-4" />检测并补采疑似断层
                        </Button>
                        <div className="border-t border-slate-200 pt-3">
                          <label htmlFor="single-topic-id" className="mb-1.5 block text-xs font-medium text-slate-700">采集指定话题</label>
                          <div className="flex gap-2">
                            <Input id="single-topic-id" inputMode="numeric" placeholder="话题 ID" value={singleTopicId} onChange={(event) => setSingleTopicId(event.target.value)} className="h-8 text-xs" />
                            <Button size="sm" onClick={() => void handleFetchSingleTopic()} disabled={fetchingSingle || !!crawlLoading}>{fetchingSingle ? '采集中' : '采集'}</Button>
                          </div>
                        </div>
                      </div>
                    </details>

                    <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                      <div className="flex items-center justify-between">
                        <span className="flex items-center gap-2 text-xs font-medium text-slate-700"><Settings className="h-3.5 w-3.5" />采集频率设置</span>
                        <Button variant="ghost" size="sm" className="h-6 px-2 text-xs text-blue-600" onClick={() => setCrawlSettingsOpen(true)}>配置</Button>
                      </div>
                      <p className="mt-1.5 text-xs text-slate-500">{crawlIntervalMin}–{crawlIntervalMax} 秒/请求 · 每 {crawlPagesPerBatch} 页长休眠</p>
                    </div>

                    <Dialog open={latestDialogOpen} onOpenChange={setLatestDialogOpen}>
                      <DialogContent className="sm:max-w-[480px]">
                        <DialogHeader>
                          <DialogTitle>按时间范围采集</DialogTitle>
                          <DialogDescription>选择最近一段时间，或指定自定义起止日期。</DialogDescription>
                        </DialogHeader>
                        <div className="space-y-4 py-2">
                          <div className="space-y-2">
                            <label className="text-xs font-medium text-slate-700" htmlFor="crawl-last-days">最近天数</label>
                            <div className="flex flex-wrap items-center gap-2">
                              <Input id="crawl-last-days" type="number" min={1} value={quickLastDays} onChange={(event) => setQuickLastDays(Math.max(1, Number(event.target.value) || 1))} className="h-8 w-20 text-xs" />
                              {[3, 7, 30].map((days) => <Button key={days} size="sm" variant="outline" onClick={() => setQuickLastDays(days)}>{days} 天</Button>)}
                            </div>
                          </div>
                          <div className="space-y-2">
                            <label className="text-xs font-medium text-slate-700">自定义日期范围</label>
                            <div className="flex items-center gap-2">
                              <Input aria-label="开始日期" type="date" value={rangeStartDate} onChange={(event) => setRangeStartDate(event.target.value)} className="h-8 text-xs" />
                              <span className="text-slate-400">至</span>
                              <Input aria-label="结束日期" type="date" value={rangeEndDate} onChange={(event) => setRangeEndDate(event.target.value)} className="h-8 text-xs" />
                            </div>
                          </div>
                          <p className="text-xs text-slate-500">未填写自定义日期时，将按最近 {quickLastDays} 天采集。</p>
                        </div>
                        <DialogFooter>
                          <Button variant="outline" onClick={() => setLatestDialogOpen(false)}>取消</Button>
                          <Button onClick={() => void handleCrawlRange()} disabled={taskActionDisabled}>开始采集</Button>
                        </DialogFooter>
                      </DialogContent>
                    </Dialog>
                  </TabsContent>

                      <Dialog open={gapDialogOpen} onOpenChange={setGapDialogOpen}>
                        <DialogContent className="sm:max-w-2xl">
                          <DialogHeader>
                            <DialogTitle>检测并补采疑似断层</DialogTitle>
                            <DialogDescription>仅分析本地相邻话题的时间空白，无法发现最新或最老边界之外的缺失。</DialogDescription>
                          </DialogHeader>
                          {gapCandidatesLoading ? (
                            <div className="flex items-center gap-2 py-6 text-sm text-slate-500"><Loader2 className="h-4 w-4 animate-spin" />正在分析断层...</div>
                          ) : !hasLocalTopics ? (
                            <div className="py-2 text-sm text-slate-500">请先完成首次归档，再检测内部断层。</div>
                          ) : gapCandidates.length === 0 ? (
                            <div className="space-y-2 py-2">
                              <div className="text-sm text-slate-700">暂未检测到明显断层（阈值：至少 72 小时）。</div>
                              <div className="text-xs text-slate-500">低活跃社群可能没有明显空档，可使用“按时间范围采集”手动补采。</div>
                            </div>
                          ) : (
                            <div className="max-h-80 space-y-2 overflow-y-auto pr-1">
                              {gapCandidates.map((gap) => (
                                <button
                                  key={gap.gap_index}
                                  type="button"
                                  className={`w-full rounded-lg border p-3 text-left transition-colors ${selectedGapIndex === gap.gap_index ? 'border-blue-300 bg-blue-50' : 'border-slate-200 hover:bg-slate-50'}`}
                                  onClick={() => setSelectedGapIndex(gap.gap_index)}
                                >
                                  <div className="mb-1 flex items-center justify-between gap-3">
                                    <span className="text-sm font-medium text-slate-900">疑似断层 #{gap.gap_index}</span>
                                    <Badge variant={selectedGapIndex === gap.gap_index ? 'default' : 'outline'}>跨度 {formatGapDuration(gap)}</Badge>
                                  </div>
                                  <div className="text-xs text-slate-600">建议补抓：{formatDateTime(gap.suggested_start_time)} ~ {formatDateTime(gap.suggested_end_time)}</div>
                                  <div className="mt-1 text-[11px] text-slate-500">相邻话题：{formatDateTime(gap.newer_topic_time)} / {formatDateTime(gap.older_topic_time)}</div>
                                </button>
                              ))}
                            </div>
                          )}
                          <DialogFooter>
                            <Button variant="outline" onClick={() => setGapDialogOpen(false)}>取消</Button>
                            <Button variant="outline" onClick={() => void loadGapCandidates()} disabled={gapCandidatesLoading}>重新检测</Button>
                            <Button onClick={() => void handleFillGap()} disabled={gapCandidatesLoading || gapCandidates.length === 0 || selectedGapIndex == null}>开始补采</Button>
                          </DialogFooter>
                        </DialogContent>
                      </Dialog>

                  {/* 文件下载选项 */}
                  <TabsContent value="download" className="mt-4 space-y-4">
                    <div>
                      <div className="mb-3 flex items-center justify-between">
                        <h3 className="text-sm font-semibold text-slate-900">文件下载</h3>
                        <Badge variant="outline" className="text-[10px]">按时间优先</Badge>
                      </div>
                      <div className="mb-4 grid grid-cols-2 gap-2">
                        {[
                          { label: '文件总数', value: fileStats?.download_stats.total_files ?? localFileCount },
                          { label: '已下载', value: fileStats?.download_stats.downloaded ?? 0 },
                          { label: '待下载', value: fileStats?.download_stats.pending ?? 0 },
                          { label: '失败', value: fileStats?.download_stats.failed ?? 0 },
                        ].map((item) => (
                          <div key={item.label} className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2">
                            <div className="text-[11px] text-slate-500">{item.label}</div>
                            <div className="mt-0.5 text-base font-semibold tabular-nums text-slate-900">{item.value}</div>
                          </div>
                        ))}
                      </div>
                      <Button className="h-10 w-full" disabled={taskActionDisabled} onClick={() => void handleDownloadByTime('latest')}>
                        <Download className="h-4 w-4" />更新并下载文件
                      </Button>
                      <Button variant="outline" className="mt-2 h-10 w-full" disabled={taskActionDisabled} onClick={() => void startFileTask('continue', { collectMode: 'none', statusFilter: 'pending' })}>
                        <Play className="h-4 w-4" />继续下载未完成
                      </Button>
                      <p className="mt-2 text-xs leading-5 text-slate-500">继续下载只处理本地待下载记录，不会重新拉取文件列表。</p>
                    </div>

                    <details className="group rounded-lg border border-slate-200 bg-slate-50/60 open:bg-white">
                      <summary className="flex cursor-pointer list-none items-center justify-between px-3 py-2.5 text-xs font-medium text-slate-700">
                        <span className="flex items-center gap-2"><ListFilter className="h-3.5 w-3.5" />更多下载方式</span>
                        <ChevronDown className="h-3.5 w-3.5 transition-transform group-open:rotate-180" />
                      </summary>
                      <div className="space-y-3 border-t border-slate-200 p-3">
                        <Button variant="outline" size="sm" className="w-full justify-start" disabled={taskActionDisabled} onClick={() => setDownloadTimeDialogOpen(true)}>
                          <Calendar className="h-4 w-4" />按时间范围下载
                        </Button>
                        <Button variant="outline" size="sm" className="w-full justify-start" disabled={taskActionDisabled} onClick={() => void startFileTask('download-count', { collectMode: 'none', statusFilter: 'pending', sortBy: 'download_count' })}>
                          <TrendingUp className="h-4 w-4" />按下载量排序下载
                        </Button>
                        <div className="space-y-2 border-y border-slate-200 py-3">
                          <div className="text-xs font-medium text-slate-700">更新文件列表</div>
                          <div className="grid grid-cols-2 gap-2">
                            <Button variant="outline" size="sm" disabled={taskActionDisabled} onClick={() => void handleCollectFiles('latest')}>更新最新</Button>
                            <Button variant="outline" size="sm" disabled={taskActionDisabled} onClick={() => void handleCollectFiles('incremental')}>增量更新</Button>
                          </div>
                        </div>
                        <Button variant="outline" size="sm" className="w-full justify-start" disabled={taskActionDisabled} onClick={() => void startFileTask('retry', { collectMode: 'none', statusFilter: 'failed' })}>
                          <RotateCcw className="h-4 w-4" />重试失败文件
                        </Button>
                        <div className="border-t border-slate-200 pt-3">
                          <label htmlFor="single-file-ids" className="mb-1.5 block text-xs font-medium text-slate-700">下载指定文件</label>
                          <textarea id="single-file-ids" value={singleFileIds} onChange={(event) => setSingleFileIds(event.target.value)} placeholder="文件 ID，多个用逗号或换行分隔" rows={2} className="w-full resize-y rounded-md border border-input bg-background px-2.5 py-2 text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring" />
                          <Button size="sm" className="mt-2 w-full" disabled={taskActionDisabled} onClick={() => void handleDownloadSpecificFiles()}>下载指定文件</Button>
                        </div>
                      </div>
                    </details>

                    <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                      <div className="flex items-center justify-between">
                        <span className="flex items-center gap-2 text-xs font-medium text-slate-700"><Settings className="h-3.5 w-3.5" />下载频率设置</span>
                        <Button variant="ghost" size="sm" className="h-6 px-2 text-xs text-blue-600" onClick={() => setShowSettingsDialog(true)}>配置</Button>
                      </div>
                      <p className="mt-1.5 text-xs text-slate-500">{downloadIntervalMin}–{downloadIntervalMax} 秒/文件 · 每 {filesPerBatch} 个文件长休眠</p>
                    </div>

                    <Dialog open={downloadTimeDialogOpen} onOpenChange={setDownloadTimeDialogOpen}>
                      <DialogContent className="sm:max-w-[480px]">
                        <DialogHeader>
                          <DialogTitle>按时间范围下载</DialogTitle>
                          <DialogDescription>先收集时间范围内的文件记录，再按时间从新到旧下载。</DialogDescription>
                        </DialogHeader>
                        <div className="space-y-4 py-2">
                          <div className="space-y-2">
                            <label className="text-xs font-medium text-slate-700" htmlFor="download-last-days">最近天数</label>
                            <div className="flex flex-wrap items-center gap-2">
                              <Input id="download-last-days" type="number" min={1} value={quickLastDays} onChange={(event) => setQuickLastDays(Math.max(1, Number(event.target.value) || 1))} className="h-8 w-20 text-xs" />
                              {[3, 7, 30].map((days) => <Button key={days} size="sm" variant="outline" onClick={() => setQuickLastDays(days)}>{days} 天</Button>)}
                            </div>
                          </div>
                          <div className="space-y-2">
                            <label className="text-xs font-medium text-slate-700">自定义日期范围</label>
                            <div className="flex items-center gap-2">
                              <Input aria-label="下载开始日期" type="date" value={rangeStartDate} onChange={(event) => setRangeStartDate(event.target.value)} className="h-8 text-xs" />
                              <span className="text-slate-400">至</span>
                              <Input aria-label="下载结束日期" type="date" value={rangeEndDate} onChange={(event) => setRangeEndDate(event.target.value)} className="h-8 text-xs" />
                            </div>
                          </div>
                        </div>
                        <DialogFooter>
                          <Button variant="outline" onClick={() => setDownloadTimeDialogOpen(false)}>取消</Button>
                          <Button onClick={() => void handleDownloadByTime('range')} disabled={taskActionDisabled}>开始下载</Button>
                        </DialogFooter>
                      </DialogContent>
                    </Dialog>
                  </TabsContent>

                  <TabsContent value="resources" className="mt-4 space-y-4">
                    <section>
                      <div className="mb-3 flex items-center justify-between">
                        <h3 className="text-sm font-semibold text-slate-900">图片管理</h3>
                        <Badge variant="outline" className="text-[10px]">本地资源</Badge>
                      </div>
                      <div className="mb-3 grid grid-cols-2 gap-2">
                        <div className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2">
                          <div className="text-[11px] text-slate-500">网络缓存</div>
                          <div className="mt-0.5 text-base font-semibold tabular-nums text-slate-900">
                            {imageCacheFiles} 张 / {imageCacheSizeMb} MB
                          </div>
                          <div className="mt-0.5 text-[10px] leading-4 text-slate-400">仅加速，不计入入库</div>
                        </div>
                        <div className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2">
                          <div className="text-[11px] text-slate-500">已入库</div>
                          <div className="mt-0.5 text-base font-semibold tabular-nums text-slate-900">
                            {imageBlobStored} 张
                          </div>
                          <div className="mt-0.5 text-[10px] leading-4 text-slate-400">共 {imageBlobTotal} 张，其余为链接</div>
                        </div>
                      </div>
                      <div className="space-y-2">
                        <Button variant="outline" size="sm" className="w-full justify-start" disabled={taskActionDisabled || resourceActionDisabled} onClick={() => void handleBackfillBlobs()}>
                          <Database className="h-4 w-4" />立即补入库
                        </Button>
                        <Button variant="outline" size="sm" className="w-full justify-start" disabled={taskActionDisabled || resourceActionDisabled} onClick={() => void handleRetrySkippedBlobs()}>
                          <RotateCcw className="h-4 w-4" />重试跳过图片
                        </Button>
                        <Button variant="outline" size="sm" className="w-full justify-start" disabled={taskActionDisabled || resourceActionDisabled} onClick={() => void handleRepairPlaceholders()}>
                          <FileImage className="h-4 w-4" />修复异常图片
                        </Button>
                        <AlertDialog>
                          <AlertDialogTrigger asChild>
                            <Button variant="outline" size="sm" className="w-full justify-start" disabled={taskActionDisabled || resourceActionDisabled}>
                              <Trash2 className="h-4 w-4" />清理图片缓存
                            </Button>
                          </AlertDialogTrigger>
                          <AlertDialogContent>
                            <AlertDialogHeader>
                              <AlertDialogTitle>清理当前群组的图片缓存？</AlertDialogTitle>
                              <AlertDialogDescription>
                                只删除该群的图片文件缓存（浏览加速用），数据库里的话题与已入库图片不受影响：已入库的图仍直接读本地，未入库的图下次浏览会重新下载。缓存随时可以重建，不影响其他群组。
                              </AlertDialogDescription>
                            </AlertDialogHeader>
                            <AlertDialogFooter>
                              <AlertDialogCancel>取消</AlertDialogCancel>
                              <AlertDialogAction onClick={() => void clearImageCache()}>确认清理</AlertDialogAction>
                            </AlertDialogFooter>
                          </AlertDialogContent>
                        </AlertDialog>
                      </div>
                    </section>

                    <section className="border-t border-slate-200 pt-4">
                      <h3 className="mb-3 text-sm font-semibold text-slate-900">文件管理</h3>
                      <div className="space-y-2">
                        <Button variant="outline" size="sm" className="w-full justify-start" onClick={() => void handleOpenDownloadFolder()}>
                          <FolderOpen className="h-4 w-4" />打开下载目录
                        </Button>
                        <AlertDialog>
                          <AlertDialogTrigger asChild>
                            <Button variant="outline" size="sm" className="w-full justify-start border-red-200 text-red-600 hover:bg-red-50 hover:text-red-700" disabled={taskActionDisabled || !!fileLoading}>
                              <Trash2 className="h-4 w-4" />重置文件数据库
                            </Button>
                          </AlertDialogTrigger>
                          <AlertDialogContent>
                            <AlertDialogHeader>
                              <AlertDialogTitle>重置当前群组的文件数据库？</AlertDialogTitle>
                              <AlertDialogDescription>
                                将删除该群的文件索引与下载状态，并清空该群的图片文件缓存（其他群组不受影响）；已下载到磁盘的文件会保留，但下次需要重新索引。此操作不可撤销，运行中的任务会阻止重置。
                              </AlertDialogDescription>
                            </AlertDialogHeader>
                            <AlertDialogFooter>
                              <AlertDialogCancel>取消</AlertDialogCancel>
                              <AlertDialogAction className="bg-red-600 hover:bg-red-700" onClick={() => void handleClearFileDatabase()}>确认重置</AlertDialogAction>
                            </AlertDialogFooter>
                          </AlertDialogContent>
                        </AlertDialog>
                      </div>
                    </section>

                    <section className="rounded-lg border border-red-200 bg-red-50/50 p-3">
                      <h3 className="text-sm font-semibold text-red-900">数据管理</h3>
                      <p className="mt-1 text-xs leading-5 text-red-700/80">
                        重置话题库会删除整个话题数据库——包括已入库的图片 BLOB（本地图片一并消失，需重新采集或补入库），
                        并清空该群图片缓存；已下载到磁盘的文件不受影响。
                      </p>
                      <AlertDialog>
                        <AlertDialogTrigger asChild>
                          <Button variant="outline" size="sm" className="mt-3 w-full border-red-200 bg-white text-red-600 hover:bg-red-50 hover:text-red-700" disabled={taskActionDisabled}>
                            <Trash2 className="h-4 w-4" />重置话题数据库
                          </Button>
                        </AlertDialogTrigger>
                        <AlertDialogContent>
                          <AlertDialogHeader>
                            <AlertDialogTitle>重置当前群组的话题数据库？</AlertDialogTitle>
                            <AlertDialogDescription>
                                将删除该群的话题数据库：话题、评论、标签、本地收藏，以及已入库的图片 BLOB（本地图片全部消失，需重新采集或补入库）；同时清空该群的图片文件缓存。已下载到磁盘的文件不受影响。此操作不可撤销，不影响其他群组，运行中的任务会阻止重置。
                              </AlertDialogDescription>
                            </AlertDialogHeader>
                            <AlertDialogFooter>
                              <AlertDialogCancel>取消</AlertDialogCancel>
                              <AlertDialogAction className="bg-red-600 hover:bg-red-700" onClick={() => void handleDeleteTopics()}>确认重置</AlertDialogAction>
                            </AlertDialogFooter>
                          </AlertDialogContent>
                        </AlertDialog>
                    </section>
                    <Button variant="ghost" size="sm" className="w-full text-xs text-slate-500" onClick={() => void loadCacheInfo()}>
                      <RefreshCw className="h-3.5 w-3.5" />刷新资源统计
                    </Button>
                  </TabsContent>
                </Tabs>

                {/* 任务状态显示 */}
                {hasActiveGroupTask && (
                  <div className="mt-4 rounded-lg border border-blue-200 bg-blue-50 p-3 text-xs text-blue-800">
                    当前群组已有运行中的任务，完成后可继续创建新任务。可在中间“任务日志”中查看进度。
                  </div>
                )}
                {(crawlLoading || fileLoading) && (
                  <div className="mt-4 p-3 bg-blue-50 border border-blue-200 rounded-lg">
                    <div className="flex items-center gap-2 mb-1">
                      <div className="animate-spin rounded-full h-3 w-3 border-2 border-blue-600 border-t-transparent"></div>
                      <span className="text-xs font-medium text-blue-900">任务执行中</span>
                    </div>
                    <p className="text-xs text-blue-600">
                      {crawlLoading === 'all' && (hasLocalTopics ? '正在继续向历史爬取...' : '正在全量爬取所有数据...')}
                      {crawlLoading === 'latest' && '正在获取最新记录...'}
                      {crawlLoading === 'range' && '正在按时间区间采集...'}
                      {crawlLoading === 'gap' && '正在补全断层区间...'}
                      {fileLoading === 'download-time' && '正在按时间顺序下载文件...'}
                      {fileLoading === 'download-count' && '正在按下载次数下载文件...'}
                      {fileLoading === 'clear' && '正在重置文件数据库...'}
                      {fileLoading === 'continue' && '正在继续下载本地待下载文件...'}
                      {fileLoading === 'retry' && '正在重试失败文件...'}
                      {fileLoading === 'download-specific' && '正在下载指定文件...'}
                      {fileLoading === 'collect' && '正在更新文件列表...'}
                    </p>
                  </div>
                )}
              </CardContent>
          </Card>
        </div>
      </div>

      {/* 下载设置对话框 */}
      <DownloadSettingsDialog
        open={showSettingsDialog}
        onOpenChange={setShowSettingsDialog}
        downloadInterval={downloadInterval}
        longSleepInterval={longSleepInterval}
        filesPerBatch={filesPerBatch}
        onSettingsChange={handleSettingsChange}
      />

      <CrawlSettingsDialog
        open={crawlSettingsOpen}
        onOpenChange={setCrawlSettingsOpen}
        crawlInterval={crawlInterval}
        longSleepInterval={crawlLongSleepInterval}
        pagesPerBatch={crawlPagesPerBatch}
        onSettingsChange={handleCrawlSettingsChange}
      />

      <Dialog open={pagedCrawlMode !== null} onOpenChange={(open) => !open && setPagedCrawlMode(null)}>
        <DialogContent className="sm:max-w-[420px]">
          <DialogHeader>
            <DialogTitle>{pagedCrawlMode === 'historical' ? '历史采集' : '增量采集'}</DialogTitle>
            <DialogDescription>
              {pagedCrawlMode === 'historical'
                ? '从当前历史衔接点继续向更早话题采集。'
                : '从当前衔接点继续采集更新话题。'}
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-4 py-2 sm:grid-cols-2">
            <div className="space-y-2">
              <label className="text-xs font-medium text-gray-700" htmlFor="detail-paged-pages">采集页数</label>
              <Input
                id="detail-paged-pages"
                type="number"
                min={1}
                max={1000}
                value={pagedPages}
                onChange={(e) => setPagedPages(Number(e.target.value) || 10)}
                className="h-8 text-xs"
              />
              <p className="text-[11px] text-slate-500">本次往更早（历史）或更新（增量）翻多少页；页数越多耗时越久，中途可随时停止。</p>
            </div>
            <div className="space-y-2">
              <label className="text-xs font-medium text-gray-700" htmlFor="detail-paged-per-page">每页数量</label>
              <Input
                id="detail-paged-per-page"
                type="number"
                min={1}
                max={100}
                value={pagedPerPage}
                onChange={(e) => setPagedPerPage(Number(e.target.value) || 20)}
                className="h-8 text-xs"
              />
              <p className="text-[11px] text-slate-500">每页向平台要多少条话题；调大能减少翻页次数，但单次响应更慢，平台更容易判为异常。</p>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPagedCrawlMode(null)}>取消</Button>
            <Button onClick={() => void handlePagedCrawl()} disabled={taskActionDisabled}>
              {crawlLoading ? '创建任务中...' : '创建任务'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={scheduleDialogOpen} onOpenChange={setScheduleDialogOpen}>
        <DialogContent className="max-h-[85vh] w-[95vw] max-w-3xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>定时采集 + 下载</DialogTitle>
            <DialogDescription>在每天的多个时间段内按随机间隔自动采集并下载数据。</DialogDescription>
          </DialogHeader>
          <SchedulePanel embedded />
        </DialogContent>
      </Dialog>

      {/* 跳转到专栏页时的全屏加载遮罩，立即给用户反馈，避免"点击无反应"的错觉 */}
      {navigatingToColumns && (
        <div
          role="status"
          aria-live="polite"
          className="fixed inset-0 z-50 flex items-center justify-center bg-background/70 backdrop-blur-sm"
        >
          <div className="flex flex-col items-center gap-3 px-6 py-5 rounded-xl border border-border bg-card shadow-lg">
            <Loader2 className="h-8 w-8 animate-spin text-primary" />
            <div className="text-sm font-medium text-foreground">
              正在打开「{columnsTitle || '专栏'}」
            </div>
            <div className="text-xs text-muted-foreground">加载专栏数据中…</div>
          </div>
        </div>
      )}

      </div>
    </ProductShell>
  );
}
