import AccountPanel from '@/components/AccountPanel';
import ProductShell from '@/components/ProductShell';

export default function AccountsPage() {
  return (
    <ProductShell title="账号中心" description="添加、删除、设为默认，查看账号信息">
      <AccountPanel />
    </ProductShell>
  );
}
