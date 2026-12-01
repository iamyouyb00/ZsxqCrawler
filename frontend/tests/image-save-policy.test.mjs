import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import { apiClient } from '../src/lib/api.ts';

function captureFetch(t) {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url: String(url), options });
    return new Response(JSON.stringify({
      topic_id: '456',
      total: 2,
      local: 1,
      network: 1,
      enabled: true,
      saving: false,
      partial: true,
      task_id: null,
    }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };
  t.after(() => { globalThis.fetch = originalFetch; });
  return calls;
}

test('话题图片状态接口使用群组与话题路径', async (t) => {
  const calls = captureFetch(t);

  const status = await apiClient.getTopicImageStatus('123', '456');

  assert.match(calls[0].url, /\/api\/groups\/123\/topics\/456\/images\/status$/);
  assert.equal(status.partial, true);
});

test('关闭话题图片保存时明确发送 enabled=false', async (t) => {
  const calls = captureFetch(t);

  await apiClient.setTopicImageSave('123', '456', false);

  assert.match(calls[0].url, /\/api\/groups\/123\/topics\/456\/images\/save$/);
  assert.equal(calls[0].options.method, 'PUT');
  assert.deepEqual(JSON.parse(calls[0].options.body), { enabled: false });
});

test('采集设置保存 auto_save_images 布尔值', async (t) => {
  const calls = captureFetch(t);
  const settings = {
    crawl_interval_min: 2,
    crawl_interval_max: 5,
    long_sleep_interval_min: 180,
    long_sleep_interval_max: 300,
    pages_per_batch: 15,
    light_sync_days: 5,
    auto_save_images: false,
  };

  await apiClient.updateCrawlSettings(settings);

  assert.match(calls[0].url, /\/api\/settings\/crawl$/);
  assert.equal(calls[0].options.method, 'POST');
  assert.deepEqual(JSON.parse(calls[0].options.body), settings);
});

test('网络图片与本地图片使用不同安全地址', () => {
  const remote = apiClient.getProxyImageUrl('https://images.zsxq.com/a.png', '123');
  const local = apiClient.getDbImageUrl('123', '456');

  assert.match(remote, /\/api\/proxy-image\?/);
  assert.match(remote, /url=https%3A%2F%2Fimages\.zsxq\.com%2Fa\.png/);
  assert.match(local, /\/api\/groups\/123\/images\/blob\/456$/);
});

test('图片来源变化后重新加载本地图片，失败缓存不跨来源复用', () => {
  const source = readFileSync(
    new URL('../src/components/ImageGallery.tsx', import.meta.url),
    'utf8',
  );

  // 兼容 'account|local' 等混合来源：先取前缀再判定，只有 local 才走 BLOB 接口
  assert.match(source, /const sourcePrefix = \(src: string \| undefined\)/);
  assert.match(source, /const actualSource = sourcePrefix\(image\.source\)/);
  assert.match(source, /if \(actualSource !== 'local'\) return '';/);
  assert.match(source, /const failureKeyFor =[\s\S]*?sourcePrefix\(image\.source\)[\s\S]*?remoteUrlFor\(image\)/);
  assert.match(source, /blobFailed\.has\(failureKeyFor\(image, index\)\)/);
  assert.match(source, /networkFailed\.has\(failureKeyFor\(image, index\)\)/);
  assert.doesNotMatch(source, /blobFailed\.has\(imageKey\(image, index\)\)/);
  assert.doesNotMatch(source, /networkFailed\.has\(imageKey\(image, index\)\)/);
});

test('图片墙提供人为修复入口并真正调用后端重试接口', () => {
  const source = readFileSync(
    new URL('../src/components/ImageGallery.tsx', import.meta.url),
    'utf8',
  );

  // 前端重试：清空失败缓存并递增 refreshKey，img 以 refreshKey 参与 key 强制重建
  assert.match(source, /setBlobFailed\(new Set\(\)\)/);
  assert.match(source, /setNetworkFailed\(new Set\(\)\)/);
  assert.match(source, /setRefreshKey\(\(prev\) => prev \+ 1\)/);
  assert.match(source, /key=\{`\$\{key\}-\$\{refreshKey\}`\}/);

  // 后端修复：调用 retry-skipped 清零 blob_skip_at 并重新排队入库
  assert.match(source, /apiClient\.retrySkippedImages\(groupId\)/);
  assert.match(source, /修复图片/);
  assert.match(source, /重新加载/);
});
