'use client';

import { useState, useEffect, useCallback, useRef } from 'react';
import { toast } from 'sonner';
import { History, Loader2, Pause, Play, Square } from 'lucide-react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Progress } from '@/components/ui/progress';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { apiClient, Group, Task } from '@/lib/api';
import { getTaskProgressView, getTaskStatusLabel, getTaskTypeLabel, type TaskProgressView } from '@/lib/task-utils';
import IndeterminateProgress from '@/components/IndeterminateProgress';
import TaskHistoryDialog from '@/components/TaskHistoryDialog';
import { createSerialPoller } from '@/lib/serial-poller';

interface TaskPanelProps {
  /** 变更该值可立即刷新任务列表（如刚创建了任务） */
  refreshSignal?: number;
}

function TaskProgressBar({ progress, compact = false }: { progress: TaskProgressView; compact?: boolean }) {
  const indeterminate = progress.percent === null;
  const label = progress.detail || (indeterminate ? '任务执行中，暂无总量信息' : '准备中');

  if (compact) {
    return (
      <div className="w-28 space-y-0.5">
        {indeterminate ? (
          <IndeterminateProgress className="h-1.5" />
        ) : (
          <Progress value={progress.percent ?? 0} className="h-1.5" />
        )}
        <span className="block truncate text-[10px] text-muted-foreground">
          {indeterminate ? label : `${label ? `${label} · ` : ''}${progress.percent}%`}
        </span>
      </div>
    );
  }

  return (
    <div className="space-y-1">
      {indeterminate ? <IndeterminateProgress /> : <Progress value={progress.percent ?? 0} className="w-full" />}
      <div className="flex items-center justify-between text-xs text-muted-foreground">
        <span>{label}</span>
        <span className="font-medium text-foreground">{indeterminate ? '进行中' : `${progress.percent}%`}</span>
      </div>
    </div>
  );
}

export default function TaskPanel({ refreshSignal }: TaskPanelProps) {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [groups, setGroups] = useState<Group[]>([]);
  const [loading, setLoading] = useState(false);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [actionTaskId, setActionTaskId] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const mountedRef = useRef(true);
  const tasksGenerationRef = useRef(0);
  const actionGenerationRef = useRef(0);
  const tasksInFlightRef = useRef<Promise<void> | null>(null);
  const tasksControllerRef = useRef<AbortController | null>(null);
  const tasksSignalRef = useRef<AbortSignal | null>(null);

  const loadTasks = useCallback((showLoading: boolean = true, signal?: AbortSignal): Promise<void> => {
    if (tasksInFlightRef.current && !tasksSignalRef.current?.aborted) return tasksInFlightRef.current;
    const generation = ++tasksGenerationRef.current;
    const controller = signal ? null : new AbortController();
    const requestSignal = signal || controller!.signal;
    tasksSignalRef.current = requestSignal;
    if (controller) tasksControllerRef.current = controller;
    const isCurrent = () => mountedRef.current
      && !requestSignal.aborted
      && generation === tasksGenerationRef.current;
    const request = (async () => {
      try {
        if (showLoading) setLoading(true);
        const data = await apiClient.getTasks({ signal: requestSignal, timeoutMs: 12_000 });
        if (!isCurrent()) return;
        setTasks([...data].sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime()));
      } catch (error) {
        if (isCurrent()) console.error('加载任务列表失败:', error);
      } finally {
        if (isCurrent() && showLoading) setLoading(false);
      }
    })().finally(() => {
      if (tasksInFlightRef.current === request) tasksInFlightRef.current = null;
      if (tasksSignalRef.current === requestSignal) tasksSignalRef.current = null;
      if (controller && tasksControllerRef.current === controller) tasksControllerRef.current = null;
    });
    tasksInFlightRef.current = request;
    return request;
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      tasksControllerRef.current?.abort();
      tasksControllerRef.current = null;
      tasksGenerationRef.current += 1;
      actionGenerationRef.current += 1;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void apiClient.getGroups({ signal: controller.signal, timeoutMs: 12_000 })
      .then((res) => {
        if (!controller.signal.aborted && mountedRef.current) setGroups(res.groups || []);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!autoRefresh) {
      void loadTasks(true);
      return;
    }
    const poller = createSerialPoller({
      intervalMs: 3_000,
      task: (signal) => loadTasks(false, signal),
    });
    poller.start();
    return () => poller.stop();
  }, [autoRefresh, loadTasks]);

  // 外部创建任务后立即刷新，无需等待下一次轮询
  useEffect(() => {
    if (!refreshSignal) return;
    void loadTasks(false);
  }, [refreshSignal, loadTasks]);

  const runAction = async (taskId: string, action: 'pause' | 'resume' | 'stop') => {
    const generation = ++actionGenerationRef.current;
    const isCurrent = () => mountedRef.current && generation === actionGenerationRef.current;
    setActionTaskId(taskId);
    try {
      if (action === 'pause') await apiClient.pauseTask(taskId);
      else if (action === 'resume') await apiClient.resumeTask(taskId);
      else await apiClient.stopTask(taskId);
      if (!mountedRef.current) return;
      if (isCurrent()) {
        toast.success(action === 'pause' ? '已请求暂停任务' : action === 'resume' ? '任务已继续' : '已请求停止任务');
      }
      await loadTasks(false);
    } catch (err) {
      if (isCurrent()) toast.error(`操作失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      if (isCurrent()) setActionTaskId(null);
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
    const label = getTaskStatusLabel(status);
    switch (status) {
      case 'running':
        return <Badge className="bg-blue-100 text-blue-800">{label}</Badge>;
      case 'paused':
        return <Badge className="bg-amber-100 text-amber-800">{label}</Badge>;
      case 'completed':
        return <Badge className="bg-green-100 text-green-800">{label}</Badge>;
      case 'failed':
        return <Badge className="bg-red-100 text-red-800">{label}</Badge>;
      default:
        return <Badge variant="secondary">{label}</Badge>;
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
                {tasks.map((task) => {
                  const progress = getTaskProgressView(task);
                  const showProgress =
                    task.status === 'running' || task.status === 'pending' || task.status === 'paused';
                  return (
                  <TableRow key={task.task_id}>
                    <TableCell>
                      <div className="font-medium">{getTaskTypeLabel(task.type)}</div>
                      <div className="text-xs text-muted-foreground">{task.task_id}</div>
                    </TableCell>
                    <TableCell className="max-w-40">
                      <div className="truncate" title={task.group_id || ''}>{getGroupLabel(task)}</div>
                    </TableCell>
                    <TableCell>
                      <div className="space-y-1">
                        {getStatusBadge(task.status)}
                        {showProgress && <TaskProgressBar progress={progress} compact />}
                      </div>
                    </TableCell>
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
                  );
                })}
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
                <TaskProgressBar progress={getTaskProgressView(task)} />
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
