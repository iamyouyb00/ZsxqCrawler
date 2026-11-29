export interface SerialPollerOptions {
  intervalMs: number;
  runImmediately?: boolean;
  task: (signal: AbortSignal) => void | Promise<void>;
  onError?: (error: unknown) => void;
}

export interface SerialPoller {
  start: () => void;
  stop: () => void;
  refresh: () => Promise<void>;
}

/**
 * 串行轮询：上一轮结束后才安排下一轮，refresh 复用 in-flight 请求。
 * stop 会同时取消在途请求并清理定时器，旧请求结束时不会再次调度。
 */
export function createSerialPoller({ intervalMs, runImmediately = true, task, onError }: SerialPollerOptions): SerialPoller {
  let stopped = true;
  let lifecycle = 0;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let controller: AbortController | null = null;
  let inFlight: Promise<void> | null = null;

  const clearTimer = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
  };

  const schedule = (currentLifecycle: number) => {
    if (stopped || lifecycle !== currentLifecycle || timer !== null) return;
    timer = setTimeout(() => {
      timer = null;
      void run(currentLifecycle);
    }, intervalMs);
  };

  const run = (currentLifecycle: number): Promise<void> => {
    if (stopped || lifecycle !== currentLifecycle) return Promise.resolve();
    if (inFlight) return inFlight;

    clearTimer();
    const requestController = new AbortController();
    controller = requestController;
    const request = Promise.resolve()
      .then(() => task(requestController.signal))
      .catch((error: unknown) => {
        if (!stopped && lifecycle === currentLifecycle) onError?.(error);
      })
      .finally(() => {
        if (controller === requestController) controller = null;
        if (inFlight === request) inFlight = null;
        schedule(currentLifecycle);
      });
    inFlight = request;
    return request;
  };

  return {
    start() {
      if (!stopped) return;
      stopped = false;
      const currentLifecycle = ++lifecycle;
      if (runImmediately) void run(currentLifecycle);
      else schedule(currentLifecycle);
    },
    stop() {
      if (stopped) return;
      stopped = true;
      lifecycle += 1;
      clearTimer();
      controller?.abort();
      controller = null;
      inFlight = null;
    },
    refresh() {
      if (stopped) return Promise.resolve();
      return run(lifecycle);
    },
  };
}
