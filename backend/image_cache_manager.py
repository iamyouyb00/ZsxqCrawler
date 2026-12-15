"""
图片缓存管理器
负责下载、缓存和提供本地图片服务
"""

import os
import hashlib
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit
import requests
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import urlparse

from .image_blob_store import _guess_content_type, is_placeholder_image


MAX_IMAGE_BYTES = 20 * 1024 * 1024
TRUSTED_IMAGE_HOSTS = {"images.zsxq.com", "file.zsxq.com"}
DEFAULT_IMAGE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
    "Referer": "https://wx.zsxq.com/",
    "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}


def _url_host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().rstrip(".")


def validate_image_url(url: str) -> str:
    """校验图片地址及 DNS 结果，阻止图片下载访问内网或非可信目标。"""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("图片 URL 不能为空")
    if any(ord(character) < 32 or ord(character) == 127 for character in url):
        raise ValueError("图片 URL 包含非法控制字符")

    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise ValueError("图片 URL 格式无效") from exc

    if parsed.scheme.lower() != "https" or parsed.username is not None or parsed.password is not None:
        raise ValueError("图片 URL 必须是不含凭据的 HTTPS 地址")
    if port not in (None, 443):
        raise ValueError("图片 URL 仅允许 HTTPS 默认端口")
    if host not in TRUSTED_IMAGE_HOSTS:
        raise ValueError("图片域名不在知识星球白名单内")

    try:
        addresses = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError("图片域名解析失败") from exc
    if not addresses:
        raise ValueError("图片域名解析失败")

    for address in addresses:
        try:
            resolved_ip = ipaddress.ip_address(address[4][0].split("%", 1)[0])
        except ValueError as exc:
            raise ValueError("图片域名解析结果无效") from exc
        if not resolved_ip.is_global:
            raise ValueError("图片域名解析到非公网地址")
    return url


def _build_request_headers(
    url: str,
    cookie: Optional[str],
    base_headers: Optional[dict] = None,
    cookie_host: Optional[str] = None,
) -> dict:
    """构造请求头；Cookie 只允许发送给最初校验通过的目标主机。"""
    headers = dict(DEFAULT_IMAGE_HEADERS)
    if base_headers:
        headers.update(base_headers)
    for name in list(headers):
        if name.lower() == "cookie":
            headers.pop(name, None)

    host = _url_host(url)
    if (
        cookie
        and cookie != "your_cookie_here"
        and host in TRUSTED_IMAGE_HOSTS
        and host == (cookie_host or host)
    ):
        headers["Cookie"] = cookie
    return headers


def download_image_bytes(
    url: str,
    timeout: int = 30,
    cookie: Optional[str] = None,
    headers: Optional[dict] = None,
    cookie_provider=None,
) -> Tuple[bytes, str]:
    """安全下载图片字节，统一执行 URL、DNS、重定向与 20MB 限制。"""
    current_url = validate_image_url(url)
    initial_host = _url_host(current_url)
    resolved_cookie = cookie
    if cookie_provider is not None:
        try:
            resolved_cookie = cookie_provider()
        except Exception:
            resolved_cookie = None

    response = None
    try:
        for _ in range(6):
            response = requests.get(
                current_url,
                headers=_build_request_headers(
                    current_url,
                    resolved_cookie,
                    base_headers=headers,
                    cookie_host=initial_host,
                ),
                timeout=(min(timeout, 10), timeout),
                stream=True,
                allow_redirects=False,
            )
            if response.is_redirect:
                location = response.headers.get("Location", "")
                if not location:
                    raise ValueError("图片重定向缺少 Location")
                next_url = validate_image_url(urljoin(current_url, location))
                response.close()
                response = None
                current_url = next_url
                continue

            response.raise_for_status()
            content_type = response.headers.get("content-type", "").split(";", 1)[0].lower().strip()
            if content_type and not (
                content_type.startswith("image/") or content_type == "application/octet-stream"
            ):
                raise ValueError("响应不是图片内容")

            content_length_header = response.headers.get("Content-Length")
            try:
                content_length = int(content_length_header or 0)
            except (TypeError, ValueError) as exc:
                raise ValueError("图片 Content-Length 无效") from exc
            if content_length < 0:
                raise ValueError("图片 Content-Length 无效")
            if content_length > MAX_IMAGE_BYTES:
                raise ValueError("图片超过 20MB 大小限制")

            raw = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                if not chunk:
                    continue
                if len(raw) + len(chunk) > MAX_IMAGE_BYTES:
                    raise ValueError("图片超过 20MB 大小限制")
                raw.extend(chunk)
            if not raw:
                raise ValueError("下载内容为空")
            if content_length and len(raw) != content_length:
                raise ValueError("图片下载不完整")
            raw_bytes = bytes(raw)
            if is_placeholder_image(raw_bytes):
                raise ValueError("知识星球防盗链占位图（Cookie 无效或图片链接已过期，需重新采集话题）")

            guessed = _guess_content_type(raw_bytes)
            if guessed == "application/octet-stream" and not content_type.startswith("image/"):
                raise ValueError("下载内容不是有效图片")
            if not content_type.startswith("image/"):
                content_type = guessed
            return raw_bytes, content_type

        raise ValueError("图片重定向次数过多")
    finally:
        if response is not None:
            response.close()


def _is_placeholder_file(path: Path) -> bool:
    """已缓存文件的占位图检测：真图通常远大于 8KB，避免重复读取大文件。"""
    try:
        if path.stat().st_size > 8192:
            return False
        return is_placeholder_image(path.read_bytes())
    except OSError:
        return False


class ImageCacheManager:
    """图片缓存管理器"""

    def __init__(self, cache_dir: str = "cache/images"):
        """
        初始化图片缓存管理器

        Args:
            cache_dir: 缓存目录路径
        """
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        # 由 main 注入：按 group_id 获取该群账号 Cookie
        self.cookie_provider = None

        # 支持的图片格式
        self.supported_formats = {
            'image/jpeg': '.jpg',
            'image/jpg': '.jpg',
            'image/png': '.png',
            'image/gif': '.gif',
            'image/webp': '.webp',
            'image/bmp': '.bmp'
        }
        
        # 默认请求头
        self.headers = dict(DEFAULT_IMAGE_HEADERS)
    
    def _get_cache_key(self, url: str) -> str:
        """
        根据URL生成缓存键
        
        Args:
            url: 图片URL
            
        Returns:
            缓存键（文件名前缀）
        """
        return hashlib.md5(url.encode('utf-8')).hexdigest()
    
    def _get_file_extension(self, content_type: str, url: str) -> str:
        """
        根据Content-Type和URL获取文件扩展名
        
        Args:
            content_type: HTTP响应的Content-Type
            url: 图片URL
            
        Returns:
            文件扩展名
        """
        # 优先使用Content-Type
        if content_type in self.supported_formats:
            return self.supported_formats[content_type]
        
        # 从URL路径推断
        parsed_url = urlparse(url)
        path = parsed_url.path.lower()
        for ext in ['.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp']:
            if path.endswith(ext):
                return ext if ext != '.jpeg' else '.jpg'
        
        # 默认使用jpg
        return '.jpg'
    
    def _get_cache_path(self, url: str, content_type: str = None) -> Path:
        """
        获取缓存文件路径
        
        Args:
            url: 图片URL
            content_type: 内容类型
            
        Returns:
            缓存文件路径
        """
        cache_key = self._get_cache_key(url)
        
        # 如果已存在文件，直接返回
        for ext in ['.jpg', '.png', '.gif', '.webp', '.bmp']:
            existing_file = self.cache_dir / f"{cache_key}{ext}"
            if existing_file.exists():
                return existing_file
        
        # 生成新文件路径
        extension = self._get_file_extension(content_type or '', url)
        return self.cache_dir / f"{cache_key}{extension}"
    
    def is_cached(self, url: str) -> bool:
        """
        检查图片是否已缓存
        
        Args:
            url: 图片URL
            
        Returns:
            是否已缓存
        """
        if not url:
            return False
            
        cache_key = self._get_cache_key(url)
        
        # 检查是否存在任何格式的缓存文件；历史上误缓存的占位图视为未缓存
        for ext in ['.jpg', '.png', '.gif', '.webp', '.bmp']:
            cache_file = self.cache_dir / f"{cache_key}{ext}"
            if cache_file.exists():
                if _is_placeholder_file(cache_file):
                    try:
                        cache_file.unlink()
                    except OSError:
                        pass
                    continue
                return True

        return False
    
    def get_cached_path(self, url: str) -> Optional[Path]:
        """
        获取已缓存图片的路径
        
        Args:
            url: 图片URL
            
        Returns:
            缓存文件路径，如果不存在则返回None
        """
        if not self.is_cached(url):
            return None
        
        cache_key = self._get_cache_key(url)
        
        # 查找存在的缓存文件；占位图一律不返回
        for ext in ['.jpg', '.png', '.gif', '.webp', '.bmp']:
            cache_file = self.cache_dir / f"{cache_key}{ext}"
            if cache_file.exists() and not _is_placeholder_file(cache_file):
                return cache_file

        return None
    
    def _request_headers(self, group_id: Optional[str] = None, url: str = "") -> dict:
        """仅向可信图片域名注入账号 Cookie，避免跨域泄露凭据。"""
        host = _url_host(url)
        cookie = None
        if group_id and self.cookie_provider and host in TRUSTED_IMAGE_HOSTS:
            try:
                cookie = self.cookie_provider(str(group_id))
            except Exception:
                cookie = None
        return _build_request_headers(url, cookie, base_headers=self.headers, cookie_host=host)

    def download_and_cache(
        self,
        url: str,
        timeout: int = 30,
        group_id: Optional[str] = None,
    ) -> Tuple[bool, Optional[Path], Optional[str]]:
        """
        下载并缓存图片；命中 Cookie、拒绝防盗链占位图。

        Returns:
            (是否成功, 缓存文件路径, 错误信息)
        """
        if not url:
            return False, None, "URL为空"

        try:
            # 检查是否已缓存（占位图缓存会被 is_cached 清理并视为未命中）
            if self.is_cached(url):
                cached_path = self.get_cached_path(url)
                return True, cached_path, None

            cookie_provider = None
            if group_id and self.cookie_provider:
                provider = self.cookie_provider

                def cookie_provider() -> "object":
                    """延迟读取该群当前 Cookie，供图片下载复用。"""
                    return provider(str(group_id))

            raw, content_type = download_image_bytes(
                url,
                timeout=timeout,
                headers=self.headers,
                cookie_provider=cookie_provider,
            )
            if content_type not in self.supported_formats:
                return False, None, f"不支持的图片格式: {content_type}"

            cache_path = self._get_cache_path(url, content_type)
            part_path = cache_path.with_name(cache_path.name + f".{os.getpid()}.part")
            try:
                with open(part_path, 'wb') as f:
                    f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(part_path, cache_path)
                return True, cache_path, None
            finally:
                try:
                    part_path.unlink(missing_ok=True)
                except OSError:
                    pass

        except requests.exceptions.RequestException as e:
            return False, None, f"下载失败: {str(e)}"
        except Exception as e:
            return False, None, f"缓存失败: {str(e)}"
    
    def get_cache_info(self) -> dict:
        """
        获取缓存统计信息
        
        Returns:
            缓存统计信息
        """
        if not self.cache_dir.exists():
            return {
                "total_files": 0,
                "total_size": 0,
                "cache_dir": str(self.cache_dir)
            }
        
        total_files = 0
        total_size = 0
        
        for file_path in self.cache_dir.iterdir():
            if file_path.is_file():
                total_files += 1
                total_size += file_path.stat().st_size
        
        return {
            "total_files": total_files,
            "total_size": total_size,
            "total_size_mb": round(total_size / (1024 * 1024), 2),
            "cache_dir": str(self.cache_dir)
        }
    
    def clear_cache(self) -> Tuple[bool, str]:
        """
        清空缓存
        
        Returns:
            (是否成功, 消息)
        """
        try:
            if not self.cache_dir.exists():
                return True, "缓存目录不存在"
            
            deleted_count = 0
            for file_path in self.cache_dir.iterdir():
                if file_path.is_file():
                    file_path.unlink()
                    deleted_count += 1
            
            return True, f"已删除 {deleted_count} 个缓存文件"
            
        except Exception as e:
            return False, f"清空缓存失败: {str(e)}"


# 全局缓存管理器实例字典，按群组ID存储
_cache_managers = {}


def _group_cookie_provider(group_id: str):
    """延迟导入避免与账号域形成循环依赖（实现已在 crawler_registry，不经 main 转手）。"""
    from .crawler_registry import get_cookie_for_group

    return get_cookie_for_group(str(group_id))


def get_image_cache_manager(group_id: str = None) -> ImageCacheManager:
    """
    获取图片缓存管理器实例

    Args:
        group_id: 群组ID，如果提供则使用群组专用缓存目录

    Returns:
        图片缓存管理器实例
    """
    global _cache_managers

    if group_id:
        # 使用群组专用缓存目录
        if group_id not in _cache_managers:
            from .db_path_manager import get_db_path_manager
            path_manager = get_db_path_manager()
            # 在群组数据库目录下创建images子目录
            db_dir = path_manager.get_group_data_dir(group_id)
            cache_dir = db_dir / "images"
            manager = ImageCacheManager(str(cache_dir))
            manager.cookie_provider = _group_cookie_provider
            _cache_managers[group_id] = manager
        return _cache_managers[group_id]
    else:
        # 使用默认全局缓存目录
        if 'default' not in _cache_managers:
            manager = ImageCacheManager()
            manager.cookie_provider = _group_cookie_provider
            _cache_managers['default'] = manager
        return _cache_managers['default']


def clear_group_cache_manager(group_id: str):
    """清除指定群组的缓存管理器实例"""
    global _cache_managers
    if group_id in _cache_managers:
        del _cache_managers[group_id]
