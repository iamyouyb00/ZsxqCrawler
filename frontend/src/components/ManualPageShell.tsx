'use client';

import { useMemo, useState } from 'react';
import { BookOpen, ChevronRight } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import ProductShell from '@/components/ProductShell';
import {
  MANUAL_CHAPTERS,
  MANUAL_UPDATED_AT,
  type ManualBlock,
  type ManualChapter,
} from '@/lib/manual-content';

const TONE_CLASS: Record<string, string> = {
  info: 'border-blue-200 bg-blue-50 text-blue-900',
  warn: 'border-amber-200 bg-amber-50 text-amber-900',
};

function Block({ block }: { block: ManualBlock }) {
  switch (block.type) {
    case 'p':
      return <p className="mb-2 text-muted-foreground">{block.text}</p>;

    case 'bullets':
      return (
        <ul className="mb-2 list-disc space-y-1 pl-6 text-muted-foreground">
          {block.items.map((item, index) => (
            <li key={index}>{item}</li>
          ))}
        </ul>
      );

    case 'steps':
      return (
        <ol className="mb-2 list-decimal space-y-1 pl-6 text-muted-foreground">
          {block.items.map((item, index) => (
            <li key={index}>{item}</li>
          ))}
        </ol>
      );

    case 'table':
      return (
        <div className="mb-3 overflow-x-auto">
          <table className="w-full border-collapse text-sm">
            <thead>
              <tr className="border-b bg-muted/40">
                {block.headers.map((header) => (
                  <th key={header} className="px-2 py-1.5 text-left font-medium">
                    {header}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, rowIndex) => (
                <tr key={rowIndex} className="border-b last:border-0">
                  {row.map((cell, cellIndex) => (
                    <td key={cellIndex} className="px-2 py-1.5 align-top text-muted-foreground">
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );

    case 'note':
      return (
        <div className={`mb-3 rounded-lg border p-3 text-xs leading-6 ${TONE_CLASS[block.tone]}`}>
          {block.text}
        </div>
      );

    case 'code':
      return (
        <pre className="mb-3 overflow-x-auto rounded-lg bg-muted/50 p-3 text-xs">
          <code>{block.text}</code>
        </pre>
      );

    default:
      return null;
  }
}

function Chapter({ chapter }: { chapter: ManualChapter }) {
  return (
    <section id={chapter.id} className="scroll-mt-24">
      <Card>
        <CardHeader className="border-b">
          <CardTitle className="text-base">{chapter.title}</CardTitle>
          <p className="text-xs text-muted-foreground">{chapter.summary}</p>
        </CardHeader>
        <CardContent className="space-y-5 pt-5 text-sm leading-7">
          {chapter.sections.map((section) => (
            <section key={section.id} id={section.id} className="scroll-mt-24">
              <h3 className="mb-2 font-semibold text-foreground">{section.heading}</h3>
              {section.blocks.map((block, index) => (
                <Block key={index} block={block} />
              ))}
            </section>
          ))}
        </CardContent>
      </Card>
    </section>
  );
}

export default function ManualPage() {
  const [activeId, setActiveId] = useState<string>(MANUAL_CHAPTERS[0]?.id ?? '');

  const chapterTitles = useMemo(
    () => MANUAL_CHAPTERS.map((chapter) => ({ id: chapter.id, title: chapter.title })),
    [],
  );

  return (
    <ProductShell title="使用手册" description="本软件的功能说明、操作步骤与排查指引">
      <div className="flex gap-4">
        {/* 章节目录：窄屏隐藏，避免挤压正文 */}
        <aside className="hidden w-56 shrink-0 lg:block">
          <Card className="sticky top-20">
            <CardHeader className="pb-2">
              <CardTitle className="flex items-center gap-2 text-sm">
                <BookOpen className="h-4 w-4" />
                目录
              </CardTitle>
              <p className="text-[11px] text-muted-foreground">更新日期：{MANUAL_UPDATED_AT}</p>
            </CardHeader>
            <CardContent className="space-y-0.5 pt-0">
              {chapterTitles.map((item) => (
                <a
                  key={item.id}
                  href={`#${item.id}`}
                  onClick={() => setActiveId(item.id)}
                  className={`flex items-center gap-1 rounded px-2 py-1 text-xs transition-colors ${
                    activeId === item.id
                      ? 'bg-primary/10 font-medium text-primary'
                      : 'text-muted-foreground hover:bg-accent hover:text-foreground'
                  }`}
                >
                  <ChevronRight className="h-3 w-3 shrink-0" />
                  <span className="truncate">{item.title}</span>
                </a>
              ))}
            </CardContent>
          </Card>
        </aside>

        <div className="min-w-0 flex-1 space-y-4">
          <div className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-xs leading-6 text-blue-900">
            本手册随安装包内置，离线可查。章节顺序对应左侧导航，遇到问题先看「十四、常见问题」。
          </div>
          {MANUAL_CHAPTERS.map((chapter) => (
            <Chapter key={chapter.id} chapter={chapter} />
          ))}
          <p className="pb-4 text-center text-xs text-muted-foreground">
            手册内容以应用内版本为准；如与文档目录中的说明不一致，请以本页为准。
          </p>
        </div>
      </div>
    </ProductShell>
  );
}