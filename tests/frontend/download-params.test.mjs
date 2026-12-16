import assert from 'node:assert/strict';
import test from 'node:test';

import { apiClient } from '../../frontend/src/lib/api.ts';

/**
 * 下载请求体构造：此前用真值判断（`if (timeRange.lastDays)`）会静默丢掉
 * `0`/空串等合法值，并且只判断 `downloadIntervalMin` 却把
 * `long_sleep_interval_min/max` 一起塞进请求体，导致只传一半时上限被
 * JSON.stringify 丢弃、随机范围只生效一半。
 */
function captureDownloadBody(t) {
  const originalFetch = globalThis.fetch;
  let captured = null;
  globalThis.fetch = (url, options) => {
    captured = { url: String(url), body: options?.body ? JSON.parse(options.body) : null };
    return Promise.resolve(
      new Response(JSON.stringify({ task_id: 't1', message: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  };
  t.after(() => {
    globalThis.fetch = originalFetch;
  });
  return () => captured;
}

test('未提供随机区间时不发送任何区间字段，只发固定间隔', async (t) => {
  const get = captureDownloadBody(t);

  // 第 6 个参数 filesPerBatch 传 undefined 会回落为 TS 默认值 10（无害），
  // 这里的关键是随机区间字段不能被发送。
  await apiClient.downloadFiles('123', undefined, 'download_count', 1.0, 60.0, undefined, undefined);

  const body = get().body;
  assert.equal(body.download_interval_min, undefined);
  assert.equal(body.download_interval_max, undefined);
  assert.equal(body.long_sleep_interval_min, undefined);
  assert.equal(body.long_sleep_interval_max, undefined);
  // 随机区间未启用时应发固定间隔
  assert.equal(body.download_interval, 1.0);
  assert.equal(body.long_sleep_interval, 60.0);
});

test('只传随机下限时不会连带发送 undefined 上限', async (t) => {
  const get = captureDownloadBody(t);

  await apiClient.downloadFiles(
    '123',
    undefined,
    'download_count',
    1.0,
    60.0,
    10,
    15, // downloadIntervalMin
    undefined, // downloadIntervalMax 缺失
    undefined, // longSleepIntervalMin 缺失
    undefined, // longSleepIntervalMax 缺失
  );

  const body = get().body;
  assert.equal(body.download_interval_min, 15);
  assert.equal(body.download_interval_max, undefined);
  assert.equal('long_sleep_interval_min' in body, false);
  assert.equal('long_sleep_interval_max' in body, false);
  // 随机区间已启用，不应再发送固定间隔
  assert.equal(body.download_interval, undefined);
});

test('lastDays 为 0 与空串不再被真值判断丢弃', async (t) => {
  const get = captureDownloadBody(t);

  await apiClient.downloadFiles('123', undefined, 'create_time', 1.0, 60.0, 10, undefined, undefined, undefined, undefined, {
    collectMode: 'range',
    lastDays: 0,
    statusFilter: 'failed',
  });

  const body = get().body;
  assert.equal(body.collect_mode, 'range');
  assert.equal(body.last_days, 0);
  assert.equal(body.status_filter, 'failed');
});

test('显式 fileIds 空数组仍然发送（表示「不下载任何文件」而非不限）', async (t) => {
  const get = captureDownloadBody(t);

  await apiClient.downloadFiles('123', undefined, 'download_count', 1.0, 60.0, 10, undefined, undefined, undefined, undefined, {
    collectMode: 'none',
    fileIds: [],
  });

  assert.deepEqual(get().body.file_ids, []);
});