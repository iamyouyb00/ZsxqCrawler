'use client';

import ProductShell from '@/components/ProductShell';
import GroupSelector from '@/components/GroupSelector';

export default function GroupsPage() {
  return (
    <ProductShell
      title="社群管理"
      description="查看已接入社群，刷新本地群组，进入群详情或导出、清理本地数据"
    >
      <GroupSelector />
    </ProductShell>
  );
}
