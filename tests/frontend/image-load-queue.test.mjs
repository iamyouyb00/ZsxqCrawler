import assert from 'node:assert/strict';
import test from 'node:test';

import {
  createImageLoadQueue,
  DEFAULT_IMAGE_LOAD_LIMITS,
} from '../../frontend/src/lib/image-load-queue.ts';

function flush() {
  return new Promise((resolve) => setImmediate(resolve));
}

test('本地图片默认并发上限与浏览器同源连接数一致', () => {
  const { local, network } = DEFAULT_IMAGE_LOAD_LIMITS;
  // 本地 + 网络必须不超过浏览器同源连接数（6），否则多出的请求会在浏览器里排队
  assert.ok(local + network <= 6, `${local}+${network} 超过同源连接数`);
  assert.ok(local > 0 && network > 0);
  // 网络图必须留出通道，否则同页本地图会排在队尾一直不加载
  assert.ok(network < local);
});

test('本地名额用满后新请求排队，释放后按顺序放行', async () => {
  const queue = createImageLoadQueue({ local: 2, network: 1 });

  const first = queue.acquire('local');
  const second = queue.acquire('local');
  const third = queue.acquire('local');

  const releases = await Promise.all([first.promise, second.promise, flush().then(() => null)]);
  assert.ok(typeof releases[0] === 'function');
  assert.ok(typeof releases[1] === 'function');
  assert.equal(releases[2], null);
  assert.equal(queue.active('local'), 2);
  assert.equal(queue.pending('local'), 1);

  let thirdGranted = false;
  third.promise.then(() => { thirdGranted = true; });
  await flush();
  assert.equal(thirdGranted, false);

  releases[0]();
  await flush();
  assert.equal(thirdGranted, true);
  assert.equal(queue.active('local'), 2);

  releases[1]();
  await flush();
  assert.equal(queue.active('local'), 1);
});

test('网络图片占满名额时本地图片仍可立即加载', async () => {
  const queue = createImageLoadQueue({ local: 2, network: 2 });

  const net1 = queue.acquire('network');
  const net2 = queue.acquire('network');
  const net3 = queue.acquire('network');

  await Promise.all([net1.promise, net2.promise]);
  assert.equal(queue.active('network'), 2);
  assert.equal(queue.pending('network'), 1);

  // 关键场景：网络图把通道占满，本地图必须马上拿到名额
  const local = queue.acquire('local');
  let localGranted = false;
  local.promise.then(() => { localGranted = true; });
  await flush();
  assert.equal(localGranted, true);
  assert.equal(queue.active('local'), 1);
  assert.equal(queue.active('network'), 2);

  // 未拿到名额的排队项不会因为本地放行而被挤掉
  assert.equal(queue.pending('network'), 1);
  assert.ok(net3);
});

test('取消排队不占用名额，也不会误放行后续请求', async () => {
  const queue = createImageLoadQueue({ local: 1, network: 1 });

  const first = queue.acquire('local');
  const releaseFirst = await first.promise;

  const cancelled = queue.acquire('local');
  const queued = queue.acquire('local');
  cancelled.cancel();
  assert.equal(queue.pending('local'), 1);

  releaseFirst();
  let queuedGranted = false;
  queued.promise.then(() => { queuedGranted = true; });
  await flush();
  assert.equal(queuedGranted, true);
  assert.equal(queue.active('local'), 1);
});

test('重复释放同一个名额只生效一次', async () => {
  const queue = createImageLoadQueue({ local: 1, network: 1 });

  const slot = queue.acquire('local');
  const release = await slot.promise;
  release();
  release();
  assert.equal(queue.active('local'), 0);

  const next = queue.acquire('local');
  let granted = false;
  next.promise.then(() => { granted = true; });
  await flush();
  assert.equal(granted, true);
  assert.equal(queue.active('local'), 1);
});
