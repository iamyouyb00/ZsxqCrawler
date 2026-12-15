import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '..', 'src');

function read(relative) {
  return readFileSync(join(SRC, relative), 'utf8');
}

/**
 * 本地优先：Cookie 失效时 `/api/groups` 要做账号群组探测（1~10s），
 * 详情页与社群列表必须先把本地快照画出来，不能整页等着网络探测。
 */
test('API 客户端提供本地优先入口', () => {
  const api = read('lib/api.ts');
  assert.ok(api.includes('/api/groups?include_remote=false'), '缺少只读本地的群列表接口');
  assert.ok(api.includes('getLocalGroups'), '缺少 getLocalGroups');
  assert.ok(/\/api\/groups\/\$\{groupId\}\/meta/.test(api), '缺少单群本地元信息接口');
  assert.ok(api.includes('getGroupMeta'), '缺少 getGroupMeta');
});

test('社群详情页先渲染本地快照再补齐网络数据', () => {
  const page = read('app/group/page.tsx');
  const localMetaIdx = page.indexOf('apiClient.getGroupMeta(groupId)');
  const fullListIdx = page.indexOf('apiClient.getGroups()');
  assert.ok(localMetaIdx > 0, '详情页未调用本地元信息接口');
  assert.ok(fullListIdx > localMetaIdx, '完整列表必须在本地快照之后请求');
  assert.ok(page.includes('hasLocalSnapshot'), '网络失败时需要能区分是否已有本地快照');
});

test('概览页轮询只读本地，平台探测只发生在进页面与手动同步', () => {
  const page = read('app/console/page.tsx');
  assert.ok(page.includes('getLocalGroups'), '概览页轮询未使用本地群列表');
  assert.ok(page.includes('pauseWhenHidden: true'), '窗口隐藏时应暂停轮询');
  assert.ok(
    page.includes('ACTIVE_STATS_INTERVAL_MS') && page.includes('IDLE_STATS_INTERVAL_MS'),
    '缺少活跃/空闲分档间隔',
  );
  assert.ok(page.includes('同步账号信息'), '缺少手动同步入口');
  assert.ok(page.includes('loadRemoteGroups'), '缺少独立的出网加载函数');

  const pollerTaskStart = page.indexOf('task: (signal) => loadLocalSnapshot');
  assert.ok(pollerTaskStart > 0, '数据轮询应使用 loadLocalSnapshot');
  const pollerTaskEnd = page.indexOf('onError', pollerTaskStart);
  const pollerTask = page.slice(pollerTaskStart, pollerTaskEnd);
  assert.ok(!pollerTask.includes('getGroups('), '轮询任务里不允许调用 getGroups（会触发平台探测）');
});

test('社群管理页对已有数据做静默刷新，不再整页 spinner', () => {
  const selector = read('components/GroupSelector.tsx');
  assert.ok(selector.includes('getLocalGroups'), '列表未使用本地快照');
  assert.ok(selector.includes('hasRenderedGroupsRef'), '缺少「已渲染」标记');
  assert.ok(
    selector.includes('if (!softRefresh) setLoading(true)'),
    '已有数据刷新时不应重新进入全屏 loading',
  );
  assert.ok(
    selector.includes('完整群组列表返回为空，保留当前已渲染数据'),
    '网络侧返回空列表时不应覆盖本地卡片',
  );
  assert.ok(
    selector.includes('继续使用本地/已有数据'),
    '网络失败时不应把整页替换成错误页',
  );
});