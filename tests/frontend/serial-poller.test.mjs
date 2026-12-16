import assert from 'node:assert/strict';
import test from 'node:test';

import { createSerialPoller } from '../../frontend/src/lib/serial-poller.ts';

async function flushPromises() {
  for (let index = 0; index < 8; index += 1) await Promise.resolve();
}

test('串行轮询不会重叠，refresh 复用 in-flight 请求', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const gates = [];
  let runs = 0;
  const poller = createSerialPoller({
    intervalMs: 100,
    task: () => {
      runs += 1;
      return new Promise((resolve) => gates.push(resolve));
    },
  });
  t.after(() => poller.stop());

  poller.start();
  await flushPromises();
  assert.equal(runs, 1);

  const firstRefresh = poller.refresh();
  const secondRefresh = poller.refresh();
  await flushPromises();
  assert.equal(runs, 1);

  gates.shift()();
  await Promise.all([firstRefresh, secondRefresh]);
  t.mock.timers.tick(50);
  await flushPromises();
  assert.equal(runs, 1, '上一轮结束后必须等待完整间隔');

  t.mock.timers.tick(50);
  await flushPromises();
  assert.equal(runs, 2);
  gates.shift()();
  await flushPromises();
});

test('停止轮询会 abort 在途请求且旧请求结束不会重新调度', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let runs = 0;
  let requestSignal;
  let resolveRequest;
  const poller = createSerialPoller({
    intervalMs: 100,
    task: (signal) => {
      runs += 1;
      requestSignal = signal;
      return new Promise((resolve) => { resolveRequest = resolve; });
    },
  });

  poller.start();
  await flushPromises();
  poller.stop();
  assert.equal(requestSignal.aborted, true);

  resolveRequest();
  await flushPromises();
  t.mock.timers.tick(1_000);
  await flushPromises();
  assert.equal(runs, 1);

  poller.start();
  await flushPromises();
  assert.equal(runs, 2, '停止后可以重新启动');
  poller.stop();
});

test('intervalMs 支持函数，按活跃/空闲切换节奏', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let runs = 0;
  let interval = 1_000;
  const poller = createSerialPoller({
    intervalMs: () => interval,
    task: () => { runs += 1; },
  });
  t.after(() => poller.stop());

  poller.start();
  await flushPromises();
  assert.equal(runs, 1);

  t.mock.timers.tick(999);
  await flushPromises();
  assert.equal(runs, 1);

  t.mock.timers.tick(1);
  await flushPromises();
  assert.equal(runs, 2);

  interval = 5_000;
  // 已排好的定时器按旧间隔照常触发，新间隔在下一轮调度时才生效
  t.mock.timers.tick(1_000);
  await flushPromises();
  assert.equal(runs, 3);

  t.mock.timers.tick(4_999);
  await flushPromises();
  assert.equal(runs, 3, '切换到空闲节奏后应按新间隔等待');

  t.mock.timers.tick(1);
  await flushPromises();
  assert.equal(runs, 4);
});

test('窗口隐藏时暂停调度，恢复可见后立即补跑', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let visibilityState = 'hidden';
  const listeners = new Set();
  globalThis.document = {
    get visibilityState() { return visibilityState; },
    addEventListener: (type, handler) => { if (type === 'visibilitychange') listeners.add(handler); },
    removeEventListener: (type, handler) => { if (type === 'visibilitychange') listeners.delete(handler); },
  };
  t.after(() => { delete globalThis.document; });

  let runs = 0;
  const poller = createSerialPoller({
    intervalMs: 100,
    pauseWhenHidden: true,
    task: () => { runs += 1; },
  });
  t.after(() => poller.stop());

  poller.start();
  await flushPromises();
  assert.equal(runs, 0, '隐藏状态下启动不应发起请求');

  visibilityState = 'visible';
  for (const handler of listeners) handler();
  await flushPromises();
  assert.equal(runs, 1, '恢复可见后应立即补跑一轮');

  t.mock.timers.tick(100);
  await flushPromises();
  assert.equal(runs, 2);

  visibilityState = 'hidden';
  for (const handler of listeners) handler();
  t.mock.timers.tick(1_000);
  await flushPromises();
  assert.equal(runs, 2, '隐藏后不再调度');
});

test('单轮失败会报告错误并继续后续串行轮询', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const errors = [];
  let runs = 0;
  const poller = createSerialPoller({
    intervalMs: 100,
    task: () => {
      runs += 1;
      if (runs === 1) throw new Error('temporary');
    },
    onError: (error) => errors.push(error.message),
  });
  t.after(() => poller.stop());

  poller.start();
  await flushPromises();
  assert.deepEqual(errors, ['temporary']);
  t.mock.timers.tick(100);
  await flushPromises();
  assert.equal(runs, 2);
});
