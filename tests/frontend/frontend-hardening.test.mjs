import assert from 'node:assert/strict';
import test from 'node:test';

import { apiClient, mergeAbortSignals } from '../../frontend/src/lib/api.ts';
import { getSafeHttpUrl } from '../../frontend/src/lib/safe-url.ts';
import { claimUniqueLogEvent, isTerminalTaskStatus } from '../../frontend/src/lib/task-log-utils.ts';

function installAbortableFetch(t) {
  const originalFetch = globalThis.fetch;
  let capturedSignal;
  globalThis.fetch = (_url, options) => {
    capturedSignal = options.signal;
    return new Promise((_resolve, reject) => {
      if (!capturedSignal) return;
      const onAbort = () => reject(capturedSignal.reason ?? new DOMException('Aborted', 'AbortError'));
      if (capturedSignal.aborted) onAbort();
      else capturedSignal.addEventListener('abort', onAbort, { once: true });
    });
  };
  t.after(() => {
    globalThis.fetch = originalFetch;
  });
  return () => capturedSignal;
}

test('文章链接仅允许 HTTP(S)，非法值返回 null', () => {
  assert.equal(getSafeHttpUrl('https://example.com/article?id=1'), 'https://example.com/article?id=1');
  assert.equal(getSafeHttpUrl(' http://example.com '), 'http://example.com/');
  assert.equal(getSafeHttpUrl('javascript:alert(1)'), null);
  assert.equal(getSafeHttpUrl('data:text/html,<script>alert(1)</script>'), null);
  assert.equal(getSafeHttpUrl('/relative/article'), null);
  assert.equal(getSafeHttpUrl('not a url'), null);
  assert.equal(getSafeHttpUrl('   '), null);
  assert.equal(getSafeHttpUrl(null), null);
  assert.equal(getSafeHttpUrl(42), null);
});

test('合并取消信号时空值、单信号与预取消行为正确', () => {
  assert.equal(mergeAbortSignals(), undefined);
  assert.equal(mergeAbortSignals(null, undefined), undefined);

  const caller = new AbortController();
  assert.equal(mergeAbortSignals(caller.signal), caller.signal);

  const timeout = new AbortController();
  const merged = mergeAbortSignals(timeout.signal, caller.signal);
  assert.ok(merged);
  assert.equal(merged.aborted, false);
  timeout.abort('timeout');
  assert.equal(merged.aborted, true);
  assert.equal(merged.reason, 'timeout');

  const preAborted = new AbortController();
  preAborted.abort('caller');
  const preMerged = mergeAbortSignals(new AbortController().signal, preAborted.signal);
  assert.equal(preMerged?.aborted, true);
  assert.equal(preMerged?.reason, 'caller');
});

test('调用方 signal 可以取消带超时的 API 请求', async (t) => {
  const getSignal = installAbortableFetch(t);
  const controller = new AbortController();
  const pending = apiClient.getTask('task-caller', { signal: controller.signal, timeoutMs: 1_000 });
  await Promise.resolve();
  controller.abort();

  await assert.rejects(pending, (error) => error?.name === 'AbortError');
  assert.equal(getSignal()?.aborted, true);
});

test('API 超时与调用方信号合并后，超时会 abort 底层 fetch', async (t) => {
  const getSignal = installAbortableFetch(t);
  const controller = new AbortController();
  const pending = apiClient.getTask('task-timeout', { signal: controller.signal, timeoutMs: 20 });

  await assert.rejects(pending, /请求超时/);
  assert.equal(controller.signal.aborted, false);
  assert.equal(getSignal()?.aborted, true);
});

test('GET 接口透传 RequestInit 与 timeoutMs，并由调用方 signal 取消', async (t) => {
  const originalFetch = globalThis.fetch;
  const controller = new AbortController();
  let captured;
  globalThis.fetch = (url, options) => {
    captured = { url, options };
    return new Response(JSON.stringify({ groups: [], total: 0 }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };
  t.after(() => { globalThis.fetch = originalFetch; });

  const result = await apiClient.getGroups({
    signal: controller.signal,
    timeoutMs: 1234,
    headers: { 'X-Test': 'request-options' },
  });
  assert.deepEqual(result, { groups: [], total: 0 });
  assert.equal(captured.options.headers.get('X-Test'), 'request-options');
  assert.equal(captured.options.signal.aborted, false);
  assert.match(captured.url, /\/api\/groups$/);
});

test('扩展的 GET 接口支持调用方取消', async (t) => {
  const getSignal = installAbortableFetch(t);
  const controller = new AbortController();
  const pending = apiClient.getFileStatus(42, 7, { signal: controller.signal, timeoutMs: 1_000 });
  await Promise.resolve();
  controller.abort();
  await assert.rejects(pending, (error) => error?.name === 'AbortError');
  assert.equal(getSignal()?.aborted, true);
});

test('SSE 事件按可选 id 去重，数字 0 与字符串 0 视为同一事件', () => {
  const seen = new Set();
  assert.equal(claimUniqueLogEvent(0, seen), true);
  assert.equal(claimUniqueLogEvent('0', seen), false);
  assert.equal(claimUniqueLogEvent(1, seen), true);
  assert.equal(claimUniqueLogEvent(1, seen), false);
  assert.deepEqual([...seen], ['0', '1']);
});

test('旧协议无事件 id 的日志不会被误去重', () => {
  const seen = new Set();
  assert.equal(claimUniqueLogEvent(undefined, seen), true);
  assert.equal(claimUniqueLogEvent(undefined, seen), true);
  assert.equal(claimUniqueLogEvent('', seen), true);
  assert.equal(claimUniqueLogEvent('', seen), true);
  assert.equal(seen.size, 0);
});

test('任务终态判断覆盖全部终态与非终态', () => {
  for (const status of ['completed', 'failed', 'cancelled', 'unknown']) {
    assert.equal(isTerminalTaskStatus(status), true);
  }
  for (const status of ['pending', 'running', 'paused', 'idle', '', null, undefined]) {
    assert.equal(isTerminalTaskStatus(status), false);
  }
});
