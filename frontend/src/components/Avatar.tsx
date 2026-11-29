'use client';

import { useEffect, useState } from 'react';

interface AvatarProps {
  src?: string;
  name?: string;
  /** 尺寸类，需同时指定宽高，例如 "h-8 w-8" */
  className?: string;
  /** 无图/加载失败时的底色渐变 */
  fallbackClassName?: string;
}

/**
 * 头像组件：加载失败时用姓名首字兜底。
 *
 * 旧写法在 onError 里把图片地址换成 /default-avatar.png，但项目里并不存在该文件，
 * 地址变更后会再次触发 onError，浏览器不断重试，表现为头像持续抖动。
 * 这里改为「失败即放弃图片、改渲染纯文本」，不再产生新的图片请求。
 */
export default function Avatar({
  src,
  name,
  className = 'h-8 w-8',
  fallbackClassName = 'bg-slate-200 text-slate-600',
}: AvatarProps) {
  const [failed, setFailed] = useState(false);

  // src 变化时重置失败状态，避免换图后仍显示兜底
  useEffect(() => {
    setFailed(false);
  }, [src]);

  const initial = (name || '').trim().slice(0, 1) || '?';

  if (!src || failed) {
    return (
      <span
        aria-label={name || '用户头像'}
        title={name || undefined}
        className={`inline-flex shrink-0 select-none items-center justify-center overflow-hidden rounded-full text-xs font-medium ${fallbackClassName} ${className}`}
      >
        {initial}
      </span>
    );
  }

  return (
    <img
      src={src}
      alt={name || '用户头像'}
      loading="lazy"
      decoding="async"
      referrerPolicy="no-referrer"
      className={`shrink-0 rounded-full object-cover ${className}`}
      onError={() => setFailed(true)}
    />
  );
}