'use client';

import { useState, useEffect, useMemo, useRef } from 'react';
import { useRouter } from 'next/navigation';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import IndeterminateProgress from './IndeterminateProgress';
import { MessageSquare, Crown, RefreshCw, Trash2, Loader2, Upload, HardDrive, Globe2, Search, Users, AlertTriangle } from 'lucide-react';
import { apiClient, Group, GroupStats } from '@/lib/api';
import { toast } from 'sonner';
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger } from '@/components/ui/alert-dialog';
import { cn } from '@/lib/utils';
import SafeImage from './SafeImage';
import '../styles/group-selector.css';

interface GroupSelectorProps {
  // 选中群组后的回调；当前组件直接使用 router.push 进行导航，因此此回调可选保留以兼容上游用法。
  onGroupSelected?: (group: Group) => void;
}

type SourceFilter = 'all' | 'account' | 'local';
type DeleteGroupResponse = {
  message?: string;
};

export default function GroupSelector({ onGroupSelected }: GroupSelectorProps) {
  const router = useRouter();
  const [groups, setGroups] = useState<Group[]>([]);
  const [groupStats, setGroupStats] = useState<Record<number, GroupStats>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [retryCount, setRetryCount] = useState(0);
  const [isRetrying, setIsRetrying] = useState(false);
  const [deletingGroups, setDeletingGroups] = useState<Set<number>>(new Set());
  const [exportingGroups, setExportingGroups] = useState<Set<number>>(new Set());
  // 当前激活的来源筛选标签
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>('all');
  // 按名称/群主搜索
  const [keyword, setKeyword] = useState('');
  // 用户点击某个群组卡片后正在跳转到详情页的群组 id；用于立即显示全屏加载遮罩
  const [navigatingTo, setNavigatingTo] = useState<{ id: number; name: string } | null>(null);
  // 是否已经有可渲染的群组数据（本地快照或上一次成功结果）；用于网络失败时避免整页报错
  const hasRenderedGroupsRef = useRef(false);

  useEffect(() => {
    loadGroups();
  }, []);

  // 监听页面可见性变化和窗口焦点，返回页面时自动刷新群组列表
  // 使用节流避免频繁刷新
  useEffect(() => {
    let lastRefresh = 0;
    const REFRESH_INTERVAL = 5000; // 最少间隔 5 秒

    const maybeRefresh = () => {
      // 用户从详情页返回时，重置导航中遮罩状态，避免遮罩残留
      setNavigatingTo(null);

      const now = Date.now();
      if (now - lastRefresh > REFRESH_INTERVAL) {
        lastRefresh = now;
        loadGroups(0);
      }
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        maybeRefresh();
      }
    };
    const handleFocus = () => {
      maybeRefresh();
    };
    // pageshow 在浏览器使用 BFCache 恢复页面时触发（visibilitychange 不会触发），
    // 这里也一并处理，保证从详情页回退时遮罩一定被清除。
    const handlePageShow = () => {
      setNavigatingTo(null);
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    window.addEventListener('focus', handleFocus);
    window.addEventListener('pageshow', handlePageShow);
    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      window.removeEventListener('focus', handleFocus);
      window.removeEventListener('pageshow', handlePageShow);
    };
  }, []);

  // 按来源对群组分类。一个群可能同时存在于账号侧与本地（source: "account|local"），
  // 此时它既算"网络"也算"本地"。
  // 注意：所有 useMemo 必须在任何条件 return 之前调用，否则 React 会在加载/正常渲染之间
  // 改变 hook 顺序，触发 "change in the order of Hooks" 报错。

  // 排序规则：网络群组（当前账号可访问，包含 source 中含 'account' 或 source 为空的）优先；
  // 仅本地存在的群组排后面；同优先级内保持原有顺序（来自后端的次序）。
  const sortedGroups = useMemo(() => {
    const hasAccount = (g: Group) => !g.source || g.source.includes('account');
    return [...groups].sort((a, b) => {
      const aAcc = hasAccount(a);
      const bAcc = hasAccount(b);
      if (aAcc === bAcc) return 0;
      return aAcc ? -1 : 1;
    });
  }, [groups]);

  const accountGroups = useMemo(
    () => sortedGroups.filter((g) => !g.source || g.source.includes('account')),
    [sortedGroups]
  );
  const localGroups = useMemo(
    () => sortedGroups.filter((g) => g.source && g.source.includes('local')),
    [sortedGroups]
  );
  // 根据来源标签 + 搜索词过滤群组
  const filteredGroups = useMemo(() => {
    const base = sourceFilter === 'account'
      ? accountGroups
      : sourceFilter === 'local'
        ? localGroups
        : sortedGroups;
    const q = keyword.trim().toLowerCase();
    if (!q) return base;
    return base.filter((g) =>
      g.name.toLowerCase().includes(q) ||
      (g.owner?.name || '').toLowerCase().includes(q) ||
      String(g.group_id).includes(q)
    );
  }, [sourceFilter, sortedGroups, accountGroups, localGroups, keyword]);

  // 顶部概览：全部来自已加载的群组数据，不额外发请求
  const overview = useMemo(() => {
    const totalStorageBytes = groups.reduce((sum, g) => sum + (g.size_bytes || 0), 0);
    const totalTopics = Object.values(groupStats).reduce((sum, s) => sum + (s.topics_count || 0), 0);
    const now = new Date();
    const oneMonthFromNow = new Date(now);
    oneMonthFromNow.setMonth(now.getMonth() + 1);
    let attentionCount = 0;
    groups.forEach((g) => {
      if (g.type === 'pay' && g.status === 'expired') {
        attentionCount += 1;
        return;
      }
      if (g.expiry_time) {
        const expiry = new Date(g.expiry_time);
        if (expiry > now && expiry <= oneMonthFromNow) attentionCount += 1;
      }
    });
    return { totalStorageBytes, totalTopics, attentionCount };
  }, [groups, groupStats]);

  const loadGroups = async (currentRetryCount = 0) => {
    // 已有可渲染数据时做「静默刷新」，不要用 loading 全屏遮住现有卡片
    const softRefresh = hasRenderedGroupsRef.current;
    try {
      if (currentRetryCount === 0) {
        if (!softRefresh) setLoading(true);
        setError(null);
        setRetryCount(0);
        setIsRetrying(false);
      } else {
        setIsRetrying(true);
        setRetryCount(currentRetryCount);
      }

      // 本地优先：先用纯本地目录群把列表画出来（毫秒级，不触发账号探测）。
      // 完整列表可能因 Cookie 失效要等 1~10s，先渲染本地数据避免整页空白。
      if (currentRetryCount === 0 && !softRefresh) {
        try {
          const localData = await apiClient.getLocalGroups();
          if (localData?.groups?.length) {
            hasRenderedGroupsRef.current = true;
            setGroups(localData.groups);
            setLoading(false);
          }
        } catch (localErr) {
          console.warn('读取本地群列表失败，等待完整列表:', localErr);
        }
      }

      const data = await apiClient.getGroups();

      // 检查返回数据（允许为空，显示空态，不再抛错）
      // 但静默刷新时若网络侧返回空列表（例如远端全失败），不要用空数组覆盖已渲染的本地卡片
      if (!data?.groups?.length && softRefresh) {
        console.warn('完整群组列表返回为空，保留当前已渲染数据');
        setRetryCount(0);
        setIsRetrying(false);
        setLoading(false);
        return;
      }

      setGroups(data.groups);
      hasRenderedGroupsRef.current = true;

      // 注：原本会为每个群组拉取 /v3/users/self 信息，但该数据未在本组件渲染中使用，
      // 同时会导致每次进入首页都为 N 个群组各发一次 self 请求，徒增后端负担
      // 并使账号管理页切换变慢。已删除此预热逻辑——
      // 如需此信息，请在真正展示它的页面（如群组详情页）按需获取。

      // 加载每个群组的统计信息
      const statsPromises = data.groups.map(async (group: Group) => {
        try {
          const stats = await apiClient.getGroupStats(group.group_id);
          return { groupId: group.group_id, stats };
        } catch (error) {
          console.warn(`获取群组 ${group.group_id} 统计信息失败:`, error);
          return { groupId: group.group_id, stats: null };
        }
      });

      const statsResults = await Promise.all(statsPromises);
      const statsMap: Record<number, GroupStats> = {};
      statsResults.forEach(({ groupId, stats }) => {
        if (stats) {
          statsMap[groupId] = stats;
        }
      });
      setGroupStats(statsMap);

      // 成功获取数据，重置状态
      setError(null);
      setRetryCount(0);
      setIsRetrying(false);
      setLoading(false);

    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : '加载群组列表失败';

      // 已经渲染出群组（本地快照或上一次成功结果）时，网络侧的临时失败不该把整页替换成错误页
      if (hasRenderedGroupsRef.current) {
        console.warn('完整群组列表获取失败，继续使用本地/已有数据:', errorMessage);
        setError(null);
        setRetryCount(0);
        setIsRetrying(false);
        setLoading(false);
        return;
      }

      // 如果是API保护机制导致的错误，持续重试
      if (errorMessage.includes('未知错误') || errorMessage.includes('空数据') || errorMessage.includes('反爬虫')) {
        const nextRetryCount = currentRetryCount + 1;
        const delay = Math.min(1000 + (nextRetryCount * 500), 5000); // 递增延迟，最大5秒

        console.log(`群组列表加载失败，正在重试 (第${nextRetryCount}次)...`);

        setTimeout(() => {
          loadGroups(nextRetryCount);
        }, delay);
        return;
      }

      // 其他错误，停止重试
      setError(errorMessage);
      setIsRetrying(false);
      setLoading(false);
    }
  };



  // 当筛选后的群组列表变化时，预取详情页路由的 JS chunk，
  // 减少首次点击时的"白屏等待"时间。Next.js 的 router.prefetch 是幂等的，重复调用代价很低。
  useEffect(() => {
    if (filteredGroups.length === 0) return;
    // 仅预取前 24 个，避免极端情况下一次性发太多请求
    filteredGroups.slice(0, 24).forEach((g) => {
      try {
        router.prefetch(`/group?groupId=${g.group_id}`);
      } catch {
        // prefetch 失败不影响功能
      }
    });
  }, [filteredGroups, router]);

  // 点击群组卡片后立即显示加载遮罩，并跳转到详情页。
  // 这样即使详情页本身首次加载较慢，用户也能立即看到反馈。
  const handleSelectGroup = (group: Group) => {
    if (navigatingTo) return; // 防止重复点击
    onGroupSelected?.(group);
    setNavigatingTo({ id: group.group_id, name: group.name });
    router.push(`/group?groupId=${group.group_id}`);
  };

  const handleRefresh = async () => {
    try {
      await apiClient.refreshLocalGroups();
      await loadGroups(0);
      toast.success('已刷新本地群目录');
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(`刷新失败: ${msg}`);
    }
  };

  const handleDeleteGroup = async (groupId: number) => {
    if (deletingGroups.has(groupId)) return;
    setDeletingGroups((prev) => new Set(prev).add(groupId));
    try {
      const res = await apiClient.deleteGroup(groupId) as DeleteGroupResponse;
      const msg = res.message || '已删除';
      toast.success(msg);
      await loadGroups(0);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(`删除失败: ${msg}`);
    } finally {
      setDeletingGroups((prev) => {
        const s = new Set(prev);
        s.delete(groupId);
        return s;
      });
    }
  };

  const formatBytes = (bytes?: number) => {
    if (!bytes || bytes <= 0) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let value = bytes;
    let index = 0;
    while (value >= 1024 && index < units.length - 1) {
      value /= 1024;
      index += 1;
    }
    return `${value.toFixed(value >= 10 || index === 0 ? 0 : 1)} ${units[index]}`;
  };

  const triggerDownload = (url: string) => {
    window.location.href = url;
  };

  const handleExportGroup = (groupId: number) => {
    if (exportingGroups.has(groupId)) return;
    setExportingGroups((prev) => new Set(prev).add(groupId));
    triggerDownload(apiClient.getGroupExportUrl(groupId));
    window.setTimeout(() => {
      setExportingGroups((prev) => {
        const s = new Set(prev);
        s.delete(groupId);
        return s;
      });
    }, 1200);
  };

  const getGradientByType = (type: string) => {
    switch (type) {
      case 'private':
        return 'from-purple-400 to-pink-500';
      case 'public':
        return 'from-blue-400 to-cyan-500';
      default:
        return 'from-gray-400 to-gray-600';
    }
  };

  // 判断是否即将过期（过期前一个月）
  const isExpiringWithinMonth = (expiryTime?: string) => {
    if (!expiryTime) return false;
    const expiryDate = new Date(expiryTime);
    const now = new Date();
    const oneMonthFromNow = new Date();
    oneMonthFromNow.setMonth(now.getMonth() + 1);

    return expiryDate <= oneMonthFromNow && expiryDate > now;
  };

  if (loading || isRetrying) {
    return (
      <div className="flex min-h-[50vh] flex-col items-center justify-center gap-3 text-center">
        <div className="w-56"><IndeterminateProgress /></div>
        <p className="text-sm text-muted-foreground">
          {isRetrying ? `正在重试... (第${retryCount}次)` : '正在加载群组列表...'}
        </p>
        {isRetrying && (
          <p className="text-xs text-muted-foreground/70">检测到 API 防护机制，正在自动重试获取数据</p>
        )}
      </div>
    );
  }

  if (error) {
    return (
      <Card className="mx-auto max-w-md">
        <CardHeader>
          <CardTitle className="text-destructive">加载失败</CardTitle>
          <CardDescription>无法获取群组列表</CardDescription>
        </CardHeader>
        <CardContent>
          <p className="mb-4 text-sm text-muted-foreground">{error}</p>
          <Button onClick={() => loadGroups(0)} className="w-full">
            重试
          </Button>
        </CardContent>
      </Card>
    );
  }

  // 渲染单个群组卡片，避免重复代码
  const renderGroupCard = (group: Group) => {
    const stats = groupStats[group.group_id];
    const hasAccount = !group.source || group.source.includes('account');
    const hasLocal = !!group.source && group.source.includes('local');
    const storageSize = group.size_bytes || 0;

    const isNavigating = navigatingTo?.id === group.group_id;

    return (
      <div
        key={group.group_id}
        className={cn(
          'group-card cursor-pointer bg-card border border-border rounded-xl hover:border-primary/40 transition-colors overflow-hidden w-full relative',
          isNavigating && 'opacity-80'
        )}
        onClick={() => handleSelectGroup(group)}
      >
        {/* 群组封面：紧凑比例，减少空白 */}
        <div className="relative w-full aspect-[16/9] border-b border-border">
          <SafeImage
            src={group.background_url}
            alt={group.name}
            className="w-full h-full object-cover"
            fallbackClassName="w-full h-full bg-gradient-to-br"
            fallbackText={group.name.slice(0, 2)}
            fallbackGradient={getGradientByType(group.type)}
          />
          {/* 封面左上角来源标签 */}
          <div className="absolute left-2 top-2 flex items-center gap-1">
            {hasAccount && (
              <Badge variant="outline" className="bg-background/85 text-[10px] px-1.5 py-0 h-5 font-normal backdrop-blur">
                网络
              </Badge>
            )}
            {hasLocal && (
              <Badge variant="outline" className="bg-background/85 text-[10px] px-1.5 py-0 h-5 font-normal text-primary border-primary/40 backdrop-blur">
                本地
              </Badge>
            )}
          </div>
        </div>

        {/* 内容区域 */}
        <div className="p-3">
          {/* 名称 + 话题数 */}
          <div className="flex items-start justify-between gap-2">
            <h3 className="text-sm font-semibold text-foreground line-clamp-1" title={group.name}>
              {group.name}
            </h3>
            {stats && (
              <span className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground" title="话题数">
                <MessageSquare className="h-3 w-3" />
                {stats.topics_count || 0}
              </span>
            )}
          </div>

          {/* 群主 + 付费状态 */}
          <div className="mt-1.5 flex items-center justify-between gap-2 text-xs text-muted-foreground">
            <div className="flex min-w-0 items-center gap-1">
              {group.owner && (
                <>
                  <Crown className="h-3 w-3 shrink-0" />
                  <span className="truncate">{group.owner.name}</span>
                </>
              )}
            </div>
            {hasAccount && (group.type === 'pay' ? (
              group.status === 'expired' ? (
                <Badge variant="destructive" className="shrink-0 px-1.5 py-0 h-5 text-[10px]">已过期</Badge>
              ) : isExpiringWithinMonth(group.expiry_time) ? (
                <Badge variant="outline" className="shrink-0 px-1.5 py-0 h-5 text-[10px] text-yellow-600 border-yellow-200">即将过期</Badge>
              ) : (
                <Badge
                  variant="outline"
                  className={cn(
                    'shrink-0 px-1.5 py-0 h-5 text-[10px] font-normal',
                    group.is_trial ? 'text-purple-600 border-purple-200' : 'text-green-600 border-green-200'
                  )}
                >
                  {group.is_trial ? '试用' : '付费'}
                </Badge>
              )
            ) : (
              group.type !== 'local' && (
                <Badge variant="outline" className="shrink-0 px-1.5 py-0 h-5 text-[10px] font-normal text-muted-foreground">免费</Badge>
              )
            ))}
          </div>

          {/* 底部：存储 + 操作 */}
          <div className="mt-2.5 flex items-center justify-between border-t border-border/70 pt-2">
            <div className="flex items-center gap-1 text-[11px] text-muted-foreground" title={`本地存储占用：${formatBytes(storageSize)}`}>
              <HardDrive className="h-3 w-3 shrink-0" />
              <span className="truncate">{formatBytes(storageSize)}</span>
            </div>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  handleExportGroup(group.group_id);
                }}
                className="p-1.5 rounded-md text-muted-foreground/70 hover:text-primary hover:bg-primary/10 transition-colors"
                title="导出社群数据"
                disabled={exportingGroups.has(group.group_id)}
              >
                {exportingGroups.has(group.group_id) ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Upload className="h-3.5 w-3.5" />
                )}
              </button>
              <AlertDialog>
                <AlertDialogTrigger asChild>
                  <button
                    type="button"
                    onClick={(e) => { e.stopPropagation(); }}
                    className="p-1.5 rounded-md text-muted-foreground/70 hover:text-destructive hover:bg-destructive/10 transition-colors"
                    title="删除本地数据"
                    disabled={deletingGroups.has(group.group_id)}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </AlertDialogTrigger>
                <AlertDialogContent onClick={(e) => e.stopPropagation()}>
                  <AlertDialogHeader>
                    <AlertDialogTitle className="text-destructive">确认删除该社群的本地数据</AlertDialogTitle>
                    <AlertDialogDescription>
                      此操作将删除该社群的本地数据库、下载文件与图片缓存，不会影响账号对该社群的访问权限。操作不可恢复。
                    </AlertDialogDescription>
                  </AlertDialogHeader>
                  <AlertDialogFooter>
                    <AlertDialogCancel onClick={(e) => e.stopPropagation()}>取消</AlertDialogCancel>
                    <AlertDialogAction
                      className="bg-destructive text-white hover:bg-destructive/90 focus-visible:ring-destructive/30"
                      onClick={(e) => {
                        e.stopPropagation();
                        handleDeleteGroup(group.group_id);
                      }}
                    >
                      确认删除
                    </AlertDialogAction>
                  </AlertDialogFooter>
                </AlertDialogContent>
              </AlertDialog>
            </div>
          </div>
        </div>
      </div>
    );
  };

  // 顶部筛选标签按钮
  const filterTags: { key: SourceFilter; label: string; count: number }[] = [
    { key: 'all', label: '全部', count: groups.length },
    { key: 'account', label: '网络群组', count: accountGroups.length },
    { key: 'local', label: '本地群组', count: localGroups.length },
  ];

  return (
    <div className="space-y-4">
      {/* 概览卡片：用已加载的群组/统计数据填充顶部空间，点选可快速切换来源 */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {[
          {
            key: 'all' as SourceFilter,
            label: '已接入群组',
            value: groups.length,
            hint: `话题 ${overview.totalTopics}`,
            icon: Users,
            tone: 'bg-primary/10 text-primary',
          },
          {
            key: 'account' as SourceFilter,
            label: '网络群组',
            value: accountGroups.length,
            hint: accountGroups.length ? '账号可访问' : '尚未同步账号社群',
            icon: Globe2,
            tone: 'bg-sky-500/10 text-sky-600',
          },
          {
            key: 'local' as SourceFilter,
            label: '本地群组',
            value: localGroups.length,
            hint: `本地存储 ${formatBytes(overview.totalStorageBytes)}`,
            icon: HardDrive,
            tone: 'bg-emerald-500/10 text-emerald-600',
          },
          {
            key: null,
            label: '状态提醒',
            value: overview.attentionCount,
            hint: overview.attentionCount ? '过期或即将到期' : '订阅状态正常',
            icon: AlertTriangle,
            tone: overview.attentionCount ? 'bg-amber-500/10 text-amber-600' : 'bg-muted text-muted-foreground',
          },
        ].map((item) => {
          const Icon = item.icon;
          const active = item.key !== null && sourceFilter === item.key;
          const content = (
            <>
              <span className={cn('flex h-9 w-9 shrink-0 items-center justify-center rounded-lg', item.tone)}>
                <Icon className="h-4 w-4" />
              </span>
              <span className="min-w-0">
                <span className="block text-[11px] text-muted-foreground">{item.label}</span>
                <span className="block text-lg font-semibold leading-tight text-foreground">{item.value}</span>
                <span className="block truncate text-[10px] text-muted-foreground">{item.hint}</span>
              </span>
            </>
          );
          return item.key ? (
            <button
              key={item.label}
              type="button"
              onClick={() => setSourceFilter(item.key as SourceFilter)}
              className={cn(
                'flex items-center gap-3 rounded-xl border bg-card p-3 text-left transition-colors',
                active ? 'border-primary/50 ring-1 ring-primary/20' : 'border-border hover:border-primary/30'
              )}
            >
              {content}
            </button>
          ) : (
            <div key={item.label} className="flex items-center gap-3 rounded-xl border border-border bg-card p-3">
              {content}
            </div>
          );
        })}
      </div>

      {/* 工具栏：搜索 + 筛选 + 数量 + 刷新 */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-1 flex-wrap items-center gap-2">
          <div className="relative min-w-[200px] flex-1 sm:max-w-[280px]">
            <Search className="absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
            <input
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="搜索社群名称 / 群主 / ID"
              className="h-8 w-full rounded-lg border border-border bg-card pl-9 pr-8 text-xs outline-none placeholder:text-muted-foreground focus:border-primary/40"
            />
            {keyword && (
              <button
                type="button"
                onClick={() => setKeyword('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-xs text-muted-foreground hover:text-foreground"
                aria-label="清除搜索"
              >
                ×
              </button>
            )}
          </div>
          {filterTags.map((tag) => {
            const active = sourceFilter === tag.key;
            return (
              <button
                key={tag.key}
                type="button"
                onClick={() => setSourceFilter(tag.key)}
                className={cn(
                  'inline-flex items-center gap-1.5 h-8 px-3 rounded-lg border text-xs font-medium transition-colors',
                  active
                    ? 'bg-primary/10 text-primary border-primary/30'
                    : 'bg-card text-foreground border-border hover:border-primary/30 hover:bg-accent'
                )}
              >
                <span>{tag.label}</span>
                <span
                  className={cn(
                    'inline-flex items-center justify-center min-w-[1.25rem] h-4 px-1 rounded-md text-[10px]',
                    active ? 'bg-primary/20 text-primary' : 'bg-muted text-muted-foreground'
                  )}
                >
                  {tag.count}
                </span>
              </button>
            );
          })}
        </div>
        <div className="flex items-center gap-2">
          <span className="text-xs text-muted-foreground">
            显示 {filteredGroups.length} / {groups.length} 个群组
          </span>
          <Button variant="outline" size="sm" onClick={handleRefresh} className="flex items-center gap-2">
            <RefreshCw className="h-4 w-4" />
            刷新本地群
          </Button>
        </div>
      </div>

      {/* 群组网格 */}
      {filteredGroups.length === 0 ? (
        <Card className="mx-auto max-w-md">
          <CardContent className="pt-6">
            <p className="text-center text-sm text-muted-foreground">
              {keyword.trim()
                ? `没有匹配「${keyword.trim()}」的社群，试试其他关键词或清除筛选`
                : sourceFilter === 'account'
                ? '暂无可访问的网络群组，请先在账号管理中添加或更新 Cookie'
                : sourceFilter === 'local'
                ? '暂无本地群组，请先执行采集或从旧版本迁移数据'
                : '暂无群组，请先添加账号或采集本地数据'}
            </p>
          </CardContent>
        </Card>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {filteredGroups.map(renderGroupCard)}
        </div>
      )}

      {/* 全屏导航加载遮罩：点击群组卡片后立即显示，给用户即时反馈，
          避免详情页首屏 chunk 下载或后端 /api/groups 请求时出现"无反应"的错觉。 */}
      {navigatingTo && (
        <div
          role="status"
          aria-live="polite"
          className="fixed inset-0 z-50 flex items-center justify-center bg-background/70 backdrop-blur-sm"
        >
          <div className="flex flex-col items-center gap-3 px-6 py-5 rounded-xl border border-border bg-card shadow-lg">
            <Loader2 className="h-8 w-8 animate-spin text-primary" />
            <div className="text-sm font-medium text-foreground">
              正在打开「{navigatingTo.name}」
            </div>
            <div className="text-xs text-muted-foreground">加载社群数据中…</div>
          </div>
        </div>
      )}
    </div>
  );
}
