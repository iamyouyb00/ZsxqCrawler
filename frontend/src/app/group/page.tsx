'use client';

import Link from 'next/link';
import React from 'react';
import { useSearchParams, useRouter } from 'next/navigation';
import { useState, useEffect, useRef, memo, useCallback, useMemo } from 'react';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Input } from '@/components/ui/input';
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger } from '@/components/ui/alert-dialog';
import { ArrowLeft, MessageSquare, Clock, Search, Download, BarChart3, X, FileText, RefreshCw, Heart, MessageCircle, TrendingUp, Calendar, Trash2, Settings, Edit, File, FileImage, FileVideo, FileAudio, Archive, ExternalLink, RotateCcw, BookOpen, Loader2, Printer, Star } from 'lucide-react';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { apiClient, Group, GroupStats, Topic, FileStatus, Account, AccountSelf, GapCandidate, Task } from '@/lib/api';
import { getTaskStatusLabel, getTaskTypeLabel } from '@/lib/task-utils';
import { toast } from 'sonner';
import SafeImage from '@/components/SafeImage';
import TaskLogViewer from '@/components/TaskLogViewer';
import { ScrollArea } from '@/components/ui/scroll-area';
import { createSafeHtml, createSafeHtmlWithHighlight, extractPlainText } from '@/lib/zsxq-content-renderer';
import DownloadSettingsDialog from '@/components/DownloadSettingsDialog';
import SchedulePanel from '@/components/SchedulePanel';
import CrawlSettingsDialog from '@/components/CrawlSettingsDialog';
import SystemSettingsDialog from '@/components/SystemSettingsDialog';
import ImageGallery from '@/components/ImageGallery';
import ModeTip from '@/components/ModeTip';
import GroupOverviewTab from '@/components/group-detail/GroupOverviewTab';
import GroupFilesTab from '@/components/group-detail/GroupFilesTab';
import GroupSettingsTab from '@/components/group-detail/GroupSettingsTab';
import GroupStatsTab from '@/components/group-detail/GroupStatsTab';

// 话题详情缓存，避免重复请求
const topicDetailCache: Map<string, any> = new Map();

interface TopicTag {
  tag_id: number;
  tag_name: string;
  topic_count: number;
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
  const [activeMode, setActiveMode] = useState<'crawl' | 'download'>('crawl');
  const [activeTab, setActiveTab] = useState('topics');
  const [scheduleDialogOpen, setScheduleDialogOpen] = useState(false);
  const [retryCount, setRetryCount] = useState(0);
  const [isRetrying, setIsRetrying] = useState(false);
  const [selectedCrawlOption, setSelectedCrawlOption] = useState<'latest' | 'all' | 'range' | 'gap' | null>('all');
  const [selectedDownloadOption, setSelectedDownloadOption] = useState<'time' | 'count' | null>('time');
  // 注意：topic_id 可能超过 JS 安全整数范围，这里统一按字符串处理 ID
  const [expandedComments, setExpandedComments] = useState<Set<string>>(new Set());
  const [expandedContent, setExpandedContent] = useState<Set<string>>(new Set());
  const [groupInfo, setGroupInfo] = useState<any>(null);
  const [localFileCount, setLocalFileCount] = useState<number>(0);
  const [tags, setTags] = useState<any[]>([]);
  const [selectedTag, setSelectedTag] = useState<number | null>(null);
  // 本地收藏（仅保存在本地数据库，与知识星球平台的“收藏”无关）
  const [localFavoriteFilter, setLocalFavoriteFilter] = useState(false);
  const [localFavoriteCount, setLocalFavoriteCount] = useState(0);
  const [favoritePending, setFavoritePending] = useState<Set<string>>(new Set());
  const [selectedTopics, setSelectedTopics] = useState<Set<string>>(new Set());
  const [printDialogOpen, setPrintDialogOpen] = useState(false);
  const [pdfMode, setPdfMode] = useState<'selected' | 'first' | 'all'>('selected');
  const [pdfFirstCount, setPdfFirstCount] = useState(20);
  const [pdfIncludeComments, setPdfIncludeComments] = useState(true);
  const [pdfExporting, setPdfExporting] = useState(false);
  const [tagsLoading, setTagsLoading] = useState(false);
  const [fetchingComments, setFetchingComments] = useState<Set<string>>(new Set());
  const [refreshingTopics, setRefreshingTopics] = useState<Set<string>>(new Set());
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
  const [loadingAccountSelf, setLoadingAccountSelf] = useState<boolean>(false);
  const [refreshingAccountSelf, setRefreshingAccountSelf] = useState<boolean>(false);

  // 专栏相关
  const [hasColumns, setHasColumns] = useState<boolean>(false);
  const [columnsTitle, setColumnsTitle] = useState<string | null>(null);
  // 跳转到专栏页时的过渡状态：用于在点击瞬间显示全屏加载遮罩，
  // 避免 Next.js 路由 chunk 加载或专栏页接口请求期间出现"点击无反应"。
  const [navigatingToColumns, setNavigatingToColumns] = useState<boolean>(false);






  // 话题详情缓存：key 使用字符串形式的 topic_id，避免大整数精度问题
  const [topicDetails, setTopicDetails] = useState<Map<string, any>>(new Map());
  const inFlightRef = useRef<Map<string, Promise<any>>>(new Map());
  const scrollAreaRef = useRef<HTMLDivElement>(null);

  const handleSelectTag = useCallback((tagId: number) => {
    // 标签筛选与“只看本地收藏”互斥，避免筛选条件互相覆盖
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

  // 下载间隔控制配置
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
  const allCrawlLabel = hasLocalTopics ? '继续爬取' : '全量爬取';
  const allCrawlDialogTitle = hasLocalTopics ? '确认继续爬取' : '确认全量爬取';
  const allCrawlDialogDescription = hasLocalTopics
    ? '当前群组已有本地话题数据，将从数据库中最老话题时间继续向更早历史爬取，直到没有更多数据。'
    : '当前群组暂无本地话题数据，将从最新话题开始持续向历史爬取，直到没有更多数据。首次采集推荐使用此模式。';

  // 单个话题采集状态
  const [singleTopicId, setSingleTopicId] = useState<string>('');
  const [fetchingSingle, setFetchingSingle] = useState<boolean>(false);

  useEffect(() => {
    setSelectedTopics(new Set());
    setCurrentTaskId(null);
    loadGroupDetail();
    loadGroupStats();
    loadTopics();
    loadRecentTasks();
    loadGroupInfo();
    loadLocalFileCount();
    loadTags();
    loadLocalFavoriteCount();
    loadCacheInfo();
    loadGroupAccount();
    loadGroupAccountSelf();
    loadColumnsSummary();
  }, [groupId]);

  useEffect(() => {
    loadTopics();
  }, [currentPage, searchTerm, selectedTag, localFavoriteFilter]);

  // 批量预取当前页话题详情，带去重
  useEffect(() => {
    if (!topics || topics.length === 0) return;
    topics.forEach((t: any) => {
      // 直接使用后端返回的 topic_id 字符串，避免 Number 精度丢失
      const tid = String((t as any)?.topic_id || '');
      if (!tid) return;
      if (topicDetails.has(tid)) return;
      const key = `${groupId}-${tid}`;
      if (inFlightRef.current.get(key)) return;

      const p = apiClient.getTopicDetail(tid, groupId)
        .then((detail) => {
          setTopicDetails(prev => {
            const next = new Map(prev);
            next.set(tid, detail);
            return next;
          });
        })
        .catch((err) => {
          console.error('预取话题详情失败:', err);
        })
        .finally(() => {
          inFlightRef.current.delete(key);
        });

      inFlightRef.current.set(key, p);
    });
  }, [topics, groupId]);





  const loadGroupDetail = async (currentRetryCount = 0) => {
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

      // 获取群组列表，然后找到对应的群组
      const data = await apiClient.getGroups();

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
      } else {
        setError('未找到指定的群组');
        setIsRetrying(false);
        setLoading(false);
      }
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : '加载群组详情失败';

      // 如果是API保护机制导致的错误，持续重试
      if (errorMessage.includes('未知错误') || errorMessage.includes('空数据') || errorMessage.includes('反爬虫')) {
        const nextRetryCount = currentRetryCount + 1;
        const delay = Math.min(1000 + (nextRetryCount * 500), 5000); // 递增延迟，最大5秒



        setTimeout(() => {
          loadGroupDetail(nextRetryCount);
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
      const stats = await apiClient.getGroupStats(groupId);
      setGroupStats(stats);
    } catch (err) {
      console.error('加载群组统计失败:', err);
    }
  };

  const loadTopics = async (currentRetryCount = 0) => {
    try {
      if (currentRetryCount === 0) {
        setTopicsLoading(true);
      }

      let data;
      if (localFavoriteFilter) {
        // 只看本地收藏（仅本地数据库，与知识星球平台收藏无关）
        data = await apiClient.getLocalFavoriteTopics(groupId, currentPage, 20);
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

      setTopics(data.data);
      setTotalPages(data.pagination.pages);
      setTopicsLoading(false);

    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : '加载话题列表失败';

      // 如果是API保护机制导致的错误，自动重试
      if (errorMessage.includes('未知错误') || errorMessage.includes('空数据') || errorMessage.includes('反爬虫')) {
        const nextRetryCount = currentRetryCount + 1;
        const delay = Math.min(1000 + (nextRetryCount * 300), 3000); // 递增延迟，最大3秒



        setTimeout(() => {
          loadTopics(nextRetryCount);
        }, delay);
        return;
      }

      console.error('加载话题列表失败:', err);
      setTopicsLoading(false);
    }
  };

  // 本地收藏数量（仅本地数据库，与知识星球平台收藏无关）
  const loadLocalFavoriteCount = async () => {
    try {
      const count = await apiClient.getLocalFavoriteCount(groupId);
      setLocalFavoriteCount(count);
    } catch (err) {
      console.error('加载本地收藏数量失败:', err);
    }
  };

  const toggleLocalFavoriteFilter = () => {
    // 与标签筛选互斥
    if (!localFavoriteFilter) {
      setSelectedTag(null);
    }
    setLocalFavoriteFilter(!localFavoriteFilter);
    setCurrentPage(1);
  };

  const toggleLocalFavorite = async (topicId: number | string) => {
    const id = String(topicId);
    if (favoritePending.has(id)) return;

    const currentTopic = topics.find((t: any) => String(t.topic_id) === id);
    const wasFavorite = Boolean(currentTopic?.is_local_favorite);

    setFavoritePending((prev) => new Set(prev).add(id));
    try {
      const result = wasFavorite
        ? await apiClient.removeLocalFavorite(groupId, id)
        : await apiClient.addLocalFavorite(groupId, id);

      const nextCount = typeof result?.favorites_count === 'number'
        ? result.favorites_count
        : (wasFavorite ? Math.max(0, localFavoriteCount - 1) : localFavoriteCount + 1);
      setLocalFavoriteCount(nextCount);
      if (localFavoriteFilter) {
        setTotalPages(Math.max(1, Math.ceil(nextCount / 20)));
      }

      setTopics((prev) => {
        const nextList = prev
          .map((t: any) => (String(t.topic_id) === id ? { ...t, is_local_favorite: !wasFavorite } : t));
        // 在“只看本地收藏”视图里取消收藏，直接从列表移除
        return localFavoriteFilter && wasFavorite
          ? nextList.filter((t: any) => String(t.topic_id) !== id)
          : nextList;
      });

      toast.success(wasFavorite ? '已取消本地收藏' : '已加入本地收藏（仅保存在本地数据库）');
    } catch (err: any) {
      toast.error(err?.message || (wasFavorite ? '取消本地收藏失败' : '加入本地收藏失败'));
      console.error('切换本地收藏失败:', err);
    } finally {
      setFavoritePending((prev) => {
        const nextSet = new Set(prev);
        nextSet.delete(id);
        return nextSet;
      });
    }
  };

  const loadRecentTasks = async () => {
    try {
      const tasks = await apiClient.getTasks();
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
      console.error('加载任务列表失败:', err);
    }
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
    void loadRecentTasks();
    const timer = setInterval(() => { void loadRecentTasks(); }, 5000);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab, groupId]);

  const loadGroupInfo = async () => {
    try {
      const info = await apiClient.getGroupInfo(groupId);
      setGroupInfo(info);
    } catch (error) {
      console.error('加载群组信息失败:', error);
    }
  };

  const loadLocalFileCount = async () => {
    try {
      const stats = await apiClient.getFileStats(groupId);
      // 使用特定群组的文件统计数据
      setLocalFileCount(stats.download_stats.total_files || 0);
    } catch (error) {
      console.error('加载本地文件数量失败:', error);
      // 如果API调用失败，设置为0
      setLocalFileCount(0);
    }
  };

  const loadTags = async () => {
    setTagsLoading(true);
    try {
      const data = await apiClient.getGroupTags(groupId);
      setTags(data.tags || []);
    } catch (error) {
      console.error('Failed to load tags:', error);
    } finally {
      setTagsLoading(false);
    }
  };

  // 加载群组当前自动匹配到的账号
  const loadGroupAccount = async () => {
    try {
      const res = await apiClient.getGroupAccount(groupId);
      const acc = (res as any)?.account || null;
      setGroupAccount(acc);
    } catch (err) {
      console.error('加载群组账号失败:', err);
    }
  };

  // 加载群组所属账号的自我信息（持久化）
  const loadGroupAccountSelf = async () => {
    try {
      setLoadingAccountSelf(true);
      const res = await apiClient.getGroupAccountSelf(groupId);
      setAccountSelf((res as any)?.self || null);
    } catch (err) {
      console.error('加载账号用户信息失败:', err);
    } finally {
      setLoadingAccountSelf(false);
    }
  };

  // 刷新群组所属账号的自我信息（强制抓取）
  const refreshGroupAccountSelf = async () => {
    try {
      setRefreshingAccountSelf(true);
      const res = await apiClient.refreshGroupAccountSelf(groupId);
      setAccountSelf((res as any)?.self || null);
      toast.success('已刷新账号用户信息');
    } catch (err) {
      toast.error('刷新账号信息失败');
      console.error('刷新账号用户信息失败:', err);
    } finally {
      setRefreshingAccountSelf(false);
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
      toast.error('请先选择要打印的话题');
      return;
    }
    if (pdfMode === 'first' && (!Number.isInteger(pdfFirstCount) || pdfFirstCount < 1 || pdfFirstCount > 5000)) {
      toast.error('打印数量需在 1 到 5000 之间');
      return;
    }

    const payload = {
      // 后端字段为字符串；社群 ID 超过 JS 安全整数范围，避免精度问题也统一按字符串传
      group_id: String(groupId),
      mode: pdfMode,
      topic_ids: pdfMode === 'selected' ? topicIds : undefined,
      count: pdfMode === 'first' ? pdfFirstCount : undefined,
      search: searchTerm.trim() || undefined,
      tag_id: selectedTag ?? undefined,
      include_comments: pdfIncludeComments,
    };
    const rangeLabel = pdfMode === 'selected'
      ? `已选 ${topicIds.length} 个话题`
      : pdfMode === 'first'
        ? `最新 ${pdfFirstCount} 个话题`
        : '全部话题';
    const useBackgroundTask = pdfMode === 'all'
      || (pdfMode === 'first' && pdfFirstCount > 100)
      || (pdfMode === 'selected' && topicIds.length > 100);

    setPdfExporting(true);
    try {
      if (useBackgroundTask) {
        const created = await apiClient.createTopicsPdfTask(payload);
        setPrintDialogOpen(false);
        toast.success(`PDF 导出任务已创建：${rangeLabel}，完成后会自动下载`);

        const loadingToast = toast.loading(`正在后台生成 PDF（任务 ${created.task_id}）`);
        let attempts = 0;
        const pollTask = async () => {
          attempts += 1;
          try {
            const task = await apiClient.getTask(created.task_id);
            if (task.status === 'completed') {
              toast.dismiss(loadingToast);
              const link = document.createElement('a');
              link.href = apiClient.getTopicsPdfDownloadUrl(created.task_id);
              document.body.appendChild(link);
              link.click();
              link.remove();
              toast.success(`PDF 已生成：${rangeLabel}`);
              return;
            }
            if (task.status === 'failed' || task.status === 'cancelled') {
              toast.dismiss(loadingToast);
              toast.error(`生成 PDF 失败: ${task.message || '任务失败或已取消'}`);
              return;
            }
          } catch {
            // 轮询期间网络短暂异常不中断任务。
          }
          if (attempts >= 3600) {
            toast.dismiss(loadingToast);
            toast.error('PDF 生成时间过长，请稍后在任务日志中查看结果');
            return;
          }
          setTimeout(() => void pollTask(), 1000);
        };
        setTimeout(() => void pollTask(), 1000);
      } else {
        const blob = await apiClient.exportTopicsPdf(payload);
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = `zsxq_topics_${groupId}_${new Date().toISOString().replace(/[:.]/g, '-')}.pdf`;
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(url);
        toast.success(`已生成 PDF：${rangeLabel}`);
        setPrintDialogOpen(false);
      }
    } catch (error) {
      toast.error(`生成 PDF 失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setPdfExporting(false);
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
    setSelectedCrawlOption('gap');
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
    if (!singleTopicId || isNaN(parseInt(singleTopicId))) {
      toast.error('请输入有效的话题ID');
      return;
    }
    setFetchingSingle(true);
    try {
      const tid = parseInt(singleTopicId);
      const res = await apiClient.fetchSingleTopic(groupId, tid);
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
  const handleCollectFiles = async () => {
    try {
      setFileLoading('collect');
      const response = await apiClient.collectFiles(groupId);
      toast.success(`文件收集任务已创建: ${(response as any).task_id}`);
      // 设置当前任务ID以显示日志
      setCurrentTaskId((response as any).task_id);
      // 自动切换到日志标签页
      setActiveTab('logs');
    } catch (error) {
      toast.error(`文件收集失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setFileLoading(null);
    }
  };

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

  const handleDownloadByCount = async () => {
    try {
      setFileLoading('download-count');
      const response = await apiClient.downloadFiles(
        groupId,
        undefined,
        'download_count',
        downloadInterval,
        longSleepInterval,
        filesPerBatch,
        useRandomInterval ? downloadIntervalMin : undefined,
        useRandomInterval ? downloadIntervalMax : undefined,
        useRandomInterval ? longSleepIntervalMin : undefined,
        useRandomInterval ? longSleepIntervalMax : undefined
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

  const handleClearFileDatabase = async () => {
    try {
      setFileLoading('clear');
      const response = await apiClient.clearFileDatabase(groupId);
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
      setSelectedCrawlOption('all');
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

  // 删除单个话题（改用自定义弹窗，保留方法以兼容可能的调用）
  const handleDeleteSingleTopic = async (topicId: number | string) => {
    await deleteSingleTopicConfirmed(topicId);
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
    try {
      const info = await apiClient.getImageCacheInfo(groupId.toString());
      setCacheInfo(info);
    } catch (error) {
      console.error('加载缓存信息失败:', error);
    }
    try {
      const stats = await apiClient.getImageBlobStats(groupId.toString());
      setBlobStats(stats);
    } catch (error) {
      console.error('加载图片入库统计失败:', error);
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

  const handleCleanPlaceholders = async () => {
    try {
      const result = await apiClient.cleanPlaceholderBlobs(groupId.toString());
      toast.success(`已清理 ${result.total} 张占位图，等待重新采集真图`);
      setTimeout(() => void loadCacheInfo(), 1000);
    } catch (error: any) {
      toast.error(error?.message || '清理占位图失败');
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
    try {
      const summary = await apiClient.getGroupColumnsSummary(groupId);
      setHasColumns(summary.has_columns);
      setColumnsTitle(summary.title);
    } catch (error) {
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
      const response = await fetch(`/api/topics/${id}/${groupId}/fetch-comments`, {
        method: 'POST',
      });

      if (response.ok) {
        const result = await response.json();
        toast.success(result.message);

        // 重新加载话题数据以显示新评论
        if (result.comments_fetched > 0) {
          await loadTopics();
        }
      } else {
        const error = await response.json();
        toast.error(error.detail || '获取评论失败');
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
  const getFileStatus = useCallback(async (fileId: number, fileName?: string, fileSize?: number) => {
    const getLocalStatus = async (): Promise<FileStatus | null> => {
      if (!fileName || fileSize === undefined) {
        return null;
      }

      const localStatus = await apiClient.checkLocalFileStatus(groupId, fileName, fileSize) as any;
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
      const status = await apiClient.getFileStatus(groupId, fileId) as FileStatus;

      if (status.download_status === 'not_collected') {
        try {
          const localStatus = await getLocalStatus();
          if (localStatus) {
            setFileStatuses(prev => new Map(prev).set(fileId, localStatus));
            return localStatus;
          }
        } catch (localError) {
          console.error('检查本地文件失败:', localError);
        }
      }

      setFileStatuses(prev => new Map(prev).set(fileId, status));
      return status;
    } catch (error) {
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

  // 下载单个文件
  const downloadSingleFile = async (fileId: number, fileName: string, fileSize?: number) => {
    if (downloadingFiles.has(fileId)) {
      return; // 防止重复下载
    }

    setDownloadingFiles(prev => new Set(prev).add(fileId));

    try {
      const response = await apiClient.downloadSingleFile(groupId, fileId, fileName, fileSize) as any;
      toast.success(`文件下载任务已创建: ${response.task_id}`);

      // 记录任务ID用于日志标签页查看，保持当前话题列表不跳转。
      setCurrentTaskId(response.task_id);

      // 定期检查文件状态
      const checkStatus = async () => {
        const status = await getFileStatus(fileId, fileName, fileSize);
        if (status && status.is_complete) {
          toast.success(`文件下载完成: ${fileName}`);
          // 强制刷新文件状态以显示路径
          setFileStatuses(prev => new Map(prev).set(fileId, status));
          return true;
        }
        return false;
      };

      // 每5秒检查一次状态，最多检查12次（1分钟）
      let attempts = 0;
      const statusInterval = setInterval(async () => {
        attempts++;
        const completed = await checkStatus();
        if (completed || attempts >= 12) {
          clearInterval(statusInterval);
        }
      }, 5000);

    } catch (error) {
      toast.error(`文件下载失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      setDownloadingFiles(prev => {
        const newSet = new Set(prev);
        newSet.delete(fileId);
        return newSet;
      });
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
        return <Badge className="bg-orange-100 text-orange-800 text-xs px-1.5 py-0.5">付费</Badge>;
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
    } catch (error) {
      return importedAt;
    }
  };

  // 话题卡片组件
  const TopicCard = ({ topic, searchTerm, topicDetail, selected, onToggleSelected, onToggleFavorite, favoritePending }: {
    topic: any;
    searchTerm?: string;
    topicDetail?: any;
    selected: boolean;
    onToggleSelected: (topicId: number | string) => void;
    onToggleFavorite: (topicId: number | string) => void;
    favoritePending: boolean;
  }) => {
    const cardRef = useRef<HTMLDivElement>(null);
    const contentRef = useRef<HTMLDivElement>(null);

    // 详情由父组件预取并通过 props 提供

    return (
      <div ref={cardRef} className="border border-gray-200 shadow-none w-full max-w-full bg-white rounded-lg" style={{width: '100%', maxWidth: '100%', boxSizing: 'border-box'}}>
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
                      <img
                        src={apiClient.getProxyImageUrl(topicDetail.answer.owner.avatar_url, groupId.toString())}
                        alt={topicDetail.answer.owner.name}
                        loading="lazy"
                        decoding="async"
                        className="w-8 h-8 rounded-full object-cover block"
                        onError={(e) => {
                          e.currentTarget.src = '/default-avatar.png';
                        }}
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
                      <img
                        src={apiClient.getProxyImageUrl(topic.author.avatar_url, groupId.toString())}
                        alt={topic.author.name}
                        loading="lazy"
                        decoding="async"
                        className="w-8 h-8 rounded-full object-cover block"
                        onError={(e) => {
                          e.currentTarget.src = '/default-avatar.png';
                        }}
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
                  <label className="flex cursor-pointer items-center gap-1 text-xs text-gray-600" title="选择该话题用于打印 PDF">
                    <input
                      type="checkbox"
                      checked={selected}
                      onChange={() => onToggleSelected(topic.topic_id)}
                      className="h-3.5 w-3.5 accent-blue-600"
                    />
                    打印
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

                  {/* 本地收藏标记：仅保存在本地数据库，与知识星球平台的“收藏”无关 */}
                  {topic.is_local_favorite && (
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
                        : 'text-gray-500 hover:text-amber-600'
                    }`}
                    title={topic.is_local_favorite
                      ? '取消本地收藏（仅保存在本地数据库，与知识星球的收藏无关）'
                      : '加入本地收藏（仅保存在本地数据库，与知识星球的收藏无关）'}
                  >
                    <Star className={`w-3 h-3 ${topic.is_local_favorite ? 'fill-amber-400' : ''}`} />
                    {favoritePending ? '处理中' : (topic.is_local_favorite ? '取消本地收藏' : '本地收藏')}
                  </button>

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
                      <div className="bg-gray-50 rounded-lg p-3 w-full max-w-full overflow-hidden">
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
            {topicDetail?.talk?.article && (
              <div className="bg-blue-50 border border-blue-200 rounded-md p-2 mt-2">
                <a
                  href={(topicDetail.talk.article.article_url || topicDetail.talk.article.inline_article_url) as string}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-sm text-blue-600 hover:text-blue-800 inline-flex items-center gap-1"
                  title={topicDetail.talk.article.title || '查看文章'}
                >
                  <ExternalLink className="w-3 h-3" />
                  {topicDetail.talk.article.title || '查看文章'}
                </a>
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
                        <img
                          src={apiClient.getProxyImageUrl(comment.owner.avatar_url, groupId.toString())}
                          alt={comment.owner.name}
                          loading="lazy"
                          decoding="async"
                          className="w-4 h-4 rounded-full object-cover block"
                          onError={(e) => {
                            e.currentTarget.src = '/default-avatar.png';
                          }}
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
                                  <img
                                    src={apiClient.getProxyImageUrl(reply.owner.avatar_url || '', groupId.toString())}
                                    alt={reply.owner.name}
                                    loading="lazy"
                                    decoding="async"
                                    className="w-3 h-3 rounded-full object-cover block"
                                    onError={(e) => {
                                      (e.currentTarget as HTMLImageElement).style.display = 'none';
                                    }}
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



  const getGradientByType = (type: string) => {
    switch (type) {
      case 'private':
        return 'from-purple-400 to-pink-500';
      case 'public':
        return 'from-blue-400 to-cyan-500';
      case 'pay':
        return 'from-orange-400 to-red-500';
      default:
        return 'from-gray-400 to-gray-600';
    }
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
    <div className="h-screen bg-gray-50 overflow-hidden flex flex-col">
      <div className="flex-shrink-0 p-4">
        <div className="flex items-center gap-4">
          <Button
            variant="ghost"
            onClick={() => router.push('/groups')}
            className="flex items-center gap-2"
          >
            <ArrowLeft className="h-4 w-4" />
            返回社群管理
          </Button>

          <Button
            variant="outline"
            size="sm"
            onClick={() => setScheduleDialogOpen(true)}
            className="flex items-center gap-2"
          >
            <Clock className="h-4 w-4" />
            定时采集
          </Button>

          <SystemSettingsDialog onSaved={() => { loadGroupStats(); loadTopics(); }} />

          <div className="flex items-center gap-4 flex-1 justify-center max-w-2xl mx-auto">
            {/* 专栏入口按钮 - 仅在有专栏时显示 */}
            {hasColumns && (
              <Button
                variant="outline"
                size="sm"
                className="flex items-center gap-2 whitespace-nowrap bg-gradient-to-r from-amber-50 to-orange-50 border-amber-200 hover:border-amber-300 hover:from-amber-100 hover:to-orange-100 text-amber-700"
                onClick={handleOpenColumns}
                disabled={navigatingToColumns}
              >
                {navigatingToColumns ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <BookOpen className="h-4 w-4" />
                )}
                {columnsTitle || '专栏'}
              </Button>
            )}
            <div className="relative flex-1">
              <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 text-gray-400 h-4 w-4" />
              <Input
                placeholder="搜索话题..."
                value={searchTerm}
                onChange={(e) => {
                  setSearchTerm(e.target.value);
                  setCurrentPage(1);
                }}
                className="pl-10"
              />
            </div>
            <Button onClick={() => loadTopics()} disabled={topicsLoading}>
              {topicsLoading ? '加载中...' : '刷新'}
            </Button>
          </div>

          {/* 图片缓存管理 */}
          <div className="flex items-center gap-2">
            <Dialog>
              <DialogTrigger asChild>
                <Button variant="destructive" size="sm" className="flex items-center gap-2">
                  <Archive className="h-4 w-4" />
                  清空缓存 {cacheInfo ? `(${cacheInfo.total_files}个文件 ${cacheInfo.total_size_mb}MB)` : '(加载中...)'}
                </Button>
              </DialogTrigger>
              <DialogContent className="sm:max-w-[425px]">
                <DialogHeader>
                  <DialogTitle>确认清空图片缓存</DialogTitle>
                  <DialogDescription>
                    这将删除当前群组的所有本地缓存图片文件。清空后图片将重新下载，确定要继续吗？
                  </DialogDescription>
                </DialogHeader>
                <div className="space-y-4 py-4">
                  <div className="flex items-center justify-center p-4 border rounded-lg bg-red-50">
                    <div className="text-center">
                      <div className="font-medium text-red-800">当前缓存信息</div>
                      <div className="text-sm text-red-600">
                        {cacheInfo ? `${cacheInfo.total_files}个文件 (${cacheInfo.total_size_mb}MB)` : '加载中...'}
                      </div>
                    </div>
                  </div>
                </div>
                <DialogFooter>
                  <DialogTrigger asChild>
                    <Button variant="outline">
                      取消
                    </Button>
                  </DialogTrigger>
                  <Button
                    variant="destructive"
                    onClick={clearImageCache}
                    disabled={clearingCache}
                    className="flex items-center gap-2"
                  >
                    <Archive className="h-4 w-4" />
                    {clearingCache ? '清空中...' : '确认清空'}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>

            <Dialog>
              <DialogTrigger asChild>
                <Button variant="outline" size="sm" className="flex items-center gap-2" onClick={() => void loadCacheInfo()}>
                  <FileImage className="h-4 w-4" />
                  图片入库
                </Button>
              </DialogTrigger>
              <DialogContent className="sm:max-w-[480px]">
                <DialogHeader>
                  <DialogTitle>图片入库到数据库</DialogTitle>
                  <DialogDescription>
                    将图片二进制保存进数据库（大于 3MB 的图会先做视觉无损压缩）。采集完成后会自动入库，也可在此手动补入库。
                  </DialogDescription>
                </DialogHeader>
                <div className="space-y-3 py-4 text-sm">
                  {blobStats ? (
                    <div className="rounded-lg border bg-muted/30 p-3 space-y-2">
                      {(['topics', 'files', 'columns'] as const).map((key) => {
                        const stat = blobStats[key] || {};
                        return (
                          <div key={key} className="flex items-center justify-between">
                            <span className="font-medium">
                              {key === 'topics' ? '话题库' : key === 'files' ? '文件库' : '专栏库'}
                            </span>
                            <span className="text-muted-foreground">
                              已入库 {stat.stored ?? 0} / {stat.total ?? 0}
                              {stat.stored_mb ? ` (${stat.stored_mb}MB)` : ''}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <div className="text-muted-foreground">加载中...</div>
                  )}
                  <p className="text-xs text-muted-foreground">
                    大图压缩为 WebP q90，压缩后仍超过 3MB 或动图会原样保存；图片列表不会读取二进制，不影响查询性能。
                  </p>
                  <div className="space-y-2 rounded-lg border bg-muted/30 p-3 text-xs text-muted-foreground">
                    <div className="font-medium text-foreground">已跳过图片</div>
                    <p>
                      话题已删除、图片已不存在或连续抓取失败 3 次的图片会被标记为不可恢复，后续采集与自动入库都不再重复检测。如确认链接已恢复，可在此清零标记并重试一轮。
                    </p>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => void handleRetrySkippedBlobs()}
                      disabled={retryingSkippedBlobs}
                    >
                      {retryingSkippedBlobs ? '启动中...' : '重试跳过图片'}
                    </Button>
                  </div>
                  <div className="space-y-2 rounded-lg border border-amber-200 bg-amber-50/60 p-3 text-xs text-amber-900">
                    <div className="font-medium">防盗链占位图修复</div>
                    <p>
                      若话题图片显示“此图片来自知识星球未经允许不可引用”，说明历史采集把占位图当真图入库了。修复会先清理占位图并用现有链接重新下载，仅对仍失败的再刷新话题链接；需先确保账号 Cookie 有效。
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <Button size="sm" variant="outline" onClick={() => void handleCleanPlaceholders()}>
                        清理占位图
                      </Button>
                      <Button size="sm" variant="outline" onClick={() => void handleRepairPlaceholders()} disabled={repairingPlaceholders}>
                        {repairingPlaceholders ? '启动中...' : '一键修复占位图'}
                      </Button>
                    </div>
                  </div>
                </div>
                <DialogFooter>
                  <DialogTrigger asChild>
                    <Button variant="outline">关闭</Button>
                  </DialogTrigger>
                  <Button onClick={() => void handleBackfillBlobs()} disabled={backfillingBlobs} className="flex items-center gap-2">
                    <FileImage className="h-4 w-4" />
                    {backfillingBlobs ? '启动中...' : '立即补入库'}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
          </div>
        </div>
      </div>

      {/* 三列布局 - 使用flex布局，左右固定，中间滚动 */}
      <div className="flex-1 flex gap-4 px-4 pb-4 min-h-0">
        {/* 左侧：社群信息 - 固定宽度，使用sticky定位 */}
        <div className="w-80 flex-shrink-0 h-full min-h-0">
          <Card className="border border-gray-200 shadow-none h-full min-h-0">
            <ScrollArea className="h-full">
              <CardContent className="p-4 flex h-full min-h-0 flex-col">
                <div className="flex items-center gap-3 mb-4">
                  <SafeImage
                    src={group.background_url}
                    alt={group.name}
                    className="w-12 h-12 rounded-lg object-cover"
                    fallbackClassName="w-12 h-12 rounded-lg"
                    fallbackText={group.name.slice(0, 2)}
                    fallbackGradient={getGradientByType(group.type)}
                  />
                  <div className="flex-1">
                    <h2 className="text-lg font-bold text-gray-900 mb-1">{group.name}</h2>
                    <div className="flex items-center gap-2">
                      {getTypeBadge(group.type)}
                      {getStatusBadge(group.status)}
                    </div>
                  </div>
                </div>

                {/* 左侧栏固定 320px，仅能容纳 2 列；过多列会把标签与数值挤到重叠 */}
                <div className="grid grid-cols-2 gap-x-3 gap-y-3 text-sm">
                  {group.join_time && (
                    <div className="min-w-0">
                      <span className="block text-xs text-gray-500">加入时间</span>
                      <span className="mt-0.5 block truncate font-medium text-gray-900" title={formatDate(group.join_time)}>
                        {formatDate(group.join_time)}
                      </span>
                    </div>
                  )}
                  {group.expiry_time && (
                    <div className="min-w-0">
                      <span className="block text-xs text-gray-500">到期时间</span>
                      <span
                        className={
                          group.status === 'expiring_soon' ? 'mt-0.5 block truncate font-medium text-yellow-600' :
                          group.status === 'expired' ? 'mt-0.5 block truncate font-medium text-red-600' :
                          'mt-0.5 block truncate font-medium text-gray-900'
                        }
                        title={formatDate(group.expiry_time)}
                      >
                        {formatDate(group.expiry_time)}
                      </span>
                    </div>
                  )}
                  {groupStats && (
                    <div className="min-w-0">
                      <span className="block text-xs text-gray-500">本地话题数</span>
                      <span className="mt-0.5 block font-semibold text-blue-600">{groupStats.topics_count}</span>
                    </div>
                  )}
                  {groupStats && (
                    <div className="min-w-0">
                      <span className="block text-xs text-gray-500">本地最新话题时间</span>
                      <span
                        className="mt-0.5 block truncate font-medium text-gray-900"
                        title={groupStats.latest_topic_time ? formatDate(groupStats.latest_topic_time) : '暂无数据'}
                      >
                        {groupStats.latest_topic_time ? formatDate(groupStats.latest_topic_time) : '暂无数据'}
                      </span>
                    </div>
                  )}
                </div>

                {/* 所属账号 */}
                {/* 所属账号（自动匹配） */}
                <div className="mt-6 border-t border-gray-200 pt-4">
                  <div className="flex items-center justify-between mb-2">
                    <h3 className="text-sm font-medium text-gray-900">所属账号</h3>
                    <Badge variant="outline" className="text-xs">自动匹配</Badge>
                  </div>
                  <div className="text-sm text-gray-700 mb-3">
                    <div className="flex items-center gap-2">
                      {accountSelf?.avatar_url ? (
                        <img
                          src={apiClient.getProxyImageUrl(accountSelf.avatar_url, groupId.toString())}
                          alt={accountSelf?.name || ''}
                          className="w-5 h-5 rounded-full"
                          onError={(e) => { (e.currentTarget as HTMLImageElement).style.display = 'none'; }}
                        />
                      ) : (
                        <div className="w-5 h-5 rounded-full bg-gray-200" />
                      )}
                      <span>{accountSelf?.name || groupAccount?.name || groupAccount?.id || '默认账号'}</span>
                      {(groupAccount?.is_default || groupAccount?.id === 'default') && (
                        <Badge variant="secondary" className="text-xs">默认</Badge>
                      )}
                    </div>
                  </div>
                </div>

                {/* 本地收藏筛选：仅本地数据库，与知识星球平台的“收藏”无关 */}
                <div className="mt-6 rounded-lg border border-amber-200 bg-amber-50/60 p-3">
                  <div className="flex items-center justify-between">
                    <h3 className="flex items-center gap-1 text-sm font-medium text-gray-900">
                      <Star className="h-3.5 w-3.5 text-amber-500" />
                      本地收藏
                    </h3>
                    <span className="text-xs text-amber-700">{localFavoriteCount} 个</span>
                  </div>
                  <p className="mt-1 text-xs text-gray-500">
                    只保存在本地数据库，与知识星球平台的“收藏”无关。
                  </p>
                  <Button
                    variant={localFavoriteFilter ? 'default' : 'outline'}
                    size="sm"
                    className="mt-2 h-7 w-full text-xs"
                    onClick={toggleLocalFavoriteFilter}
                  >
                    {localFavoriteFilter ? '查看全部话题' : '只看本地收藏'}
                  </Button>
                </div>

                {/* 标签区域 */}
                <div className="mt-6 flex min-h-0 flex-1 flex-col border-t border-gray-200 pt-4">
                  <div className="flex items-center justify-between mb-3">
                    <h3 className="text-sm font-medium text-gray-900">话题标签</h3>
                    {selectedTag && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => {
                          setSelectedTag(null);
                          setCurrentPage(1);
                        }}
                        className="text-xs h-6 px-2"
                      >
                        清除筛选
                      </Button>
                    )}
                  </div>
                  
                  {tagsLoading ? (
                    <div className="text-xs text-gray-500">加载标签中...</div>
                  ) : tags.length === 0 ? (
                    <div className="text-xs text-gray-500">暂无标签</div>
                  ) : (
                    <VirtualizedTagList
                      tags={tags}
                      selectedTag={selectedTag}
                      onSelectTag={handleSelectTag}
                    />
                  )}
                </div>
              </CardContent>
            </ScrollArea>
          </Card>
        </div>

        {/* 中间：话题和日志 - 可滚动区域 */}
        <div className="flex-1 flex flex-col min-w-0 min-h-0">
          <Tabs value={activeTab} onValueChange={setActiveTab} className="flex flex-col h-full">
            {/* 固定的标签页头部 */}
            <div className="flex-shrink-0 mb-4">
              <TabsList className="grid w-full grid-cols-6">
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
                    {/* 打印范围选择栏 */}
                    <div className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-gray-200 bg-white px-3 py-2">
                      <div className="text-xs text-gray-600">
                        {localFavoriteFilter && (
                          <span className="mr-2 inline-flex items-center gap-1 rounded border border-amber-200 bg-amber-50 px-1.5 py-0.5 text-amber-700">
                            <Star className="h-3 w-3 fill-amber-400" />
                            仅显示本地收藏
                          </span>
                        )}
                        已选择 <span className="font-semibold text-blue-700">{selectedTopics.size}</span> 个话题
                        <span className="ml-2 text-gray-400">可打印选中、最新前 N 个或全部话题</span>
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
                              <Printer className="mr-1 h-3 w-3" />
                              打印 PDF
                            </Button>
                          </DialogTrigger>
                          <DialogContent className="sm:max-w-[460px]">
                            <DialogHeader>
                              <DialogTitle>打印话题为 PDF</DialogTitle>
                              <DialogDescription>
                                选择打印范围；当前搜索词与标签筛选会同时生效。
                                {localFavoriteFilter && '“只看本地收藏”不参与 PDF 范围计算，如需只打印收藏话题请在列表中勾选。'}
                              </DialogDescription>
                            </DialogHeader>
                            <div className="space-y-3 py-2">
                              <div className="space-y-2">
                                {([
                                  { value: 'selected', label: '打印选中话题', desc: `已选 ${selectedTopics.size} 个` },
                                  { value: 'first', label: '打印最新前 N 个话题', desc: '按话题时间从新到旧' },
                                  { value: 'all', label: '打印所有话题', desc: `当前群组约 ${groupStats?.topics_count ?? '全部'} 个` },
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
                                  <label className="text-xs font-medium text-gray-700" htmlFor="pdf-first-count">打印数量</label>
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

                              <label className="flex cursor-pointer items-center gap-2 text-sm">
                                <input
                                  type="checkbox"
                                  checked={pdfIncludeComments}
                                  onChange={(e) => setPdfIncludeComments(e.target.checked)}
                                  className="h-4 w-4 accent-blue-600"
                                />
                                包含话题下的回答/评论
                              </label>
                              <p className="text-xs text-gray-500">
                                PDF 使用本地已采集的文本内容生成；不包含远程图片与外链文章抓取。全部话题可能耗时较长。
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
                                生成 PDF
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
                            onChange={(e) => {
                              // 允许用户自由输入，不进行页面跳转
                              // 页面跳转只在Enter键或失焦时触发
                            }}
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



        {/* 右侧：爬取和下载菜单 - 固定宽度，使用sticky定位 */}
        <div className="w-80 flex-shrink-0 sticky top-0 h-fit max-h-screen">
          <Card className="border border-gray-200 shadow-none h-full">
            <ScrollArea className="h-full">
              <CardContent className="p-4">
                {/* 模式切换 */}
                <Tabs
                  value={activeMode}
                  onValueChange={(value) => setActiveMode(value as 'crawl' | 'download')}
                  className="space-y-4"
                >
                  <TabsList className="grid w-full grid-cols-2">
                    <TabsTrigger value="crawl" className="text-xs">
                      <MessageSquare className="h-3 w-3 mr-1" />
                      采集
                    </TabsTrigger>
                    <TabsTrigger value="download" className="text-xs">
                      <Download className="h-3 w-3 mr-1" />
                      下载
                    </TabsTrigger>
                  </TabsList>

                  {/* 话题采集选项 */}
                  <TabsContent value="crawl" className="space-y-3 mt-4">
                    <div className="space-y-2">
                      {/* 单个话题采集（测试） */}
                      <div className="relative border rounded-lg p-3 pr-8 cursor-pointer transition-all border-blue-200 hover:bg-blue-50">
                        <ModeTip>
                          <div className="space-y-1">
                            <p className="font-medium text-gray-900">采集单个话题</p>
                            <p>只根据输入的话题 ID 拉取该话题详情并写入本地数据库。</p>
                            <p>适合补漏、测试 Cookie 或单独刷新某个话题。</p>
                          </div>
                        </ModeTip>
                        <div className="flex items-center justify-between mb-2">
                          <div className="flex items-center gap-2">
                            <FileText className="h-3 w-3 text-blue-600" />
                            <span className="text-xs font-medium text-blue-700">
                              采集单个话题
                            </span>
                          </div>
                        </div>
                        <div className="flex items-center gap-2">
                          <Input
                            placeholder="输入话题ID"
                            value={singleTopicId}
                            onChange={(e) => setSingleTopicId(e.target.value)}
                            className="h-7 text-xs"
                          />
                          <Button
                            size="sm"
                            className="h-7 text-xs"
                            onClick={handleFetchSingleTopic}
                            disabled={fetchingSingle}
                          >
                            {fetchingSingle ? '执行中...' : '采集'}
                          </Button>
                        </div>
                      </div>

                      {/* 全量/继续爬取 */}
                      <div
                        className={`relative border rounded-lg p-3 pr-8 cursor-pointer transition-all ${
                          selectedCrawlOption === 'all'
                            ? 'bg-orange-50 border-orange-200'
                            : 'border-gray-200 hover:bg-gray-50'
                        }`}
                        onClick={() => setSelectedCrawlOption('all')}
                      >
                        <ModeTip>
                          <div className="space-y-1">
                            <p className="font-medium text-gray-900">{allCrawlLabel}</p>
                            <p>无本地数据时：从最新话题开始做首次完整归档。</p>
                            <p>已有本地数据时：从数据库最老话题时间继续向历史爬取。</p>
                            <p>该模式会一直运行到没有更多历史数据。</p>
                          </div>
                        </ModeTip>
                        <div className="flex items-center justify-between mb-2">
                          <div className="flex items-center gap-2">
                            <BarChart3 className={`h-3 w-3 ${selectedCrawlOption === 'all' ? 'text-orange-600' : 'text-gray-400'}`} />
                            <span className={`text-xs font-medium ${selectedCrawlOption === 'all' ? 'text-orange-700' : 'text-gray-600'}`}>
                              {allCrawlLabel}
                            </span>
                          </div>
                          {!hasLocalTopics && (
                            <Badge variant="secondary" className="text-xs px-1 py-0">推荐</Badge>
                          )}
                        </div>
                        {selectedCrawlOption === 'all' && (
                          <AlertDialog>
                            <AlertDialogTrigger asChild>
                              <Button
                                size="sm"
                                className="w-full h-7 text-xs bg-orange-600 hover:bg-orange-700"
                                disabled={!!crawlLoading}
                              >
                                {crawlLoading === 'all' ? '执行中...' : allCrawlLabel}
                              </Button>
                            </AlertDialogTrigger>
                            <AlertDialogContent>
                              <AlertDialogHeader>
                                <AlertDialogTitle>{allCrawlDialogTitle}</AlertDialogTitle>
                                <AlertDialogDescription>
                                  ⚠️ {allCrawlDialogDescription}
                                  <br />
                                  <br />
                                  确认开始吗？
                                </AlertDialogDescription>
                              </AlertDialogHeader>
                              <AlertDialogFooter>
                                <AlertDialogCancel>取消</AlertDialogCancel>
                                <AlertDialogAction
                                  onClick={handleCrawlAll}
                                  className="bg-orange-600 hover:bg-orange-700 focus:ring-orange-600"
                                >
                                  确认开始
                                </AlertDialogAction>
                              </AlertDialogFooter>
                            </AlertDialogContent>
                          </AlertDialog>
                        )}
                      </div>

                      {/* 指定页数采集 */}
                      <div className="relative border rounded-lg p-3 pr-8 transition-all border-gray-200 hover:bg-gray-50">
                        <ModeTip>
                          <div className="space-y-1">
                            <p className="font-medium text-gray-900">指定页数采集</p>
                            <p>历史采集：按指定页数向更早的历史话题抓取。</p>
                            <p>增量采集：按指定页数从当前衔接点向后补齐新话题。</p>
                          </div>
                        </ModeTip>
                        <div className="flex items-center justify-between mb-2">
                          <div className="flex items-center gap-2">
                            <BookOpen className="h-3 w-3 text-violet-600" />
                            <span className="text-xs font-medium text-violet-700">指定页数采集</span>
                          </div>
                        </div>
                        <div className="grid grid-cols-2 gap-2">
                          <Button
                            size="sm"
                            variant="outline"
                            className="h-7 text-xs"
                            disabled={!!crawlLoading}
                            onClick={() => setPagedCrawlMode('historical')}
                          >
                            历史采集
                          </Button>
                          <Button
                            size="sm"
                            variant="outline"
                            className="h-7 text-xs"
                            disabled={!!crawlLoading}
                            onClick={() => setPagedCrawlMode('incremental')}
                          >
                            增量采集
                          </Button>
                        </div>
                      </div>

                      {/* 获取最新记录 */}
                      <div
                        className={`relative border rounded-lg p-3 pr-8 cursor-pointer transition-all ${
                          selectedCrawlOption === 'latest'
                            ? 'bg-blue-50 border-blue-200'
                            : 'border-gray-200 hover:bg-gray-50'
                        }`}
                        onClick={() => setSelectedCrawlOption('latest')}
                      >
                        <ModeTip>
                          <div className="space-y-1">
                            <p className="font-medium text-gray-900">获取最新</p>
                            <p>默认从最新话题开始抓取。</p>
                            <p>如果本地已有数据，会向后抓取到与本地数据衔接为止。</p>
                            <p>弹窗内也可以选择最近 N 天或自定义时间范围。</p>
                          </div>
                        </ModeTip>
                        <div className="flex items-center justify-between mb-2">
                          <div className="flex items-center gap-2">
                            <RefreshCw className={`h-3 w-3 ${selectedCrawlOption === 'latest' ? 'text-blue-600' : 'text-gray-400'}`} />
                            <span className={`text-xs font-medium ${selectedCrawlOption === 'latest' ? 'text-blue-700' : 'text-gray-600'}`}>
                              获取最新
                            </span>
                          </div>
                          {hasLocalTopics && (
                            <Badge variant="secondary" className="text-xs px-1 py-0">推荐</Badge>
                          )}
                        </div>
                        {selectedCrawlOption === 'latest' && (
                          <AlertDialog open={latestDialogOpen} onOpenChange={setLatestDialogOpen}>
                            <Button
                              size="sm"
                              className="w-full h-7 text-xs bg-blue-600 hover:bg-blue-700"
                              disabled={!!crawlLoading}
                              onClick={() => setLatestDialogOpen(true)}
                            >
                              {crawlLoading === 'latest' ? '执行中...' : '开始'}
                            </Button>
                            <AlertDialogContent>
                              <AlertDialogHeader>
                                <AlertDialogTitle>获取最新或按时间区间</AlertDialogTitle>
                                <AlertDialogDescription>
                                  默认从最新开始抓取；也可选择最近N天或自定义时间范围。
                                </AlertDialogDescription>
                              </AlertDialogHeader>
                              <div className="space-y-3">
                                <div className="text-xs text-gray-600">快速选择：最近N天</div>
                                <div className="flex items-center gap-2">
                                  <Input
                                    type="number"
                                    min={1}
                                    value={quickLastDays}
                                    onChange={(e) => setQuickLastDays(parseInt(e.target.value || '1'))}
                                    className="h-7 text-xs w-24"
                                  />
                                  <span className="text-xs text-gray-500">天</span>
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    className="h-7 text-xs"
                                    onClick={() => setQuickLastDays(3)}
                                  >
                                    3天
                                  </Button>
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    className="h-7 text-xs"
                                    onClick={() => setQuickLastDays(7)}
                                  >
                                    7天
                                  </Button>
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    className="h-7 text-xs"
                                    onClick={() => setQuickLastDays(30)}
                                  >
                                    30天
                                  </Button>
                                </div>
                                <div className="text-[10px] text-gray-400">或 自定义日期范围</div>
                                <div className="flex items-center gap-2">
                                  <Input
                                    type="date"
                                    value={rangeStartDate}
                                    onChange={(e) => setRangeStartDate(e.target.value)}
                                    className="h-7 text-xs"
                                  />
                                  <span className="text-xs text-gray-500">~</span>
                                  <Input
                                    type="date"
                                    value={rangeEndDate}
                                    onChange={(e) => setRangeEndDate(e.target.value)}
                                    className="h-7 text-xs"
                                  />
                                </div>
                              </div>
                              <AlertDialogFooter>
                                <AlertDialogCancel onClick={(e) => { e.stopPropagation(); setLatestDialogOpen(false); }}>取消</AlertDialogCancel>
                                <AlertDialogAction onClick={handleCrawlLatest}
                                  className="bg-blue-600 hover:bg-blue-700 focus:ring-blue-600"
                                >
                                  从最新开始
                                </AlertDialogAction>
                                <AlertDialogAction
                                  onClick={handleCrawlRange}
                                  className="bg-teal-600 hover:bg-teal-700 focus:ring-teal-600"
                                >
                                  按时间区间开始
                                </AlertDialogAction>
                              </AlertDialogFooter>
                            </AlertDialogContent>
                          </AlertDialog>
                        )}
                      </div>

                      {/* 补全断层区间 */}
                      <div
                        className={`relative border rounded-lg p-3 pr-8 cursor-pointer transition-all ${
                          selectedCrawlOption === 'gap'
                            ? 'bg-violet-50 border-violet-200'
                            : 'border-gray-200 hover:bg-gray-50'
                        }`}
                        onClick={() => setSelectedCrawlOption('gap')}
                      >
                        <ModeTip>
                          <div className="space-y-1">
                            <p className="font-medium text-gray-900">补全断层区间</p>
                            <p>自动分析本地时间轴中跨度异常大的空白段。</p>
                            <p>适合“老数据和新数据之间留了一段没抓到”的场景。</p>
                            <p>底层仍然复用按时间区间采集，但会先帮你找候选区间。</p>
                          </div>
                        </ModeTip>
                        <div className="flex items-center justify-between mb-2">
                          <div className="flex items-center gap-2">
                            <RotateCcw className={`h-3 w-3 ${selectedCrawlOption === 'gap' ? 'text-violet-600' : 'text-gray-400'}`} />
                            <span className={`text-xs font-medium ${selectedCrawlOption === 'gap' ? 'text-violet-700' : 'text-gray-600'}`}>
                              补全断层区间
                            </span>
                          </div>
                          {hasLocalTopics ? (
                            <Badge variant="secondary" className="text-xs px-1 py-0">新策略</Badge>
                          ) : (
                            <Badge variant="outline" className="text-xs px-1 py-0">需本地数据</Badge>
                          )}
                        </div>
                        {selectedCrawlOption === 'gap' && (
                          <div
                            onClick={(event) => event.stopPropagation()}
                            onPointerDown={(event) => event.stopPropagation()}
                          >
                            <Dialog open={gapDialogOpen} onOpenChange={setGapDialogOpen}>
                            <Button
                              size="sm"
                              className="w-full h-7 text-xs bg-violet-600 hover:bg-violet-700"
                              disabled={!!crawlLoading}
                              onClick={() => { void handleOpenGapDialog(); }}
                            >
                              {crawlLoading === 'gap' ? '执行中...' : '检测并补全'}
                            </Button>
                            <DialogContent className="sm:max-w-2xl">
                              <DialogHeader>
                                <DialogTitle>补全断层区间</DialogTitle>
                                <DialogDescription>
                                  系统会从本地话题时间轴里找出明显的时间断层，并推荐一个可直接补抓的区间。
                                </DialogDescription>
                              </DialogHeader>

                              {gapCandidatesLoading ? (
                                <div className="py-6 text-sm text-gray-500">正在分析断层，请稍候...</div>
                              ) : !hasLocalTopics ? (
                                <div className="py-2 text-sm text-gray-500">
                                  当前群组还没有本地话题数据，暂时无法分析断层。请先执行一次“获取最新”或“继续爬取”。
                                </div>
                              ) : gapCandidates.length === 0 ? (
                                <div className="space-y-3 py-2">
                                  <div className="text-sm text-gray-600">
                                    暂未检测到明显断层（当前默认阈值：大于等于 72 小时）。
                                  </div>
                                  <div className="text-xs text-gray-400">
                                    如果这个群本身发帖很少，可能不会自动识别出断层；这种情况仍建议手动使用“按时间区间开始”补抓。
                                  </div>
                                </div>
                              ) : (
                                <div className="space-y-3">
                                  <div className="text-xs text-gray-500">
                                    已按时间跨度从大到小排序。建议优先补跨度最大的断层。
                                  </div>
                                  <div className="max-h-80 space-y-2 overflow-y-auto pr-1">
                                    {gapCandidates.map((gap) => (
                                      <button
                                        key={gap.gap_index}
                                        type="button"
                                        className={`w-full rounded-lg border p-3 text-left transition-colors ${
                                          selectedGapIndex === gap.gap_index
                                            ? 'border-violet-300 bg-violet-50'
                                            : 'border-gray-200 hover:bg-gray-50'
                                        }`}
                                        onClick={() => setSelectedGapIndex(gap.gap_index)}
                                      >
                                        <div className="mb-1 flex items-center justify-between gap-3">
                                          <div className="text-sm font-medium text-gray-900">
                                            断层 #{gap.gap_index}
                                          </div>
                                          <Badge variant={selectedGapIndex === gap.gap_index ? 'default' : 'outline'} className="text-xs">
                                            跨度 {formatGapDuration(gap)}
                                          </Badge>
                                        </div>
                                        <div className="text-xs text-gray-700">
                                          建议补抓：{formatDateTime(gap.suggested_start_time)} ~ {formatDateTime(gap.suggested_end_time)}
                                        </div>
                                        <div className="mt-1 text-[11px] text-gray-500">
                                          相邻已存在话题：新侧 {formatDateTime(gap.newer_topic_time)} ／ 旧侧 {formatDateTime(gap.older_topic_time)}
                                        </div>
                                      </button>
                                    ))}
                                  </div>
                                </div>
                              )}

                              <DialogFooter>
                                <Button
                                  variant="outline"
                                  onClick={() => setGapDialogOpen(false)}
                                >
                                  取消
                                </Button>
                                <Button
                                  variant="outline"
                                  onClick={() => { void loadGapCandidates(); }}
                                  disabled={gapCandidatesLoading}
                                >
                                  重新检测
                                </Button>
                                <Button
                                  onClick={handleFillGap}
                                  className="bg-violet-600 hover:bg-violet-700"
                                  disabled={gapCandidatesLoading || gapCandidates.length === 0 || selectedGapIndex == null}
                                >
                                  开始补全
                                </Button>
                              </DialogFooter>
                            </DialogContent>
                          </Dialog>
                          </div>
                        )}
                      </div>
                      {/* 按时间区间爬取 */}
                      {false && (
                      <div
                        className={`border rounded-lg p-3 cursor-pointer transition-all ${
                          selectedCrawlOption === 'range'
                            ? 'bg-teal-50 border-teal-200'
                            : 'border-gray-200 hover:bg-gray-50'
                        }`}
                        onClick={() => setSelectedCrawlOption('range')}
                      >
                        <div className="flex items-center justify-between mb-2">
                          <div className="flex items-center gap-2">
                            <Calendar className={`h-3 w-3 ${selectedCrawlOption === 'range' ? 'text-teal-600' : 'text-gray-400'}`} />
                            <span className={`text-xs font-medium ${selectedCrawlOption === 'range' ? 'text-teal-700' : 'text-gray-600'}`}>
                              按时间区间
                            </span>
                          </div>
                        </div>

                        {selectedCrawlOption === 'range' && (
                          <div className="space-y-2">
                            <div className="text-xs text-gray-600">快速选择</div>
                            <div className="flex items-center gap-2">
                              <Input
                                type="number"
                                min={1}
                                value={quickLastDays}
                                onChange={(e) => setQuickLastDays(parseInt(e.target.value || '1'))}
                                onClick={(e) => e.stopPropagation()}
                                className="h-7 text-xs w-24"
                                placeholder="天数"
                              />
                              <span className="text-xs text-gray-500">天</span>
                              <Button
                                size="sm"
                                variant="outline"
                                className="h-7 text-xs"
                                onClick={(e) => { e.stopPropagation(); setQuickLastDays(3); }}
                              >
                                3天
                              </Button>
                              <Button
                                size="sm"
                                variant="outline"
                                className="h-7 text-xs"
                                onClick={(e) => { e.stopPropagation(); setQuickLastDays(7); }}
                              >
                                7天
                              </Button>
                              <Button
                                size="sm"
                                variant="outline"
                                className="h-7 text-xs"
                                onClick={(e) => { e.stopPropagation(); setQuickLastDays(30); }}
                              >
                                30天
                              </Button>
                            </div>

                            <div className="text-[10px] text-gray-400">或 自定义日期范围</div>
                            <div className="flex items-center gap-2">
                              <Input
                                type="date"
                                value={rangeStartDate}
                                onChange={(e) => setRangeStartDate(e.target.value)}
                                onClick={(e) => e.stopPropagation()}
                                className="h-7 text-xs"
                              />
                              <span className="text-xs text-gray-500">~</span>
                              <Input
                                type="date"
                                value={rangeEndDate}
                                onChange={(e) => setRangeEndDate(e.target.value)}
                                onClick={(e) => e.stopPropagation()}
                                className="h-7 text-xs"
                              />
                            </div>

                            <Button
                              size="sm"
                              className="w-full h-7 text-xs bg-teal-600 hover:bg-teal-700"
                              onClick={(e) => { e.stopPropagation(); handleCrawlRange(); }}
                              disabled={!!crawlLoading}
                            >
                              {crawlLoading === 'range' ? '执行中...' : '开始'}
                            </Button>

                            <div className="text-[10px] text-gray-400">
                              未选择日期时，将按最近 {quickLastDays} 天执行
                            </div>
                          </div>
                        )}
                      </div>
                      )}
                      {/* 数据管理 */}
                      {groupStats && groupStats.topics_count > 0 && (
                        <div className="border-t pt-3 mt-4">
                          <div className="text-xs font-medium text-red-900 mb-2">数据管理</div>
                          <AlertDialog>
                            <AlertDialogTrigger asChild>
                              <Button
                                size="sm"
                                variant="destructive"
                                className="w-full h-7 text-xs"
                                disabled={!!crawlLoading || !!fileLoading}
                              >
                                删除所有话题数据
                              </Button>
                            </AlertDialogTrigger>
                            <AlertDialogContent>
                              <AlertDialogHeader>
                                <AlertDialogTitle className="text-red-600">确认删除话题数据</AlertDialogTitle>
                                <AlertDialogDescription className="text-red-700">
                                  ⚠️ 警告：此操作将删除当前群组的所有话题数据！
                                  包括话题、评论、用户信息等，此操作不可撤销。
                                </AlertDialogDescription>
                              </AlertDialogHeader>
                              <AlertDialogFooter>
                                <AlertDialogCancel>取消</AlertDialogCancel>
                                <AlertDialogAction
                                  onClick={handleDeleteTopics}
                                  className="bg-red-600 hover:bg-red-700 focus:ring-red-600"
                                >
                                  确认删除
                                </AlertDialogAction>
                              </AlertDialogFooter>
                            </AlertDialogContent>
                          </AlertDialog>
                        </div>
                      )}

                    {/* 话题爬取设置 */}
                    <div className="border rounded-lg p-3 cursor-pointer transition-all border-blue-200 hover:bg-blue-50">
                      <div className="flex items-center justify-between mb-2">
                        <div className="flex items-center gap-2">
                          <Settings className="h-3 w-3 text-blue-400" />
                          <span className="text-xs font-medium text-blue-600">
                            爬取间隔设置
                          </span>
                        </div>
                        <span className="text-xs text-gray-500">
                          {crawlPagesPerBatch}页/批次
                        </span>
                      </div>
                      <Button
                        size="sm"
                        variant="outline"
                        className="w-full h-7 text-xs"
                        onClick={() => setCrawlSettingsOpen(true)}
                      >
                        配置间隔参数
                      </Button>
                    <div className="text-xs text-gray-500 mt-2">
                      调整页面爬取间隔和批次设置，避免触发反爬虫机制。
                    </div>
                  </div>
                    </div>
                  </TabsContent>

                  {/* 文件下载选项 */}
                  <TabsContent value="download" className="space-y-3 mt-4">
                    <div className="space-y-2">
                      {/* 按时间下载 */}
                      <div
                        className={`border rounded-lg p-3 cursor-pointer transition-all ${
                          selectedDownloadOption === 'time'
                            ? 'bg-purple-50 border-purple-200'
                            : 'border-gray-200 hover:bg-gray-50'
                        }`}
                        onClick={() => setSelectedDownloadOption('time')}
                      >
                        <div className="flex items-center justify-between mb-2">
                          <div className="flex items-center gap-2">
                            <Calendar className={`h-3 w-3 ${selectedDownloadOption === 'time' ? 'text-purple-600' : 'text-gray-400'}`} />
                            <span className={`text-xs font-medium ${selectedDownloadOption === 'time' ? 'text-purple-700' : 'text-gray-600'}`}>
                              按时间
                            </span>
                          </div>
                        </div>
                        {selectedDownloadOption === 'time' && (
                          <AlertDialog open={downloadTimeDialogOpen} onOpenChange={setDownloadTimeDialogOpen}>
                            <Button
                              size="sm"
                              className="w-full h-7 text-xs bg-purple-600 hover:bg-purple-700"
                              onClick={() => setDownloadTimeDialogOpen(true)}
                              disabled={!!fileLoading}
                            >
                              {fileLoading === 'download-time' ? '执行中...' : '开始'}
                            </Button>
                            <AlertDialogContent>
                              <AlertDialogHeader>
                                <AlertDialogTitle>获取最新文件或按时间区间下载</AlertDialogTitle>
                                <AlertDialogDescription>
                                  默认先补齐最近文件列表再下载；也可选择最近N天或自定义时间范围。
                                </AlertDialogDescription>
                              </AlertDialogHeader>
                              <div className="space-y-3">
                                <div className="text-xs text-gray-600">快速选择：最近N天</div>
                                <div className="flex items-center gap-2">
                                  <Input
                                    type="number"
                                    min={1}
                                    value={quickLastDays}
                                    onChange={(e) => setQuickLastDays(parseInt(e.target.value || '1'))}
                                    className="h-7 text-xs w-24"
                                  />
                                  <span className="text-xs text-gray-500">天</span>
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    className="h-7 text-xs"
                                    onClick={() => setQuickLastDays(3)}
                                  >
                                    3天
                                  </Button>
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    className="h-7 text-xs"
                                    onClick={() => setQuickLastDays(7)}
                                  >
                                    7天
                                  </Button>
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    className="h-7 text-xs"
                                    onClick={() => setQuickLastDays(30)}
                                  >
                                    30天
                                  </Button>
                                </div>
                                <div className="text-[10px] text-gray-400">或 自定义日期范围</div>
                                <div className="flex items-center gap-2">
                                  <Input
                                    type="date"
                                    value={rangeStartDate}
                                    onChange={(e) => setRangeStartDate(e.target.value)}
                                    className="h-7 text-xs"
                                  />
                                  <span className="text-xs text-gray-500">~</span>
                                  <Input
                                    type="date"
                                    value={rangeEndDate}
                                    onChange={(e) => setRangeEndDate(e.target.value)}
                                    className="h-7 text-xs"
                                  />
                                </div>
                              </div>
                              <AlertDialogFooter>
                                <AlertDialogCancel onClick={(e) => { e.stopPropagation(); setDownloadTimeDialogOpen(false); }}>取消</AlertDialogCancel>
                                <AlertDialogAction
                                  onClick={() => handleDownloadByTime('latest')}
                                  className="bg-purple-600 hover:bg-purple-700 focus:ring-purple-600"
                                >
                                  从最新开始
                                </AlertDialogAction>
                                <AlertDialogAction
                                  onClick={() => handleDownloadByTime('range')}
                                  className="bg-teal-600 hover:bg-teal-700 focus:ring-teal-600"
                                >
                                  按时间区间开始
                                </AlertDialogAction>
                              </AlertDialogFooter>
                            </AlertDialogContent>
                          </AlertDialog>
                        )}
                      </div>

                      {/* 按热度下载 */}
                      <div
                        className={`border rounded-lg p-3 cursor-pointer transition-all ${
                          selectedDownloadOption === 'count'
                            ? 'bg-indigo-50 border-indigo-200'
                            : 'border-gray-200 hover:bg-gray-50'
                        }`}
                        onClick={() => setSelectedDownloadOption('count')}
                      >
                        <div className="flex items-center justify-between mb-2">
                          <div className="flex items-center gap-2">
                            <TrendingUp className={`h-3 w-3 ${selectedDownloadOption === 'count' ? 'text-indigo-600' : 'text-gray-400'}`} />
                            <span className={`text-xs font-medium ${selectedDownloadOption === 'count' ? 'text-indigo-700' : 'text-gray-600'}`}>
                              按热度
                            </span>
                          </div>
                        </div>
                        {selectedDownloadOption === 'count' && (
                          <Button
                            size="sm"
                            className="w-full h-7 text-xs bg-indigo-600 hover:bg-indigo-700"
                            onClick={handleDownloadByCount}
                            disabled={!!fileLoading}
                          >
                            {fileLoading === 'download-count' ? '执行中...' : '开始'}
                          </Button>
                        )}
                      </div>

                      {/* 下载间隔设置 */}
                      <div className="border rounded-lg p-3 border-gray-200">
                        <div className="flex items-center justify-between">
                          <div className="flex items-center gap-2">
                            <Settings className="h-3 w-3 text-gray-400" />
                            <span className="text-xs font-medium text-gray-600">
                              下载间隔设置
                            </span>
                          </div>
                          <Button
                            size="sm"
                            variant="outline"
                            className="h-6 px-2 text-xs"
                            onClick={() => setShowSettingsDialog(true)}
                          >
                            <Edit className="h-3 w-3 mr-1" />
                            修改
                          </Button>
                        </div>
                        <div className="mt-2 text-xs text-gray-500 space-y-1">
                          <div>
                            下载间隔: {downloadIntervalMin}-{downloadIntervalMax}秒 |
                            长休眠: {Math.floor(longSleepIntervalMin/60)}-{Math.floor(longSleepIntervalMax/60)}分钟 |
                            批次: {filesPerBatch}个文件
                          </div>
                          <div className="text-gray-400">
                            {useRandomInterval ? '随机间隔模式' : `固定间隔模式 (取中间值: ${Math.round((downloadIntervalMin + downloadIntervalMax) / 2)}秒)`} -
                            点击修改按钮可调整下载间隔和批次设置
                          </div>
                        </div>
                      </div>

                      {/* 删除文件数据库 */}
                      <div className="border rounded-lg p-3 cursor-pointer transition-all border-red-200 hover:bg-red-50">
                        <div className="flex items-center justify-between mb-2">
                          <div className="flex items-center gap-2">
                            <Trash2 className="h-3 w-3 text-red-400" />
                            <span className="text-xs font-medium text-red-600">
                              删除文件数据库
                            </span>
                          </div>
                          <span className="text-xs text-gray-500">
                            {localFileCount}/{groupInfo?.statistics?.files?.count || '?'}
                          </span>
                        </div>
                        <AlertDialog>
                          <AlertDialogTrigger asChild>
                            <Button
                              size="sm"
                              variant="destructive"
                              className="w-full h-7 text-xs"
                              disabled={!!fileLoading}
                            >
                              {fileLoading === 'clear' ? '执行中...' : '删除数据库'}
                            </Button>
                          </AlertDialogTrigger>
                          <AlertDialogContent>
                            <AlertDialogHeader>
                              <AlertDialogTitle className="text-red-600">确认删除文件数据库</AlertDialogTitle>
                              <AlertDialogDescription className="text-red-700">
                                ⚠️ 警告：此操作将删除当前群组的所有文件数据库！
                                包括文件记录、下载状态等，此操作不可撤销。
                              </AlertDialogDescription>
                            </AlertDialogHeader>
                            <AlertDialogFooter>
                              <AlertDialogCancel>取消</AlertDialogCancel>
                              <AlertDialogAction
                                onClick={handleClearFileDatabase}
                                className="bg-red-600 hover:bg-red-700 focus:ring-red-600"
                              >
                                确认删除
                              </AlertDialogAction>
                            </AlertDialogFooter>
                          </AlertDialogContent>
                        </AlertDialog>
                      </div>


                    </div>
                  </TabsContent>
                </Tabs>



                {/* 任务状态显示 */}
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
                      {fileLoading === 'clear' && '正在删除文件数据库...'}
                    </p>
                  </div>
                )}
              </CardContent>
            </ScrollArea>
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
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPagedCrawlMode(null)}>取消</Button>
            <Button onClick={() => void handlePagedCrawl()} disabled={!!crawlLoading}>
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
            <Loader2 className="h-8 w-8 animate-spin text-amber-600" />
            <div className="text-sm font-medium text-foreground">
              正在打开「{columnsTitle || '专栏'}」
            </div>
            <div className="text-xs text-muted-foreground">加载专栏数据中…</div>
          </div>
        </div>
      )}

      </div>
  );
}
