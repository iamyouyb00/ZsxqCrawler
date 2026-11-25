'use client';

import Link from 'next/link';
import { useState, useEffect } from 'react';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Progress } from '@/components/ui/progress';
import { CalendarClock, FileText, FolderOpen } from 'lucide-react';

import { apiClient, DatabaseStats, Group } from '@/lib/api';
import CrawlPanel from '@/components/CrawlPanel';
import FilePanel from '@/components/FilePanel';
import DataPanel from '@/components/DataPanel';
import TaskPanel from '@/components/TaskPanel';
import ConfigPanel from '@/components/ConfigPanel';
import GroupSelector from '@/components/GroupSelector';
import AccountPanel from '@/components/AccountPanel';
import ProductShell from '@/components/ProductShell';

export default function Home() {
  const [stats, setStats] = useState<DatabaseStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedGroup, setSelectedGroup] = useState<Group | null>(null);

  useEffect(() => {
    loadStats();
  }, []);



  const loadStats = async () => {
    try {
      setLoading(true);
      const data = await apiClient.getDatabaseStats();
      setStats(data);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载统计信息失败');
    } finally {
      setLoading(false);
    }
  };

  const refreshStats = () => {
    loadStats();
  };



  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <div className="text-center">
          <Progress value={undefined} className="w-64 mb-4" />
          <p className="text-muted-foreground">加载中...</p>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <Card className="w-96">
          <CardHeader>
            <CardTitle className="text-red-600">连接错误</CardTitle>
            <CardDescription>无法连接到后端API服务</CardDescription>
          </CardHeader>
          <CardContent>
            <p className="text-sm text-muted-foreground mb-4">{error}</p>
            <Button onClick={loadStats} className="w-full">
              重试连接
            </Button>
          </CardContent>
        </Card>
      </div>
    );
  }

  // 检查是否已配置
  if (stats && stats.configured === false && !stats.has_local_data) {
    return <ConfigPanel onConfigSaved={loadStats} />;
  }

  // 如果已配置或已有本地导入数据但未选择群组，显示群组选择界面
  if (stats && (stats.configured !== false || stats.has_local_data) && !selectedGroup) {
    return <GroupSelector onGroupSelected={setSelectedGroup} />;
  }

  return (
    <ProductShell
      title="工作台"
      description={`当前群组：${selectedGroup?.name || '未选择'} · 数据采集、文件下载与任务状态`}
      actions={
        <>
          <Button asChild variant="outline" size="sm">
            <Link href="/console">概览页</Link>
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setSelectedGroup(null)}
            className="flex items-center gap-2"
          >
            切换群组
          </Button>
        </>
      }
    >
      <div className="space-y-5">
        {selectedGroup && (
          <Card>
            <CardContent className="flex flex-wrap items-center gap-4 py-4">
              {selectedGroup.background_url && (
                <img
                  src={selectedGroup.background_url}
                  alt={selectedGroup.name}
                  className="h-12 w-12 rounded-lg border border-border object-cover"
                />
              )}
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-lg font-semibold">{selectedGroup.name}</h2>
                  <Badge variant="secondary">{selectedGroup.type}</Badge>
                  <Badge variant="outline">ID: {selectedGroup.group_id}</Badge>
                </div>
                <p className="mt-1 text-xs text-muted-foreground">
                  {selectedGroup.owner ? `群主：${selectedGroup.owner.name}` : '本地数据群组'}
                </p>
              </div>
              {selectedGroup.statistics && (
                <div className="flex gap-6 text-center">
                  <div>
                    <div className="text-base font-semibold">{selectedGroup.statistics.members?.count || 0}</div>
                    <div className="text-xs text-muted-foreground">成员</div>
                  </div>
                  <div>
                    <div className="text-base font-semibold">{selectedGroup.statistics.topics?.topics_count || 0}</div>
                    <div className="text-xs text-muted-foreground">话题</div>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>
        )}

        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          <Card>
            <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
              <CardTitle className="text-sm font-medium">本地话题</CardTitle>
              <FileText className="h-4 w-4 text-muted-foreground" />
            </CardHeader>
            <CardContent>
              <div className="text-2xl font-semibold">{stats?.topic_database.timestamp_info.total_topics || 0}</div>
              <p className="mt-1 text-xs text-muted-foreground">
                {stats?.topic_database.timestamp_info.has_data ? '话题库已有数据' : '暂无数据'}
              </p>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
              <CardTitle className="text-sm font-medium">文件信息</CardTitle>
              <FolderOpen className="h-4 w-4 text-muted-foreground" />
            </CardHeader>
            <CardContent>
              <div className="text-2xl font-semibold">{stats?.file_database.stats.files || 0}</div>
              <p className="mt-1 text-xs text-muted-foreground">已收集文件信息</p>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
              <CardTitle className="text-sm font-medium">数据时间范围</CardTitle>
              <CalendarClock className="h-4 w-4 text-muted-foreground" />
            </CardHeader>
            <CardContent>
              {stats?.topic_database.timestamp_info.has_data ? (
                <div className="space-y-1 text-sm">
                  <div className="font-medium">{stats.topic_database.timestamp_info.oldest_timestamp}</div>
                  <div className="text-muted-foreground">至</div>
                  <div className="font-medium">{stats.topic_database.timestamp_info.newest_timestamp}</div>
                </div>
              ) : (
                <div className="text-sm text-muted-foreground">暂无数据</div>
              )}
            </CardContent>
          </Card>
        </div>

        <Card>
          <CardContent className="p-0">
            <Tabs defaultValue="crawl" className="space-y-0">
              <TabsList className="grid h-auto w-full grid-cols-2 rounded-none border-b bg-muted/20 p-0 md:grid-cols-5">
                <TabsTrigger value="crawl" className="rounded-none py-3">采集中心</TabsTrigger>
                <TabsTrigger value="files" className="rounded-none py-3">文件下载</TabsTrigger>
                <TabsTrigger value="data" className="rounded-none py-3">数据管理</TabsTrigger>
                <TabsTrigger value="tasks" className="rounded-none py-3">任务中心</TabsTrigger>
                <TabsTrigger value="accounts" className="rounded-none py-3">账号管理</TabsTrigger>
              </TabsList>

              <div className="p-4">
                <TabsContent value="crawl" className="mt-0">
                  <CrawlPanel onStatsUpdate={refreshStats} selectedGroup={selectedGroup} />
                </TabsContent>

                <TabsContent value="files" className="mt-0">
                  <FilePanel onStatsUpdate={refreshStats} selectedGroup={selectedGroup} />
                </TabsContent>

                <TabsContent value="data" className="mt-0">
                  <DataPanel selectedGroup={selectedGroup} />
                </TabsContent>

                <TabsContent value="tasks" className="mt-0">
                  <TaskPanel />
                </TabsContent>

                <TabsContent value="accounts" className="mt-0">
                  <AccountPanel />
                </TabsContent>
              </div>
            </Tabs>
          </CardContent>
        </Card>
      </div>
    </ProductShell>
  );
}
