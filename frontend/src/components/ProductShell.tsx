'use client';

import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useEffect, useState, type ReactNode } from 'react';
import {
  Activity,
  AlertTriangle,
  ChevronRight,
  Database,
  KeyRound,
  LayoutDashboard,
  Settings,
  ShieldCheck,
  Users,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { apiClient, LicenseStatus } from '@/lib/api';

interface ProductShellProps {
  title: string;
  description?: string;
  actions?: ReactNode;
  children: ReactNode;
}

const NAV_ITEMS = [
  { href: '/console', label: '概览', icon: LayoutDashboard },
  { href: '/groups', label: '社群管理', icon: Users },
  { href: '/collection', label: '采集中心', icon: Activity },
  { href: '/data', label: '数据中心', icon: Database },
  { href: '/accounts', label: '账号中心', icon: ShieldCheck },
  { href: '/settings', label: '系统设置', icon: Settings },
  { href: '/license', label: '授权与关于', icon: KeyRound },
];

export default function ProductShell({ title, description, actions, children }: ProductShellProps) {
  const pathname = usePathname();
  const router = useRouter();
  const [backendOk, setBackendOk] = useState<boolean | null>(null);
  const [dataDir, setDataDir] = useState('');
  const [license, setLicense] = useState<LicenseStatus | null>(null);

  useEffect(() => {
    let cancelled = false;
    apiClient.getLicenseStatus()
      .then((status) => { if (!cancelled) setLicense(status); })
      .catch(() => undefined);
    apiClient.healthCheck()
      .then(() => { if (!cancelled) setBackendOk(true); })
      .catch(() => { if (!cancelled) setBackendOk(false); });

    const electronApi = (window as any).electron;
    if (typeof electronApi?.getDataDir === 'function') {
      electronApi.getDataDir()
        .then((dir: string) => { if (!cancelled) setDataDir(dir || ''); })
        .catch(() => undefined);
    }
    let removeNavListener: (() => void) | undefined;
    if (typeof electronApi?.onNavigate === 'function') {
      removeNavListener = electronApi.onNavigate((route: string) => {
        if (route) router.push(route);
      });
    }
    return () => {
      cancelled = true;
      removeNavListener?.();
    };
  }, [router]);

  const openDatabaseFolder = async () => {
    const electronApi = (window as any).electron;
    if (typeof electronApi?.openLocalDatabaseFolder === 'function') {
      try {
        await electronApi.openLocalDatabaseFolder();
      } catch {
        // 忽略：Web 模式或非桌面环境下无此能力
      }
    }
  };

  const licenseLabel = license?.status === 'active'
    ? license.edition === 'team' ? '团队版' : license.edition === 'personal' ? '个人版' : '专业版'
    : license?.status === 'expired' ? '授权已过期' : '试用版';
  const showLicenseWarning = license?.status === 'expired'
    || (license?.status === 'trial' && license.grace_days_left <= 7);

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      <aside className="hidden w-60 shrink-0 border-r bg-muted/20 px-3 py-5 md:flex md:flex-col">
        <Link href="/console" className="mb-6 flex items-center gap-2 px-2">
          <img src="/zsxq-logo.svg" alt="Logo" className="h-9 w-9 rounded-lg" />
          <span>
            <span className="block text-sm font-semibold">知识星球数据采集器</span>
            <span className="block text-[11px] text-muted-foreground">商业版控制台</span>
          </span>
        </Link>

        <nav className="space-y-1">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`flex items-center justify-between rounded-md px-3 py-2 text-sm transition-colors ${
                  active ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:bg-accent hover:text-foreground'
                }`}
              >
                <span className="flex items-center gap-2">
                  <Icon className="h-4 w-4" />
                  {item.label}
                </span>
                {active && <ChevronRight className="h-3 w-3" />}
              </Link>
            );
          })}
        </nav>

        <div className="mt-auto rounded-lg border bg-background p-3 text-xs text-muted-foreground">
          <div className="flex items-center justify-between">
            <span>服务状态</span>
            <Badge variant={backendOk === null ? 'secondary' : backendOk ? 'default' : 'destructive'}>
              {backendOk === null ? '检测中' : backendOk ? '正常' : '异常'}
            </Badge>
          </div>
          {dataDir && (
            <button
              type="button"
              className="mt-2 flex w-full items-start gap-1 break-all text-left hover:text-foreground hover:underline"
              title={`点击打开数据库目录：${dataDir}/output/databases`}
              onClick={() => void openDatabaseFolder()}
            >
              <Database className="mt-0.5 h-3 w-3 shrink-0" />
              <span>数据目录：{dataDir}</span>
            </button>
          )}
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 border-b bg-background/90 px-4 py-3 backdrop-blur md:px-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0">
              <h1 className="truncate text-lg font-semibold">{title}</h1>
              {description && <p className="mt-0.5 text-xs text-muted-foreground">{description}</p>}
            </div>
            <div className="flex max-w-full flex-wrap items-center justify-end gap-2">
              {actions}
              <Link href="/license">
                <Badge
                  variant={license?.status === 'expired' ? 'destructive' : license?.status === 'active' ? 'default' : 'outline'}
                  className="cursor-pointer text-xs"
                >
                  {licenseLabel}
                </Badge>
              </Link>
              <Link href="/settings">
                <Button variant="outline" size="sm">设置</Button>
              </Link>
            </div>
          </div>
        </header>

        {showLicenseWarning && (
          <div className="flex items-center justify-between gap-3 border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-800 md:px-6">
            <span className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4" />
              {license?.status === 'expired'
                ? '授权已过期，数据仍可查看；请前往授权页更新激活码。'
                : `试用期剩余 ${license?.grace_days_left ?? 0} 天，请尽快激活正式版。`}
            </span>
            <Link href="/license" className="font-medium underline">前往授权页</Link>
          </div>
        )}

        <main className="min-w-0 flex-1 p-4 md:p-6">{children}</main>

        <footer className="flex flex-wrap items-center justify-between gap-2 border-t px-4 py-2 text-xs text-muted-foreground md:px-6">
          <span>知识星球数据采集器 · 商业版</span>
          <span className="flex items-center gap-4">
            <Link href="/terms" className="hover:text-foreground hover:underline">用户协议</Link>
            <Link href="/privacy" className="hover:text-foreground hover:underline">隐私政策</Link>
            <Link href="/licenses-notice" className="hover:text-foreground hover:underline">开源组件许可</Link>
            <span>v1.0.0</span>
          </span>
        </footer>
      </div>
    </div>
  );
}
