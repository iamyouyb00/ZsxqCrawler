'use client';

import { useState, useEffect } from 'react';
import { toast } from 'sonner';
import { History, Loader2, Pause, Play, Square } from 'lucide-react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Progress } from '@/components/ui/progress';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { apiClient, Group, Task } from '@/lib/api';
import TaskHistoryDialog from '@/components/TaskHistoryDialog';

export default function TaskPanel() {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [groups, setGroups] = useState<Group[]>([]);
  const [loading, setLoading] = useState(false);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [actionTaskId, setActionTaskId] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);

  useEffect(() => {
    loadTasks();
    apiClient.getGroups().then((res) => setGroups(res.groups || [])).catch(() => undefined);
  }, []);

  useEffect(() => {
    if (!autoRefresh) return;
    const interval = setInterval(() => loadTasks(false), 3000);
    return () => clearInterval(interval);
  }, [autoRefresh]);

  const loadTasks = async (showLoading: boolean = true) => {
    try {
      if (showLoading) setLoading(true);
      const data = await apiClient.getTasks();
      setTasks(data.sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime()));
    } catch (error) {
      console.error('加载任务列表失败:', error);
    } finally {
      if (showLoading) setLoading(false);
    }
  };

  const runAction = async (taskId: string, action: 'pause' | 'resume' | 'stop') => {
    setActionTaskId(taskId);
    try {
      if (action === 'pause') await apiClient.pauseTask(taskId);
      else if (action === 'resume') await apiClient.resumeTask(taskId);
      else await apiClient.stopTask(taskId);
      toast.success(action === 'pause' ? '已请求暂停任务' : action === 'resume' ? '任务已继续' : '已请求停止任务');
      await loadTasks(false);
    } catch (err) {
      toast.error(`操作失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setActionTaskId(null);
    }
  };

  const getGroupLabel = (task: Task) => {
    if (!task.group_id) return '-';
    const id = String(task.group_id);
    if (id.includes(' ')) return id; // 多群汇总文案，如 "3 个群组"
    const group = groups.find((g) => String(g.group_id) === id);
    return group ? `${group.name}` : id;
  };

  const getStatusBadge = (status: string) => {
    switch (status) {
      case 'pending':
        return <Badge variant="secondary">⏳ 等待中</Badge>;
      case 'running':
        return <Badge className="bg-blue-100 text-blue-800">🔄 运行中</Badge>;
      case 'paused':
        return <Badge className="bg-amber-100 text-amber-800">⏸️ 已暂停</Badge>;
      case 'completed':
        return <Badge className="bg-green-100 text-green-800">✅ 已完成</Badge>;
      case 'failed':
        return <Badge className="bg-red-100 text-red-800">❌ 失败</Badge>;
      case 'cancelled':
        return <Badge variant="secondary">⏹ 已停止</Badge>;
      default:
        return <Badge variant="secondary">{status}</Badge>;
    }
  };

  const getTaskTypeLabel = (type: string) => {
    switch (type) {
      case 'crawl_latest':
      case 'crawl_latest_until_complete':
        return '🆕 获取最新记录';
      case 'crawl_historical':
        return '📚 增量爬取历史';
      case 'crawl_all':
        return '🔄 全量爬取';
      case 'crawl_incremental':
        return '📚 增量采集';
      case 'crawl_time_range':
        return '🗓️ 按时间区间爬取';
      case 'collect_files':
        return '📋 收集文件列表';
      case 'download_files':
        return '⬇️ 下载文件';
      case 'scheduled_cycle':
        return '⏰ 定时采集+下载';
      case 'image_backfill':
        return '🖼️ 图片入库';
      case 'pdf_export':
        return '📄 PDF 导出';
      default:
        return type;
    }
  };

  const formatDate = (dateString: string) => {
    return new Date(dateString).toLocaleString('zh-CN');
  };

  const formatDuration = (startTime: string, endTime?: string) => {
    const start = new Date(startTime).getTime();
    const end = endTime ? new Date(endTime).getTime() : Date.now();
    const duration = Math.max(0, Math.floor((end - start) / 1000));

    if (duration < 60) return `${duration}秒`;
    if (duration < 3600) return `${Math.floor(duration / 60)}分${duration % 60}秒`;
    return `${Math.floor(duration / 3600)}小时${Math.floor((duration % 3600) / 60)}分`;
  };

  const getRunningTasks = () => tasks.filter((task) => task.status === 'running');
  const getCompletedTasks = () => tasks.filter((task) => task.status === 'completed');
  const getFailedTasks = () => tasks.filter((task) => task.status === 'failed');

  const renderActionIcons = (task: Task) => {
    const busy = actionTaskId === task.task_id;
    const isRunning = task.status === 'running';
    const isPaused = task.status === 'paused';
    const canStop = isRunning || isPaused || task.status === 'pending';
    return (
      <div className="flex items-center gap-1">
        {isRunning ? (
          <Button
            variant="ghost"
            size="icon"
            className="h-7 w-7 text-blue-600"
            title="进行中，点击暂停"
            disabled={busy}
            onClick={() => void runAction(task.task_id, 'pause')}
          >
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Pause className="h-4 w-4" />}
          </Button>
        ) : isPaused ? (
          <Button
            variant="ghost"
            size="icon"
            className="h-7 w-7 text-amber-600"
            title="已暂停，点击继续"
            disabled={busy}
            onClick={() => void runAction(task.task_id, 'resume')}
          >
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
          </Button>
        ) : (
          <span className="inline-flex h-7 w-7 items-center justify-center text-muted-foreground/50" title="开始（状态提示）">
            <Play className="h-4 w-4" />
          </span>
        )}
        {canStop ? (
          <Button
            variant="ghost"
            size="icon"
            className="h-7 w-7 text-destructive"
            title="停止任务"
            disabled={busy}
            onClick={() => void runAction(task.task_id, 'stop')}
          >
            <Square className="h-3.5 w-3.5" />
          </Button>
        ) : (
          <span className="inline-flex h-7 w-7 items-center justify-center text-muted-foreground/50" title="停止（状态提示）">
            <Square className="h-3.5 w-3.5" />
          </span>
        )}
      </div>
    );
  };

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">总任务数</CardTitle>
            <Badge variant="secondary">📊</Badge>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{tasks.length}</div>
            <p className="text-xs text-muted-foreground">所有任务</p>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">运行中</CardTitle>
            <Badge variant="secondary" className="bg-blue-100 text-blue-800">🔄</Badge>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold text-blue-600">{getRunningTasks().length}</div>
            <p className="text-xs text-muted-foreground">正在执行</p>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">已完成</CardTitle>
            <Badge variant="secondary" className="bg-green-100 text-green-800">✅</Badge>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold text-green-600">{getCompletedTasks().length}</div>
            <p className="text-xs text-muted-foreground">执行成功</p>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">失败</CardTitle>
            <Badge variant="secondary" className="bg-red-100 text-red-800">❌</Badge>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold text-red-600">{getFailedTasks().length}</div>
            <p className="text-xs text-muted-foreground">需要处理</p>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <div className="flex items-center justify-between">
            <div>
              <CardTitle>任务列表</CardTitle>
              <CardDescription>查看任务所属社群、执行状态、结果与操作</CardDescription>
            </div>
            <div className="flex gap-2">
              <Button variant="outline" size="sm" onClick={() => setHistoryOpen(true)}>
                <History className="h-4 w-4 mr-1" />历史日志
              </Button>
              <Button variant="outline" size="sm" onClick={() => setAutoRefresh(!autoRefresh)}>
                {autoRefresh ? '🔄 自动刷新' : '⏸️ 手动刷新'}
              </Button>
              <Button variant="outline" size="sm" onClick={() => void loadTasks()} disabled={loading}>
                {loading ? '刷新中...' : '立即刷新'}
              </Button>
            </div>
          </div>
        </CardHeader>
        <CardContent>
          {tasks.length === 0 ? (
            <div className="text-center py-8 text-muted-foreground">暂无任务记录</div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>任务类型</TableHead>
                  <TableHead>所属社群</TableHead>
                  <TableHead>状态</TableHead>
                  <TableHead>消息</TableHead>
                  <TableHead>创建时间</TableHead>
                  <TableHead>耗时</TableHead>
                  <TableHead>结果</TableHead>
                  <TableHead>操作</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {tasks.map((task) => (
                  <TableRow key={task.task_id}>
                    <TableCell>
                      <div className="font-medium">{getTaskTypeLabel(task.type)}</div>
                      <div className="text-xs text-muted-foreground">{task.task_id}</div>
                    </TableCell>
                    <TableCell className="max-w-40">
                      <div className="truncate" title={task.group_id || ''}>{getGroupLabel(task)}</div>
                    </TableCell>
                    <TableCell>{getStatusBadge(task.status)}</TableCell>
                    <TableCell className="max-w-md">
                      <div className="truncate" title={task.message}>{task.message}</div>
                    </TableCell>
                    <TableCell>{formatDate(task.created_at)}</TableCell>
                    <TableCell>{formatDuration(task.created_at, task.status === 'running' || task.status === 'paused' ? undefined : task.updated_at)}</TableCell>
                    <TableCell>
                      {task.result ? (
                        <div className="text-xs">
                          {task.result.new_topics ? <div>新增: {task.result.new_topics}</div> : null}
                          {task.result.updated_topics ? <div>更新: {task.result.updated_topics}</div> : null}
                          {task.result.downloaded_files ? <div>下载: {task.result.downloaded_files}</div> : null}
                          {task.result.latest_topic_time_after ? <div>最新话题: {formatDate(task.result.latest_topic_time_after)}</div> : null}
                          {task.result.latest_topic_warning ? <div className="font-medium text-amber-600">{task.result.latest_topic_warning}</div> : null}
                        </div>
                      ) : <span className="text-muted-foreground">-</span>}
                    </TableCell>
                    <TableCell>{renderActionIcons(task)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {getRunningTasks().length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>运行中的任务</CardTitle>
            <CardDescription>正在执行的任务详情</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {getRunningTasks().map((task) => (
              <div key={task.task_id} className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-medium">{getTaskTypeLabel(task.type)} · {getGroupLabel(task)}</span>
                  <Badge className="bg-blue-100 text-blue-800">运行中</Badge>
                </div>
                <Progress value={undefined} className="w-full" />
                <p className="text-sm text-muted-foreground">{task.message}</p>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      <TaskHistoryDialog open={historyOpen} onOpenChange={setHistoryOpen} />
    </div>
  );
}
