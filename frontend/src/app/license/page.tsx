'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { CheckCircle2, Copy, KeyRound, RefreshCw } from 'lucide-react';
import { toast } from 'sonner';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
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
    try {
      await navigator.clipboard.writeText(status.machine_code);
      toast.success('机器码已复制');
    } catch {
      toast.error('复制失败，请手动选择机器码');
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
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>机器码</CardTitle>
              <CardDescription>离线激活时请提供该机器码。</CardDescription>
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
              <div>产品名称：知识星球数据采集器商业版</div>
              <div>版本：v1.0.0</div>
              <div>技术支持：请在正式版中替换为客服邮箱/网站</div>
            </CardContent>
          </Card>
        </div>
      )}
    </ProductShell>
  );
}
