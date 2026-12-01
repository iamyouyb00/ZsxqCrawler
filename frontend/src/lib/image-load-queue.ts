/**
 * 图片加载闸门。
 *
 * 背景（真实缺陷）：
 * - 本地 BLOB 图片（`/api/groups/{gid}/images/blob/{id}`）和网络代理图片
 *   （`/api/proxy-image`）来自同一个后端 origin。
 * - 浏览器对同一 origin 只开 6 条连接，且代理图片每次都要等远端响应（最长 20s）。
 * - 一个群里 8017 张图只有 719 张入库，其余全是网络图；翻到图片多的一页时，
 *   几十张网络图会把这 6 条连接全部占住，同页的本地图片只能排在队尾，
 *   表现就是「显示本地图片但迟迟不加载」。
 *
 * 这里的做法：按来源分开限流，本地占大头、网络只占少量名额，
 * 保证任何时候都有空闲连接留给本地 BLOB。
 */

export type ImageLoadKind = 'local' | 'network';

export const DEFAULT_IMAGE_LOAD_LIMITS: Record<ImageLoadKind, number> = {
  // 本地与网络的并发之和必须 <= 6（浏览器同源连接数），否则多出来的请求
  // 仍会在浏览器内部排队，遇到慢速代理就退化成「本地图迟迟不加载」。
  // 这里给本地 4、网络 2，既保证本地优先，也保证网络图有进度。
  local: 4,
  network: 2,
};

export interface ImageLoadSlot {
  /** 拿到名额后 resolve 出一个 release 函数；未拿到名额前不会 resolve。 */
  promise: Promise<() => void>;
  /** 取消排队；已经拿到名额的调用方仍需自行 release。 */
  cancel: () => void;
}

interface Waiter {
  cancelled: boolean;
  grant: () => void;
}

export interface ImageLoadQueue {
  acquire: (kind: ImageLoadKind) => ImageLoadSlot;
  /** 当前占用中的名额（测试用）。 */
  active: (kind: ImageLoadKind) => number;
  /** 仍在排队的数量（测试用）。 */
  pending: (kind: ImageLoadKind) => number;
}

export function createImageLoadQueue(
  limits: Record<ImageLoadKind, number> = DEFAULT_IMAGE_LOAD_LIMITS,
): ImageLoadQueue {
  const active: Record<ImageLoadKind, number> = { local: 0, network: 0 };
  const waiting: Record<ImageLoadKind, Waiter[]> = { local: [], network: [] };

  const makeRelease = (kind: ImageLoadKind) => {
    let released = false;
    return () => {
      if (released) return;
      released = true;
      active[kind] = Math.max(0, active[kind] - 1);
      pump(kind);
    };
  };

  function pump(kind: ImageLoadKind) {
    while (active[kind] < limits[kind]) {
      const next = waiting[kind].shift();
      if (!next) return;
      if (next.cancelled) continue;
      active[kind] += 1;
      next.grant();
      return;
    }
  }

  const acquire = (kind: ImageLoadKind): ImageLoadSlot => {
    let waiter: Waiter | null = null;
    let resolveSlot: ((release: () => void) => void) | null = null;
    const promise = new Promise<() => void>((resolve) => {
      resolveSlot = resolve;
    });

    const grant = () => {
      resolveSlot?.(makeRelease(kind));
    };

    if (active[kind] < limits[kind]) {
      active[kind] += 1;
      grant();
    } else {
      waiter = { cancelled: false, grant };
      waiting[kind].push(waiter);
    }

    return {
      promise,
      cancel: () => {
        if (waiter) waiter.cancelled = true;
      },
    };
  };

  return {
    acquire,
    active: (kind) => active[kind],
    pending: (kind) => waiting[kind].filter((item) => !item.cancelled).length,
  };
}

/** 全应用共享一个队列：限流必须是全局的，否则每个组件各自计数等于没限。 */
export const imageLoadQueue = createImageLoadQueue();
