'use client';

import Link from 'next/link';
import { Database, FolderOpen, Wrench } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import DebugSettingsDialog from '@/components/DebugSettingsDialog';
import McpPromptDialog from '@/components/McpPromptDialog';
import ProductShell from '@/components/ProductShell';

export default function SettingsPage() {
  return (
    <ProductShell title="调试测试" description="连接、目录、运行参数与开发者工具">
      <div className="mb-4 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
        本页是排查与调试入口，普通使用一般不需要改动。采集节奏与下载节奏在
        <Link href="/collection" className="mx-1 font-medium underline">采集中心</Link>
        调整，开机自启在
        <Link href="/license" className="mx-1 font-medium underline">授权与关于</Link>
        页的「系统集成」卡片设置。
      </div>

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Wrench className="h-4 w-4" />连接与运行参数</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">直接编辑 Cookie、命令行群组 ID、下载目录、数据库路径与底层请求延迟。</p>
            <DebugSettingsDialog />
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
          <CardHeader><CardTitle className="flex items-center gap-2"><Database className="h-4 w-4" />开发者工具</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <p className="text-sm text-muted-foreground">MCP 提示词等开发者能力集中放置，普通用户可忽略。</p>
            <McpPromptDialog compact />
          </CardContent>
        </Card>
      </div>
    </ProductShell>
  );
}
