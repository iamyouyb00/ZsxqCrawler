'use client';

import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useEffect, useState, type ReactNode } from 'react';
import {
  Activity,
  AlertTriangle,
  BookOpen,
  ChevronRight,
  Database,
  KeyRound,
  LayoutDashboard,
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  ShieldCheck,
  Users,
  X,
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
  { href: '/manual', label: '使用手册', icon: BookOpen },
];

// 折叠状态持久化：刷新或切换路由后保持用户选择
const COLLAPSE_STORAGE_KEY = 'zsxq.sidebar.collapsed';

export default function ProductShell({ title, description, actions, children }: ProductShellProps) {
  const pathname = usePathname();
  const router = useRouter();
  const [backendOk, setBackendOk] = useState<boolean | null>(null);
  const [dataDir, setDataDir] = useState('');
  const [license, setLicense] = useState<LicenseStatus | null>(null);
  // 窄屏（<md）下侧边栏隐藏，改用抽屉提供导航入口
  const [drawerOpen, setDrawerOpen] = useState(false);
  // 惰性初始化读取折叠状态：SSR 阶段为 false，客户端首次渲染即拿到持久化值
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    if (typeof window === 'undefined') return false;
    try {
      return window.localStorage.getItem(COLLAPSE_STORAGE_KEY) === '1';
    } catch {
      return false;
    }
  });

  const toggleCollapsed = () => {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(COLLAPSE_STORAGE_KEY, next ? '1' : '0');
      } catch {
        // 忽略持久化失败，折叠状态在当前会话内仍然生效
      }
      return next;
    });
  };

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

  // 抽屉打开时支持 Esc 关闭
  useEffect(() => {
    if (!drawerOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setDrawerOpen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [drawerOpen]);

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
  const statusLabel = backendOk === null ? '检测中' : backendOk ? '正常' : '异常';

  // 导航项渲染：侧边栏（可折叠）与窄屏抽屉共用同一份数据与激活判定
  const renderNavItems = (options: { compact?: boolean; onNavigate?: () => void }) => {
    const { compact = false, onNavigate } = options;
    return NAV_ITEMS.map((item) => {
      const Icon = item.icon;
      const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
      return (
        <Link
          key={item.href}
          href={item.href}
          aria-label={item.label}
          aria-current={active ? 'page' : undefined}
          title={compact ? item.label : undefined}
          onClick={onNavigate}
          className={`flex items-center rounded-md text-sm transition-colors ${
            compact ? 'justify-center px-2 py-2' : 'justify-between px-3 py-2'
          } ${
            active ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:bg-accent hover:text-foreground'
          }`}
        >
          <span className={`flex items-center ${compact ? '' : 'gap-2'}`}>
            <Icon className="h-4 w-4 shrink-0" />
            {!compact && item.label}
          </span>
          {!compact && active && <ChevronRight className="h-3 w-3 shrink-0" />}
        </Link>
      );
    });
  };

  return (
    // h-screen + overflow-hidden：整个应用固定在视口高度，滚动只发生在 main 内部，
    // 侧边栏因此不会跟随内容下移后露出底部空白。
    <div className="flex h-screen overflow-hidden bg-background text-foreground">
      <aside
        className={`hidden shrink-0 flex-col overflow-hidden border-r bg-muted/20 py-5 md:flex ${
          collapsed ? 'w-16 px-2' : 'w-60 px-3'
        }`}
      >
        <div className={`mb-6 flex items-center ${collapsed ? 'justify-center' : 'justify-between px-2'}`}>
          <Link
            href="/console"
            className={`flex items-center gap-2 ${collapsed ? 'justify-center' : 'min-w-0'}`}
            title={collapsed ? '知识星球数据采集器' : undefined}
          >
            <img src="/zsxq-logo.svg" alt="Logo" className="h-9 w-9 shrink-0 rounded-lg" />
            {!collapsed && (
              <span className="min-w-0">
                <span className="block truncate text-sm font-semibold">知识星球数据采集器</span>
                <span className="block truncate text-[11px] text-muted-foreground">商业版控制台</span>
              </span>
            )}
          </Link>
          {!collapsed && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 w-7 shrink-0 p-0 text-muted-foreground"
              aria-label="折叠侧边栏"
              title="折叠侧边栏"
              onClick={toggleCollapsed}
            >
              <PanelLeftClose className="h-4 w-4" />
            </Button>
          )}
        </div>

        <nav className="space-y-1">
          {renderNavItems({ compact: collapsed })}
        </nav>

        {collapsed ? (
          <div className="mt-auto flex flex-col items-center gap-2">
            <button
              type="button"
              className="flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground"
              aria-label="展开侧边栏"
              title="展开侧边栏"
              onClick={toggleCollapsed}
            >
              <PanelLeftOpen className="h-4 w-4" />
            </button>
            <span
              className={`h-2 w-2 rounded-full ${
                backendOk === null ? 'bg-slate-300' : backendOk ? 'bg-emerald-500' : 'bg-red-500'
              }`}
              title={`服务状态：${backendOk === null ? '检测中' : backendOk ? '正常' : '异常'}`}
            />
          </div>
        ) : (
          <div className="mt-auto rounded-lg border bg-background p-3 text-xs text-muted-foreground">
            <div className="flex items-center justify-between">
              <span>服务状态</span>
              <Badge variant={backendOk === null ? 'secondary' : backendOk ? 'default' : 'destructive'}>
                {statusLabel}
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
        )}
      </aside>

      {/* 窄屏抽屉导航：与侧边栏同一套导航项，点击即关闭 */}
      {drawerOpen && (
        <div className="fixed inset-0 z-40 md:hidden" role="dialog" aria-modal="true" aria-label="导航菜单">
          <div
            className="absolute inset-0 bg-black/40"
            onClick={() => setDrawerOpen(false)}
            aria-hidden="true"
          />
          <div className="relative flex h-full w-64 max-w-[80vw] flex-col border-r bg-background py-5 shadow-xl">
            <div className="mb-4 flex items-center justify-between px-3">
              <Link
                href="/console"
                className="flex min-w-0 items-center gap-2"
                onClick={() => setDrawerOpen(false)}
              >
                <img src="/zsxq-logo.svg" alt="Logo" className="h-9 w-9 shrink-0 rounded-lg" />
                <span className="min-w-0">
                  <span className="block truncate text-sm font-semibold">知识星球数据采集器</span>
                  <span className="block truncate text-[11px] text-muted-foreground">商业版控制台</span>
                </span>
              </Link>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 w-7 shrink-0 p-0 text-muted-foreground"
                aria-label="关闭导航菜单"
                title="关闭导航菜单"
                onClick={() => setDrawerOpen(false)}
              >
                <X className="h-4 w-4" />
              </Button>
            </div>

            <nav className="flex-1 space-y-1 overflow-y-auto px-3">
              {renderNavItems({ onNavigate: () => setDrawerOpen(false) })}
            </nav>

            <div className="mx-3 mt-auto rounded-lg border bg-background p-3 text-xs text-muted-foreground">
              <div className="flex items-center justify-between">
                <span>服务状态</span>
                <Badge variant={backendOk === null ? 'secondary' : backendOk ? 'default' : 'destructive'}>
                  {statusLabel}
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
          </div>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <header className="shrink-0 border-b bg-background px-4 py-3 md:px-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex min-w-0 items-center gap-2">
              {/* 窄屏下侧边栏隐藏，用汉堡按钮打开抽屉导航 */}
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="-ml-2 h-8 w-8 shrink-0 p-0 md:hidden"
                aria-label="打开导航菜单"
                title="打开导航菜单"
                aria-expanded={drawerOpen}
                onClick={() => setDrawerOpen(true)}
              >
                <Menu className="h-5 w-5" />
              </Button>
              <div className="min-w-0">
                <h1 className="truncate text-lg font-semibold">{title}</h1>
                {description && <p className="mt-0.5 text-xs text-muted-foreground">{description}</p>}
              </div>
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
          <div className="flex shrink-0 items-center justify-between gap-3 border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-800 md:px-6">
            <span className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4" />
              {license?.status === 'expired'
                ? '授权已过期，数据仍可查看；请前往授权页更新激活码。'
                : `试用期剩余 ${license?.grace_days_left ?? 0} 天，请尽快激活正式版。`}
            </span>
            <Link href="/license" className="font-medium underline">前往授权页</Link>
          </div>
        )}

        <main className="min-h-0 min-w-0 flex-1 overflow-y-auto p-4 md:p-6">{children}</main>

        <footer className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t px-4 py-2 text-xs text-muted-foreground md:px-6">
          <span>知识星球数据采集器 · 商业版</span>
          <span className="flex items-center gap-4">
            <Link href="/manual" className="hover:text-foreground hover:underline">使用手册</Link>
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