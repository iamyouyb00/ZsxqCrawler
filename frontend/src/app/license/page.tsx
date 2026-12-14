'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle2, Copy, KeyRound, RefreshCw } from 'lucide-react';
import { toast } from 'sonner';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import AutoLaunchCard from '@/components/AutoLaunchCard';
import ProductShell from '@/components/ProductShell';
import { apiClient, LicenseStatus } from '@/lib/api';

const EDITION_LABELS: Record<string, string> = {
  trial: '试用版',
  personal: '个人版',
  pro: '专业版',
  team: '团队版',
};

const STATUS_LABELS: Record<string, string> = {
  trial: '试用中',
  active: '已激活',
  expired: '已过期',
  invalid: '激活码无效',
  unlicensed: '未授权',
};

function formatDate(value?: string | null) {
  if (!value) return '无';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
}

export default function LicensePage() {
  const [status, setStatus] = useState<LicenseStatus | null>(null);
  const [licenseKey, setLicenseKey] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const mountedRef = useRef(true);
  const requestGenerationRef = useRef(0);

  const loadStatus = useCallback(async () => {
    const generation = ++requestGenerationRef.current;
    const isCurrent = () => mountedRef.current && generation === requestGenerationRef.current;
    setLoading(true);
    try {
      const result = await apiClient.getLicenseStatus();
      if (isCurrent()) setStatus(result);
    } catch (error) {
      if (isCurrent()) toast.error(`加载授权状态失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      if (isCurrent()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    void loadStatus();
    return () => {
      mountedRef.current = false;
    };
  }, [loadStatus]);

  const copyMachineCode = async () => {
    if (!status?.machine_code) return;
    const text = status.machine_code;
    // 桌面端优先走主进程剪贴板：打包环境里 navigator.clipboard 常被权限策略拒掉。
    const electronApi = (window as any).electron;
    if (typeof electronApi?.copyText === 'function') {
      try {
        const ok = await electronApi.copyText(text);
        if (ok !== false) {
          toast.success('机器码已复制');
          return;
        }
      } catch {
        // 落到浏览器剪贴板再试一次
      }
    }
    try {
      await navigator.clipboard.writeText(text);
      toast.success('机器码已复制');
    } catch {
      try {
        // 最后的兜底：临时 textarea + execCommand，仍然失败时提示手动选择
        const area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        const ok = document.execCommand('copy');
        document.body.removeChild(area);
        if (ok) {
          toast.success('机器码已复制');
          return;
        }
      } catch {
        // 忽略，统一走下面的失败提示
      }
      toast.error('复制失败，请手动选中机器码后 Ctrl+C');
    }
  };

  const activate = async () => {
    if (licenseKey.trim().length < 8) {
      toast.error('请输入有效的激活码');
      return;
    }
    const generation = ++requestGenerationRef.current;
    const isCurrent = () => mountedRef.current && generation === requestGenerationRef.current;
    setSaving(true);
    try {
      const result = await apiClient.activateLicense(licenseKey.trim());
      if (!isCurrent()) return;
      setStatus(result);
      setLicenseKey('');
      toast.success('授权已激活');
    } catch (error) {
      if (isCurrent()) toast.error(`激活失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      if (isCurrent()) setSaving(false);
    }
  };

  const deactivate = async () => {
    const generation = ++requestGenerationRef.current;
    const isCurrent = () => mountedRef.current && generation === requestGenerationRef.current;
    setSaving(true);
    try {
      const result = await apiClient.deactivateLicense();
      if (!isCurrent()) return;
      setStatus(result);
      toast.success('本机授权已注销');
    } catch (error) {
      if (isCurrent()) toast.error(`注销失败: ${error instanceof Error ? error.message : '未知错误'}`);
    } finally {
      if (isCurrent()) setSaving(false);
    }
  };

  return (
    <ProductShell title="授权与关于" description="授权状态、机器码、功能范围与版本信息">
      {loading ? (
        <div className="rounded-lg border bg-card p-8 text-center text-sm text-muted-foreground">正在加载授权状态...</div>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2"><KeyRound className="h-4 w-4" />授权状态</CardTitle>
              <CardDescription>授权状态由本机后端服务管理。</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="flex items-center justify-between rounded-lg border p-3">
                <span className="text-sm">当前状态</span>
                <Badge variant={status?.status === 'expired' ? 'destructive' : status?.status === 'active' ? 'default' : 'secondary'}>
                  {status ? STATUS_LABELS[status.status] || status.status : '未知'}
                </Badge>
              </div>
              <div className="grid gap-2 text-sm text-muted-foreground">
                <div>版本类型：{status ? EDITION_LABELS[status.edition] || status.edition : '-'}</div>
                <div>激活时间：{formatDate(status?.activated_at)}</div>
                <div>到期时间：{formatDate(status?.expires_at)}</div>
                {status?.status === 'trial' && <div>试用剩余：{status.grace_days_left} 天</div>}
                {status?.message && <div>{status.message}</div>}
              </div>

              {status?.status === 'active' ? (
                <div className="space-y-3">
                  <div className="flex items-center gap-2 text-sm text-green-600">
                    <CheckCircle2 className="h-4 w-4" />
                    当前设备已激活。
                  </div>
                  <Button variant="outline" onClick={() => void deactivate()} disabled={saving}>注销本机授权</Button>
                </div>
              ) : (
                <div className="space-y-3">
                  <div className="space-y-2">
                    <Label htmlFor="license-key">激活码</Label>
                    <Input
                      id="license-key"
                      value={licenseKey}
                      onChange={(e) => setLicenseKey(e.target.value)}
                      placeholder="例如 PRO-XXXX-XXXX-XXXX"
                    />
                  </div>
                  <Button onClick={() => void activate()} disabled={saving}>激活</Button>
                  <div className="space-y-1 rounded-lg border bg-muted/30 p-3 text-xs text-muted-foreground">
                    <div className="font-medium text-foreground">激活码怎么来</div>
                    <ol className="list-decimal space-y-0.5 pl-4">
                      <li>点右侧「复制机器码」，把机器码发给销售方或客服；</li>
                      <li>对方按机器码签发激活码（形如 PRO-XXXX-XXXX-XXXX），通常一机一码、不通用；</li>
                      <li>把激活码填进上方输入框点「激活」，成功后授权信息落在本机，离线也能用。</li>
                    </ol>
                    <div>重装系统或换机器后机器码会变，需要重新申请。</div>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>机器码</CardTitle>
              <CardDescription>复制后发给销售方换取激活码；离线激活同样用它。</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="rounded-lg border bg-muted/30 p-3 font-mono text-sm break-all">
                {status?.machine_code || '生成中...'}
              </div>
              <Button variant="outline" onClick={() => void copyMachineCode()} disabled={!status?.machine_code}>
                <Copy className="mr-2 h-4 w-4" />复制机器码
              </Button>
              <Button variant="ghost" onClick={() => void loadStatus()} disabled={saving}>
                <RefreshCw className="mr-2 h-4 w-4" />刷新状态
              </Button>
            </CardContent>
          </Card>

          <AutoLaunchCard className="md:col-span-2" />

          <Card className="md:col-span-2">
            <CardHeader><CardTitle>功能范围</CardTitle></CardHeader>
            <CardContent className="grid gap-2 text-sm md:grid-cols-2">
              {Object.entries(status?.features || {}).map(([key, value]) => (
                <div key={key} className="flex items-center justify-between rounded-lg border p-2">
                  <span>{key}</span>
                  <Badge variant={value ? 'default' : 'secondary'}>{String(value)}</Badge>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card className="md:col-span-2">
            <CardHeader><CardTitle>关于</CardTitle></CardHeader>
            <CardContent className="grid gap-3 text-sm text-muted-foreground md:grid-cols-3">
              <div>产品名称：知识星球数据采集器</div>
              <div>版本：v1.0.0</div>
              <div>授权与支持：激活码由销售方按机器码签发，凭机器码联系客服即可</div>
            </CardContent>
          </Card>
        </div>
      )}
    </ProductShell>
  );
}
