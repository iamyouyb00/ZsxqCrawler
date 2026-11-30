'use client';

import { useEffect } from 'react';
import { useRouter } from 'next/navigation';

export default function Home() {
  const router = useRouter();

  useEffect(() => {
    // 显式带 trailingSlash，与静态导出目录结构一致，避免中转 308
    router.replace('/console/');
  }, [router]);

  return (
    <div className="flex min-h-screen items-center justify-center text-sm text-muted-foreground">
      正在进入控制台…
    </div>
  );
}
