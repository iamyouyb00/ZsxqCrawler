'use client';

import React, { useState } from 'react';
import { ImageOff } from 'lucide-react';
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
  source?: 'local' | 'network' | 'unavailable';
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

  if (!images || images.length === 0) return null;

  const imageKey = (image: ImageData, index = 0) => String(image.image_id ?? `index-${index}`);
  const remoteUrlFor = (image: ImageData) => image.large?.url || image.original?.url || image.thumbnail?.url || '';
  const failureKeyFor = (image: ImageData, index = 0) => (
    `${imageKey(image, index)}:${image.source ?? 'unknown'}:${remoteUrlFor(image)}`
  );
  const blobUrlFor = (image: ImageData, index = 0) => {
    // 后端已明确来源时，网络图片不再先请求一次必然 404 的本地接口。
    if (image.source === 'network' || image.source === 'unavailable') return '';
    if (!groupId || image.image_id === undefined || image.image_id === null || image.image_id === '') return '';
    if (blobFailed.has(failureKeyFor(image, index))) return '';
    return apiClient.getDbImageUrl(groupId, image.image_id);
  };
  const displayUrlFor = (image: ImageData, index = 0) => blobUrlFor(image, index) || remoteUrlFor(image);
  const displaySourceFor = (image: ImageData, index = 0): 'local' | 'network' | 'unavailable' => {
    if (image.source === 'unavailable') return 'unavailable';
    if (blobUrlFor(image, index)) return 'local';
    const remoteUrl = remoteUrlFor(image);
    if (!remoteUrl || networkFailed.has(failureKeyFor(image, index))) return 'unavailable';
    return 'network';
  };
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
                  src={source === 'local' ? displayUrl : apiClient.getProxyImageUrl(displayUrl, groupId)}
                  alt={`话题图片 ${index + 1}`}
                  className="w-full h-full rounded-lg border border-gray-200 cursor-pointer hover:opacity-90 transition-opacity object-cover"
                  loading="lazy"
                  decoding="async"
                  onClick={() => handleThumbnailClick(image, index)}
                  onError={() => {
                    const failureKey = failureKeyFor(image, index);
                    if (source === 'local') {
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
