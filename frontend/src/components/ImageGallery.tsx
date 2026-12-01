'use client';

import React, { useState } from 'react';
import { ImageOff, RotateCcw, Wrench } from 'lucide-react';
import { toast } from 'sonner';
import Lightbox from 'yet-another-react-lightbox';
import Zoom from 'yet-another-react-lightbox/plugins/zoom';
import Fullscreen from 'yet-another-react-lightbox/plugins/fullscreen';
import { apiClient } from '@/lib/api';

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

const ImageGallery: React.FC<ImageGalleryProps> = ({ images, className = '', size = 'medium', groupId }) => {
  const [lightboxOpen, setLightboxOpen] = useState(false);
  const [currentImageIndex, setCurrentImageIndex] = useState(0);
  const [blobFailed, setBlobFailed] = useState<Set<string>>(new Set());
  const [networkFailed, setNetworkFailed] = useState<Set<string>>(new Set());
  /** 每次手动重试递增，参与 img key 以强制重建元素、绕过失败缓存 */
  const [refreshKey, setRefreshKey] = useState(0);
  const [repairing, setRepairing] = useState(false);

  if (!images || images.length === 0) return null;

  const imageKey = (image: ImageData, index = 0) => String(image.image_id ?? `index-${index}`);
  /** 提取来源前缀，兼容 'account|local' 这种混合来源 */
  const sourcePrefix = (src: string | undefined) => (src ? src.split('|')[0] : '');
  const remoteUrlFor = (image: ImageData) => image.large?.url || image.original?.url || image.thumbnail?.url || '';
  const failureKeyFor = (image: ImageData, index = 0) => (
    `${imageKey(image, index)}:${sourcePrefix(image.source)}:${remoteUrlFor(image)}`
  );
  const blobUrlFor = (image: ImageData, index = 0) => {
    // 确定实际来源（兼容 'account|local' 等混合标记）
    const actualSource = sourcePrefix(image.source);
    // 只有当来源明确为 'local' 时，才请求本地 BLOB URL
    if (actualSource !== 'local') return '';
    if (!groupId || image.image_id === undefined || image.image_id === null || image.image_id === '') return '';
    if (blobFailed.has(failureKeyFor(image, index))) return '';
    return apiClient.getDbImageUrl(groupId, image.image_id);
  };
  const displayUrlFor = (image: ImageData, index = 0) => blobUrlFor(image, index) || remoteUrlFor(image);
  /** 判断显示来源：优先检查 actualSource，其次检查 blobUrl 是否可用 */
  const displaySourceFor = (image: ImageData, index = 0): 'local' | 'network' | 'unavailable' => {
    const actualSource = sourcePrefix(image.source);
    // 1. 来源直接标记为 'local' 或 'account|local' → 视为本地
    if (actualSource === 'local') return 'local';
    // 2. 有效的本地 BLOB URL → 显示为 local
    if (blobUrlFor(image, index)) return 'local';
    // 3. 回退：有远程 URL 且未在网络失败集合中 → 显示为 network
    const remoteUrl = remoteUrlFor(image);
    if (remoteUrl && !networkFailed.has(failureKeyFor(image, index))) return 'network';
    // 4. 否则 → 显示为 unavailable
    return 'unavailable';
  };
  /** 只保留那些有可显示来源的图片 */
  const displayableImages = images
    .map((image, index) => ({ image, index }))
    .filter(({ image, index }) => displaySourceFor(image, index) !== 'unavailable');
  const lightboxSlides = displayableImages.map(({ image, index }) => ({
    src: displaySourceFor(image, index) === 'local'
      ? blobUrlFor(image, index)
      : apiClient.getProxyImageUrl(remoteUrlFor(image), groupId),
    alt: '话题图片',
    description: displaySourceFor(image, index) === 'local' ? '来源：本地' : '来源：网络',
  }));

  const handleThumbnailClick = (image: ImageData, index: number) => {
    const displayIndex = displayableImages.findIndex((item) => item.index === index);
    if (displayIndex < 0) return;
    setCurrentImageIndex(displayIndex);
    setLightboxOpen(true);
  };

  const getSizeClasses = () => {
    switch (size) {
      case 'small': return 'w-16 h-16';
      case 'large': return 'w-40 h-40';
      default: return 'w-32 h-32';
    }
  };

  /** 前端重试：清空失败缓存并强制重建 img 元素（修复瞬时网络失败/失败缓存误判） */
  const reloadImages = () => {
    setBlobFailed(new Set());
    setNetworkFailed(new Set());
    setRefreshKey((prev) => prev + 1);
  };

  /** 后端修复：清零 blob_skip_at 并重新排队入库（修复误标跳过/未入库的图片） */
  const repairImages = async () => {
    if (!groupId || repairing) return;
    setRepairing(true);
    try {
      const result = await apiClient.retrySkippedImages(groupId);
      toast.success(result.message || `已重置跳过标记，正在重新入库`);
      // 后端会异步入库，先清前端失败缓存，稍后刷新页面即可看到本地图片
      reloadImages();
    } catch (error: any) {
      toast.error(error?.message || '启动图片修复失败');
    } finally {
      setRepairing(false);
    }
  };

  const hasUnavailable = images.some((image, index) => displaySourceFor(image, index) === 'unavailable');

  return (
    <div className={`space-y-2 w-full max-w-full overflow-hidden ${className}`}>
      <div className="flex gap-2 overflow-x-auto pb-2 w-full">
        {images.map((image, index) => {
          const key = imageKey(image, index);
          const source = displaySourceFor(image, index);
          const displayUrl = displayUrlFor(image, index);
          return (
            <div key={key} className={`relative flex-shrink-0 ${getSizeClasses()}`}>
              {source !== 'unavailable' && displayUrl ? (
                <img
                  key={`${key}-${refreshKey}`}
                  src={source === 'local' ? displayUrl : apiClient.getProxyImageUrl(displayUrl, groupId)}
                  alt={`话题图片 ${index + 1}`}
                  className="w-full h-full rounded-lg border border-gray-200 cursor-pointer hover:opacity-90 transition-opacity object-cover"
                  loading="lazy"
                  decoding="async"
                  onClick={() => handleThumbnailClick(image, index)}
                  onError={() => {
                    const failureKey = failureKeyFor(image, index);
                    // 根据当前来源类型记录失败键
                    const actualSource = sourcePrefix(image.source);
                    if (actualSource === 'local') {
                      setBlobFailed((prev) => new Set(prev).add(failureKey));
                    } else {
                      setNetworkFailed((prev) => new Set(prev).add(failureKey));
                    }
                  }}
                />
              ) : (
                <div
                  className="w-full h-full rounded-lg border border-dashed border-gray-300 bg-gray-50 flex flex-col items-center justify-center text-gray-400"
                  title={source === 'unavailable' && remoteUrlFor(image) ? '网络图片加载失败' : '该图片没有可用地址'}
                >
                  <ImageOff className="w-5 h-5" />
                  <span className="mt-1 text-[10px]">加载失败</span>
                </div>
              )}

              <span className={`absolute bottom-1 left-1 rounded px-1.5 py-0.5 text-[10px] text-white ${
                source === 'local' ? 'bg-emerald-600/85' : source === 'network' ? 'bg-sky-600/85' : 'bg-gray-500/85'
              }`}>
                {source === 'local' ? '本地' : source === 'network' ? '网络' : '不可用'}
              </span>
              {images.length > 1 && (
                <div className="absolute top-1 right-1 bg-black bg-opacity-60 text-white text-xs px-1.5 py-0.5 rounded">
                  {index + 1}/{images.length}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* 出现不可用图片时提供人为修复入口 */}
      {hasUnavailable && (
        <div className="flex items-center gap-3">
          <button
            onClick={reloadImages}
            className="text-sm text-blue-600 cursor-pointer flex items-center gap-1 hover:text-blue-700"
            title="清空前端失败缓存并重新请求图片"
          >
            <RotateCcw className="w-4 h-4" />
            重新加载
          </button>
          {groupId && (
            <button
              onClick={() => void repairImages()}
              disabled={repairing}
              className="text-sm text-orange-600 cursor-pointer flex items-center gap-1 hover:text-orange-700 disabled:opacity-50 disabled:cursor-not-allowed"
              title="清零该群组图片的跳过标记并重新入库"
            >
              <Wrench className="w-4 h-4" />
              {repairing ? '修复中…' : '修复图片'}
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
        carousel={{ finite: displayableImages.length <= 1 }}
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
          buttonPrev: displayableImages.length <= 1 ? () => null : undefined,
          buttonNext: displayableImages.length <= 1 ? () => null : undefined,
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