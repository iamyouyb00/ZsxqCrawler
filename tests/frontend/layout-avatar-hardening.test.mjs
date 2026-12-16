import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..', 'frontend', 'src');

function read(relative) {
  return readFileSync(join(SRC, relative), 'utf8');
}

/**
 * 头像抖动回归：此前各处 onError 会把 src 改成 /default-avatar.png，
 * 但该文件并不存在，替换后会再次触发 onError，浏览器无限重试。
 * 现在统一走 Avatar 组件（失败即渲染姓名首字，不再发起新图片请求）。
 */
test('头像不再回退到不存在的 /default-avatar.png', () => {
  const files = [
    'app/group/page.tsx',
    'app/groups/columns/page.tsx',
  ];
  for (const file of files) {
    const source = read(file);
    assert.equal(
      source.includes('/default-avatar.png'),
      false,
      `${file} 仍在引用不存在的 /default-avatar.png，会引发 onError 循环`,
    );
    assert.equal(
      source.includes('currentTarget.src ='),
      false,
      `${file} 仍在 onError 里改写 src，可能导致无限重试`,
    );
  }
});

test('头像使用统一的 Avatar 组件并具备文字兜底', () => {
  const avatar = read('components/Avatar.tsx');
  // 失败后切换到文本，而不是再次设置图片地址
  assert.ok(avatar.includes('onError={() => setFailed(true)}'));
  assert.ok(avatar.includes('initial'), '缺少姓名首字兜底');
  // 不允许在组件内部改写 src
  assert.equal(avatar.includes('currentTarget.src'), false);

  for (const file of ['app/group/page.tsx', 'app/groups/columns/page.tsx']) {
    const source = read(file);
    assert.ok(source.includes("import Avatar from '@/components/Avatar'"), `${file} 未引入 Avatar`);
  }
});

/**
 * 侧边栏折叠：折叠后只显示图标，必须仍能点击导航与展开按钮。
 */
test('侧边栏支持折叠且折叠态保留可点击入口', () => {
  const shell = read('components/ProductShell.tsx');

  // 折叠按钮与展开按钮同时存在
  assert.ok(shell.includes('aria-label="折叠侧边栏"'), '缺少折叠按钮');
  assert.ok(shell.includes('aria-label="展开侧边栏"'), '缺少展开按钮');
  assert.ok(shell.includes('PanelLeftClose') && shell.includes('PanelLeftOpen'));

  // 折叠态下导航项仍渲染为可点击的 Link
  assert.ok(shell.includes('href={item.href}'), '折叠后导航项必须仍是链接');
  assert.ok(shell.includes('aria-label={item.label}'), '折叠后需用 aria-label 保留可访问名称');
  assert.ok(shell.includes('title={compact ? item.label : undefined}'), '折叠后需用 title 提供悬浮提示');

  // 主导航默认折叠，不再恢复上次展开状态
  assert.ok(shell.includes('const [collapsed, setCollapsed] = useState(true)'));
  assert.ok(shell.includes('setCollapsed((prev) => !prev)'), '手动展开/折叠仍需可用');
  assert.equal(shell.includes('zsxq.sidebar.collapsed'), false, '不应恢复旧的展开状态');
});

/**
 * 侧边栏不随内容滚动：外层固定视口高度，只有 main 自己滚动。
 */
test('应用外壳固定视口高度，仅主内容区滚动', () => {
  const shell = read('components/ProductShell.tsx');
  assert.ok(/className="flex h-screen overflow-hidden/.test(shell), '外层应使用 h-screen + overflow-hidden');
  assert.ok(/<main[^>]*overflow-y-auto/.test(shell), '滚动应发生在 main 内部');
  assert.equal(
    shell.includes('sticky top-0'),
    false,
    '顶部栏不需要 sticky：外层已固定，内容只在 main 内滚动',
  );
  assert.ok(shell.includes('shrink-0'), 'header/footer 需 shrink-0 防止被压缩');
});

/**
 * 社群详情页左右侧栏在滚动后吸顶时，不能再保留 top-24 偏移，
 * 否则标题栏下方会出现一大块空白。
 */
test('社群详情页粘性侧栏贴住滚动区顶部', () => {
  const page = read('app/group/page.tsx');
  const stickyCount = (page.match(/xl:sticky xl:top-0/g) || []).length;
  assert.equal(stickyCount, 2, '左右侧栏都应使用 xl:top-0 吸顶');
  assert.equal(
    page.includes('xl:top-24'),
    false,
    '吸顶偏移 top-24 会在滚动后产生空白',
  );
});

/**
 * 窄屏导航：侧边栏在 <md 隐藏，必须有可打开的抽屉作为替代入口，
 * 否则窄屏用户完全无法切换页面。
 */
test('窄屏提供抽屉导航，且抽屉内导航项与侧边栏一致', () => {
  const shell = read('components/ProductShell.tsx');

  // 侧边栏只在 md 及以上显示
  assert.ok(/<aside[\s\S]*?hidden shrink-0 flex-col[\s\S]*?md:flex/.test(shell), '侧边栏应在窄屏隐藏');

  // 汉堡按钮：仅在窄屏出现，并暴露展开状态
  assert.ok(shell.includes('aria-label="打开导航菜单"'), '缺少窄屏导航入口');
  assert.ok(shell.includes('aria-expanded={drawerOpen}'), '导航按钮需暴露展开状态');
  assert.ok(/className="[^"]*md:hidden[^"]*"[\s\S]{0,120}aria-label="打开导航菜单"/.test(shell), '汉堡按钮应仅在窄屏显示');

  // 抽屉本体：对话框语义 + 遮罩 + 关闭按钮
  assert.ok(shell.includes('aria-modal="true"'), '抽屉需要对话框语义');
  assert.ok(shell.includes('aria-label="关闭导航菜单"'), '缺少抽屉关闭按钮');
  assert.ok(/md:hidden/.test(shell), '抽屉容器应在窄屏才出现');

  // 与侧边栏共用导航数据：只维护一份 NAV_ITEMS
  assert.equal(shell.match(/const NAV_ITEMS/g)?.length, 1, '导航项应只有一份定义');
  assert.ok(shell.includes('renderNavItems({ onNavigate: () => setDrawerOpen(false) })'), '抽屉内导航点击后应关闭抽屉');

  // Esc 关闭
  assert.ok(/event\.key === 'Escape'/.test(shell), '抽屉需支持 Esc 关闭');
});