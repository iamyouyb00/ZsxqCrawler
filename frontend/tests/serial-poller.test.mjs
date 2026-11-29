import assert from 'node:assert/strict';
import test from 'node:test';

import { createSerialPoller } from '../src/lib/serial-poller.ts';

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
