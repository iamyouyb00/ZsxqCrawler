'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ImageOff, Loader2, RotateCcw, Wrench } from 'lucide-react';
import { toast } from 'sonner';
import Lightbox from 'yet-another-react-lightbox';
import Zoom from 'yet-another-react-lightbox/plugins/zoom';
import Fullscreen from 'yet-another-react-lightbox/plugins/fullscreen';
import { apiClient } from '@/lib/api';
import { imageLoadQueue, type ImageLoadKind } from '@/lib/image-load-queue';

interface ImageVariant {
  url?: string;
  width?: number;
  height?: number;
  size?: number;
}

interface ImageData {
  image_id?: string | number;
  /** 来源：'local' | 'network' | 'unavailable' 或 'account|local' 混合来源 */
  source?: 'local' | 'network' | 'unavailable' | 'account|local';
  original?: ImageVariant;
  large?: ImageVariant;
  thumbnail?: ImageVariant;
}

interface ImageGalleryProps {
  images: ImageData[];
  className?: string;
  size?: 'small' | 'medium' | 'large';
  groupId?: string;
}

type ResolvedKind = ImageLoadKind | 'none';

interface ResolvedImage {
  key: string;
  url: string;
  kind: ResolvedKind;
}

/** 首屏之外提前多远开始加载 */
const LAZY_ROOT_MARGIN = '300px';
/** 单个失败图片的自动重试次数（人为“重新加载”不受此限制） */
const MAX_RETRIES = 2;
const RETRY_DELAYS_MS = [800, 2000];

/** 提取来源前缀，兼容 'account|local' 这种混合来源 */
const sourcePrefix = (src: string | undefined) => (src ? src.split('|')[0] : '');

const remoteUrlFor = (image: ImageData) => (
  image.large?.url || image.original?.url || image.thumbnail?.url || ''
);

const imageKey = (image: ImageData, index: number) => String(image.image_id ?? `index-${index}`);

/**
 * 把一张图解析成固定的加载目标。
 *
 * 这里只依赖 props 值，不依赖任何失败状态：同一个 image_id 在整个生命周期内
 * 始终得到同一个 URL，避免「失败一次就换源」导致的反复重新加载（视觉抖动）。
 */
const resolveImage = (image: ImageData, index: number, groupId?: string): ResolvedImage => {
  const key = imageKey(image, index);
  const imageId = image.image_id;
  const hasId = imageId !== undefined && imageId !== null && imageId !== '';
  if (sourcePrefix(image.source) === 'local' && groupId && hasId) {
    return { key, url: apiClient.getDbImageUrl(groupId, imageId), kind: 'local' };
  }
  const remote = remoteUrlFor(image);
  if (remote) {
    // 不能直接把远端 URL 交给 <img>：知识星球有防盗链，必须走后端代理
    return { key, url: apiClient.getProxyImageUrl(remote, groupId), kind: 'network' };
  }
  return { key, url: '', kind: 'none' };
};

interface ImageTileProps {
  index: number;
  resolved: ResolvedImage;
  sizeClass: string;
  total: number;
  resetToken: number;
  onFailed: (key: string) => void;
  onLoaded: (key: string) => void;
  onOpen: (key: string) => void;
}

const ImageTile: React.FC<ImageTileProps> = ({
  resolved,
  index,
  sizeClass,
  total,
  resetToken,
  onFailed,
  onLoaded,
  onOpen,
}) => {
  const boxRef = useRef<HTMLDivElement | null>(null);
  const releaseRef = useRef<(() => void) | null>(null);
  const retryTimerRef = useRef<number | null>(null);

  const [inView, setInView] = useState(false);
  /** 已获批的请求批次；只有当前批次的图片才允许真的发起请求 */
  const [grantedId, setGrantedId] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [retryNonce, setRetryNonce] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const [exhausted, setExhausted] = useState(false);

  const requestId = `${resetToken}-${attempt}-${retryNonce}`;

  const releaseSlot = useCallback(() => {
    releaseRef.current?.();
    releaseRef.current = null;
  }, []);

  // 人为“重新加载/修复图片”后重置本地状态
  useEffect(() => {
    setAttempt(0);
    setLoaded(false);
    setExhausted(false);
  }, [resetToken]);

  // 进入视口才真正发请求：长列表翻页后新页的图片也能可靠触发，
  // 不依赖浏览器原生的懒加载启发式判断。
  useEffect(() => {
    const node = boxRef.current;
    if (!node) return;
    if (typeof IntersectionObserver === 'undefined') {
      setInView(true);
      return;
    }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        setInView(true);
        observer.disconnect();
      }
    }, { rootMargin: LAZY_ROOT_MARGIN });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  // 取并发名额：网络图只占少量名额，保证同源的本地 BLOB 永远有连接可用
  useEffect(() => {
    if (!inView || !resolved.url || exhausted) return undefined;
    const kind: ImageLoadKind = resolved.kind === 'network' ? 'network' : 'local';
    const slot = imageLoadQueue.acquire(kind);
    let disposed = false;
    slot.promise.then((release) => {
      if (disposed) {
        release();
        return;
      }
      releaseRef.current = release;
      setGrantedId(requestId);
    });
    return () => {
      disposed = true;
      slot.cancel();
      releaseSlot();
    };
  }, [inView, resolved.url, resolved.kind, exhausted, requestId, releaseSlot]);

  useEffect(() => () => {
    if (retryTimerRef.current !== null) {
      window.clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    releaseSlot();
  }, [releaseSlot]);

  const src = useMemo(() => {
    // 只有当前批次拿到名额后才发请求：连点“重新加载”也不会瞬间灌满连接
    if (grantedId !== requestId || !resolved.url) return '';
    const separator = resolved.url.includes('?') ? '&' : '?';
    return `${resolved.url}${separator}_img=${requestId}`;
  }, [grantedId, requestId, resolved.url]);

  const handleLoad = () => {
    setLoaded(true);
    releaseSlot();
    onLoaded(resolved.key);
  };

  const handleError = () => {
    releaseSlot();
    setGrantedId(null);
    if (attempt < MAX_RETRIES) {
      const delay = RETRY_DELAYS_MS[attempt] ?? 2000;
      retryTimerRef.current = window.setTimeout(() => {
        retryTimerRef.current = null;
        setLoaded(false);
        setAttempt((prev) => prev + 1);
      }, delay);
      return;
    }
    setExhausted(true);
    onFailed(resolved.key);
  };

  const retryNow = () => {
    if (retryTimerRef.current !== null) {
      window.clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    setGrantedId(null);
    setLoaded(false);
    setExhausted(false);
    setAttempt(0);
    setRetryNonce((prev) => prev + 1);
  };

  const badge = resolved.kind === 'local' ? '本地' : resolved.kind === 'network' ? '网络' : '不可用';
  const badgeClass = resolved.kind === 'local'
    ? 'bg-emerald-600/85'
    : resolved.kind === 'network'
      ? 'bg-sky-600/85'
      : 'bg-gray-500/85';

  return (
    <div ref={boxRef} className={`relative flex-shrink-0 ${sizeClass}`}>
      {src && !exhausted && (
        <img
          src={src}
          alt={`话题图片 ${index + 1}`}
          className={`absolute inset-0 w-full h-full rounded-lg border border-gray-200 object-cover transition-opacity duration-200 ${
            loaded ? 'opacity-100 cursor-pointer hover:opacity-90' : 'opacity-0'
          }`}
          decoding="async"
          loading="eager"
          draggable={false}
          onLoad={handleLoad}
          onError={handleError}
          onClick={() => onOpen(resolved.key)}
        />
      )}

      {!loaded && !exhausted && (
        <div className="absolute inset-0 rounded-lg border border-gray-200 bg-gray-50 flex items-center justify-center">
          <Loader2 className="w-4 h-4 animate-spin text-gray-300" />
        </div>
      )}

      {exhausted && (
        <button
          type="button"
          onClick={retryNow}
          title="点击重新加载这张图片"
          className="absolute inset-0 rounded-lg border border-dashed border-gray-300 bg-gray-50 flex flex-col items-center justify-center text-gray-400 cursor-pointer hover:border-blue-300 hover:text-blue-500"
        >
          <ImageOff className="w-5 h-5" />
          <span className="mt-1 text-[10px]">加载失败</span>
          <span className="text-[10px]">点击重试</span>
        </button>
      )}

      <span className={`absolute bottom-1 left-1 rounded px-1.5 py-0.5 text-[10px] text-white ${badgeClass}`}>
        {badge}
      </span>
      {total > 1 && (
        <div className="absolute top-1 right-1 bg-black bg-opacity-60 text-white text-xs px-1.5 py-0.5 rounded">
          {index + 1}/{total}
        </div>
      )}
    </div>
  );
};

const ImageGallery: React.FC<ImageGalleryProps> = ({ images, className = '', size = 'medium', groupId }) => {
  const [lightboxOpen, setLightboxOpen] = useState(false);
  const [currentImageIndex, setCurrentImageIndex] = useState(0);
  /** 人为重试的版本号；参与图片 URL，用于强制绕过浏览器/失败缓存 */
  const [resetToken, setResetToken] = useState(0);
  const [failedKeys, setFailedKeys] = useState<Set<string>>(() => new Set());
  const [repairing, setRepairing] = useState(false);

  const resolvedImages = useMemo(
    () => (images || []).map((image, index) => resolveImage(image, index, groupId)),
    [images, groupId],
  );
  const displayable = useMemo(() => resolvedImages.filter((item) => item.url), [resolvedImages]);

  const handleFailed = useCallback((key: string) => {
    setFailedKeys((prev) => (prev.has(key) ? prev : new Set(prev).add(key)));
  }, []);

  const handleLoaded = useCallback((key: string) => {
    setFailedKeys((prev) => {
      if (!prev.has(key)) return prev;
      const next = new Set(prev);
      next.delete(key);
      return next;
    });
  }, []);

  const getSizeClasses = () => {
    switch (size) {
      case 'small': return 'w-16 h-16';
      case 'large': return 'w-40 h-40';
      default: return 'w-32 h-32';
    }
  };

  /** 前端重试：清空失败记录，并让所有图片换一个 URL 重新请求 */
  const reloadImages = useCallback(() => {
    setFailedKeys(new Set());
    setResetToken((prev) => prev + 1);
  }, []);

  /** 后端修复：清零 blob_skip_at 并重新排队入库（修复误标跳过/未入库的图片） */
  const repairImages = async () => {
    if (!groupId || repairing) return;
    setRepairing(true);
    try {
      const result = await apiClient.retrySkippedImages(groupId);
      toast.success(result.message || '已重置跳过标记，正在重新入库');
      reloadImages();
    } catch (error: any) {
      toast.error(error?.message || '启动图片修复失败');
    } finally {
      setRepairing(false);
    }
  };

  const handleOpen = useCallback((key: string) => {
    const index = displayable.findIndex((item) => item.key === key);
    if (index < 0) return;
    setCurrentImageIndex(index);
    setLightboxOpen(true);
  }, [displayable]);

  if (!images || images.length === 0) return null;

  const lightboxSlides = displayable.map((item) => ({
    src: item.url,
    alt: '话题图片',
    description: item.kind === 'local' ? '来源：本地' : '来源：网络',
  }));

  return (
    <div className={`relative space-y-2 w-full max-w-full overflow-hidden ${className}`}>
      <div className="flex gap-2 overflow-x-auto pb-2 w-full">
        {resolvedImages.map((resolved, index) => (
          <ImageTile
            key={resolved.key}
            resolved={resolved}
            index={index}
            total={images.length}
            sizeClass={getSizeClasses()}
            resetToken={resetToken}
            onFailed={handleFailed}
            onLoaded={handleLoaded}
            onOpen={handleOpen}
          />
        ))}
      </div>

      {/* 修复入口用浮层呈现：出现/消失都不会改变文档流高度，避免页面抖动 */}
      {failedKeys.size > 0 && (
        <div className="absolute bottom-1 right-1 z-10 flex items-center gap-1 rounded-md bg-white/95 px-1.5 py-1 shadow-sm ring-1 ring-gray-200">
          <button
            type="button"
            onClick={reloadImages}
            className="text-xs text-blue-600 cursor-pointer flex items-center gap-1 hover:text-blue-700"
            title="清空失败记录并重新请求图片"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            <span className="hidden sm:inline">重新加载</span>
          </button>
          {groupId && (
            <button
              type="button"
              onClick={() => void repairImages()}
              disabled={repairing}
              className="text-xs text-orange-600 cursor-pointer flex items-center gap-1 hover:text-orange-700 disabled:opacity-50 disabled:cursor-not-allowed"
              title="清零该群组图片的跳过标记并重新入库"
            >
              <Wrench className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">{repairing ? '修复中…' : '修复图片'}</span>
            </button>
          )}
        </div>
      )}

      <Lightbox
        open={lightboxOpen}
        close={() => setLightboxOpen(false)}
        slides={lightboxSlides}
        index={currentImageIndex}
        plugins={[Zoom, Fullscreen]}
        carousel={{ finite: displayable.length <= 1 }}
        zoom={{
          maxZoomPixelRatio: 3,
          zoomInMultiplier: 2,
          doubleTapDelay: 300,
          doubleClickDelay: 300,
          doubleClickMaxStops: 2,
          keyboardMoveDistance: 300,
          wheelZoomDistanceFactor: 10,
          pinchZoomDistanceFactor: 10,
          scrollToZoom: true,
        }}
        render={{
          buttonPrev: displayable.length <= 1 ? () => null : undefined,
          buttonNext: displayable.length <= 1 ? () => null : undefined,
        }}
        styles={{
          container: {
            backgroundColor: 'rgba(0, 0, 0, 0.9)',
            zIndex: 9999,
            position: 'fixed',
            top: 0,
            left: 0,
            width: '100vw',
            height: '100vh',
          },
        }}
        animation={{ fade: 300, swipe: 500, zoom: 200 }}
      />
    </div>
  );
};

export default ImageGallery;
