type IntervalSource = number | (() => number);

export interface SerialPollerOptions {
  /** 固定间隔，或每次调度时求值的函数（用于按活跃/空闲切换节奏）。 */
  intervalMs: IntervalSource;
  runImmediately?: boolean;
  /** 窗口隐藏时暂停调度，恢复可见后立即补跑一轮。 */
  pauseWhenHidden?: boolean;
  task: (signal: AbortSignal) => void | Promise<void>;
  onError?: (error: unknown) => void;
}

export interface SerialPoller {
  start: () => void;
  stop: () => void;
  refresh: () => Promise<void>;
}

function resolveInterval(source: IntervalSource): number {
  const value = typeof source === 'function' ? source() : source;
  return Number.isFinite(value) && value > 0 ? value : 0;
}

function documentHidden(): boolean {
  return typeof document !== 'undefined' && document.visibilityState === 'hidden';
}

/**
 * 串行轮询：上一轮结束后才安排下一轮，refresh 复用 in-flight 请求。
 * stop 会同时取消在途请求并清理定时器，旧请求结束时不会再次调度。
 *
 * intervalMs 支持函数：概览页据此在「有活跃任务 / 空闲」之间切换节奏。
 * pauseWhenHidden 开启后，窗口隐藏时不再调度（也不再补跑），
 * 恢复可见时立即跑一轮——避免应用常驻托盘时整夜空转。
 */
export function createSerialPoller({
  intervalMs,
  runImmediately = true,
  pauseWhenHidden = false,
  task,
  onError,
}: SerialPollerOptions): SerialPoller {
  let stopped = true;
  let paused = false;
  let lifecycle = 0;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let controller: AbortController | null = null;
  let inFlight: Promise<void> | null = null;
  let visibilityHandler: (() => void) | null = null;

  const clearTimer = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
  };

  const detachVisibility = () => {
    if (visibilityHandler && typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', visibilityHandler);
    }
    visibilityHandler = null;
  };

  const schedule = (currentLifecycle: number) => {
    if (stopped || paused || lifecycle !== currentLifecycle || timer !== null) return;
    timer = setTimeout(() => {
      timer = null;
      void run(currentLifecycle);
    }, resolveInterval(intervalMs));
  };

  const run = (currentLifecycle: number): Promise<void> => {
    if (stopped || paused || lifecycle !== currentLifecycle) return Promise.resolve();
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

  const handleVisibility = (currentLifecycle: number) => {
    if (stopped || lifecycle !== currentLifecycle) return;
    if (documentHidden()) {
      if (!paused) {
        paused = true;
        clearTimer();
      }
      return;
    }
    if (!paused) return;
    paused = false;
    void run(currentLifecycle);
  };

  const attachVisibility = (currentLifecycle: number) => {
    if (!pauseWhenHidden || typeof document === 'undefined') return;
    visibilityHandler = () => handleVisibility(currentLifecycle);
    document.addEventListener('visibilitychange', visibilityHandler);
    if (documentHidden()) paused = true;
  };

  return {
    start() {
      if (!stopped) return;
      stopped = false;
      paused = false;
      const currentLifecycle = ++lifecycle;
      attachVisibility(currentLifecycle);
      if (runImmediately) void run(currentLifecycle);
      else schedule(currentLifecycle);
    },
    stop() {
      if (stopped) return;
      stopped = true;
      paused = false;
      lifecycle += 1;
      clearTimer();
      detachVisibility();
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