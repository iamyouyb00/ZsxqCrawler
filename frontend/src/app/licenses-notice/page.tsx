'use client';

import Link from 'next/link';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import ProductShell from '@/components/ProductShell';

interface NoticeItem {
  name: string;
  license: string;
  note?: string;
}

const GROUPS: Array<{ title: string; items: NoticeItem[] }> = [
  {
    title: '前端组件',
    items: [
      { name: 'React / React DOM', license: 'MIT' },
      { name: 'Next.js', license: 'MIT' },
      { name: 'Radix UI 系列', license: 'MIT' },
      { name: 'Tailwind CSS', license: 'MIT' },
      { name: 'lucide-react', license: 'ISC' },
      { name: 'sonner', license: 'MIT' },
      { name: 'class-variance-authority', license: 'Apache-2.0' },
      { name: 'clsx / tailwind-merge', license: 'MIT' },
      { name: 'yet-another-react-lightbox', license: 'MIT' },
    ],
  },
  {
    title: '构建期传递依赖（未随安装包分发）',
    items: [
      { name: 'sharp / libvips', license: 'LGPL-3.0-or-later', note: 'Next.js 可选图片优化依赖；本产品静态导出且关闭图片优化，构建产物中不含该原生模块' },
      { name: 'lightningcss', license: 'MPL-2.0', note: 'Tailwind 构建期依赖，未进入静态导出产物' },
      { name: 'axe-core', license: 'MPL-2.0', note: 'Lint 工具依赖，未进入静态导出产物' },
    ],
  },
  {
    title: '后端组件（Python）',
    items: [
      { name: 'FastAPI', license: 'MIT' },
      { name: 'Uvicorn', license: 'BSD-3-Clause' },
      { name: 'Pydantic', license: 'MIT' },
      { name: 'Requests', license: 'Apache-2.0' },
      { name: 'Loguru', license: 'MIT（以官方 LICENSE 为准）' },
      { name: 'Pillow', license: 'HPND / MIT-CMU' },
      { name: 'ReportLab', license: 'BSD 风格' },
      { name: 'PyInstaller', license: 'GPLv2-or-later with exception', note: '特别例外允许打包程序以任意许可分发' },
    ],
  },
  {
    title: '桌面运行时',
    items: [
      { name: 'Electron', license: 'MIT' },
      { name: 'Chromium', license: 'BSD 等组合许可' },
      { name: 'Node.js', license: 'MIT 等组合许可' },
    ],
  },
];

export default function LicensesNoticePage() {
  return (
    <ProductShell
      title="开源组件许可"
      description="本软件使用的第三方开源组件及其许可信息"
    >
      <div className="mx-auto max-w-4xl space-y-4">
        <Card>
          <CardContent className="pt-6 text-sm leading-7 text-muted-foreground">
            <p>
              本软件为商业闭源产品，同时尊重并遵守所使用开源组件的许可要求。以下列出主要组件的许可类型。
              完整声明随安装包分发，位于安装目录的 <code className="rounded bg-muted px-1">resources/docs/THIRD_PARTY_NOTICES.md</code>。
            </p>
            <p className="mt-2">
              如本页与组件官方许可文件存在差异，以官方文件为准。正式发行前需经法务复核。
            </p>
          </CardContent>
        </Card>

        {GROUPS.map((group) => (
          <Card key={group.title}>
            <CardHeader className="border-b pb-3">
              <CardTitle className="text-base">{group.title}</CardTitle>
            </CardHeader>
            <CardContent className="pt-4">
              <ul className="divide-y text-sm">
                {group.items.map((item) => (
                  <li key={item.name} className="flex flex-wrap items-center justify-between gap-2 py-2">
                    <div>
                      <span className="font-medium">{item.name}</span>
                      {item.note && (
                        <span className="ml-2 text-xs text-muted-foreground">{item.note}</span>
                      )}
                    </div>
                    <Badge variant="outline" className="text-xs">{item.license}</Badge>
                  </li>
                ))}
              </ul>
            </CardContent>
          </Card>
        ))}

        <Card>
          <CardContent className="flex flex-wrap items-center gap-4 pt-6 text-sm">
            <span className="text-muted-foreground">相关法律文件：</span>
            <Link href="/terms" className="text-primary hover:underline">用户协议</Link>
            <Link href="/privacy" className="text-primary hover:underline">隐私政策</Link>
          </CardContent>
        </Card>
      </div>
    </ProductShell>
  );
}
