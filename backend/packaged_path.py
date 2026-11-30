#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
打包路径适配模块

在 PyInstaller 打包后，资源文件位于临时目录或应用目录中。
本模块提供统一的路径获取接口，兼容开发环境和打包环境。
"""

import os
import shutil
import sys
from typing import List, Optional


def is_packaged() -> bool:
    """检测是否运行在 PyInstaller 打包环境中"""
    return getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS')


def get_project_root() -> str:
    """
    获取项目根目录

    开发环境：backend 目录的上一级（即项目根目录）
    打包环境：可执行文件所在目录
    """
    if is_packaged():
        # PyInstaller onefile 模式：sys.executable 指向解压后的临时目录
        # PyInstaller onedir 模式：sys.executable 指向可执行文件
        # 统一使用可执行文件所在目录作为项目根目录
        return os.path.dirname(sys.executable)
    else:
        # 开发环境：backend/packaged_path.py -> backend -> 项目根目录
        return os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


# 开发模式下与安装版共用的 userData 目录名，与 package.json 的 name 保持一致。
_DESKTOP_APP_DIRNAME = "zsxq-crawler-desktop"


def _desktop_user_data_dir() -> str:
    """推算 Electron userData 目录，供开发/直接运行后端时复用同一份数据。"""
    if sys.platform == "win32":
        roaming = os.getenv("APPDATA") or os.path.join(
            os.path.expanduser("~"), "AppData", "Roaming"
        )
        return os.path.join(roaming, _DESKTOP_APP_DIRNAME)
    if sys.platform == "darwin":
        return os.path.join(
            os.path.expanduser("~"), "Library", "Application Support", _DESKTOP_APP_DIRNAME
        )
    return os.path.join(
        os.getenv("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"),
        _DESKTOP_APP_DIRNAME,
    )


def get_data_dir() -> str:
    """
    获取用户数据目录（数据库、配置、日志、下载文件）

    优先级：
    1. 环境变量 ZSXQ_DATA_DIR（由 Electron 主进程注入）
       - 绿色便携版：便携版 exe 所在目录
       - 安装版：Electron userData 目录
    2. 打包环境：可执行文件所在目录
    3. 开发/直接运行：Electron userData 目录（与安装版同一份数据）

    开发模式曾回退到项目根目录，导致 `npm run dev`、直接跑 backend 脚本与安装版
    各自维护一份互不包含的库（话题、已入库图片、图片入库进度都会分裂）。
    这里统一指向 userData，使所有入口读写同一份数据。
    """
    env_dir = (os.getenv("ZSXQ_DATA_DIR") or "").strip()
    if env_dir:
        env_dir = os.path.abspath(os.path.expanduser(env_dir))
        os.makedirs(env_dir, exist_ok=True)
        return env_dir
    if is_packaged():
        return get_project_root()
    fallback = _desktop_user_data_dir()
    os.makedirs(fallback, exist_ok=True)
    return fallback


def get_resource_path(relative_path: str) -> str:
    """
    获取资源文件的绝对路径

    Args:
        relative_path: 相对于数据目录的路径，如 "config.toml", "output/logs"

    Returns:
        资源文件的绝对路径
    """
    return os.path.join(get_data_dir(), relative_path)


def get_output_dir() -> str:
    """获取输出目录路径"""
    return get_resource_path("output")


def get_config_path() -> str:
    """获取配置文件路径"""
    return get_resource_path("config.toml")


def get_log_dir() -> str:
    """获取日志目录路径"""
    return get_resource_path("output/logs")


def ensure_dir(relative_path: str) -> str:
    """
    确保目录存在，返回绝对路径

    Args:
        relative_path: 相对于项目根目录的路径

    Returns:
        目录的绝对路径
    """
    path = get_resource_path(relative_path)
    os.makedirs(path, exist_ok=True)
    return path


def _candidate_ca_bundles() -> List[str]:
    """按优先级列出可能存在的 CA 证书文件。"""
    candidates: List[str] = []
    for env_name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE"):
        value = (os.getenv(env_name) or "").strip()
        if value:
            candidates.append(value)
    try:
        import certifi

        candidates.append(certifi.where())
    except Exception:
        pass
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(os.path.join(meipass, "certifi", "cacert.pem"))
    candidates.append(os.path.join(get_project_root(), "certifi", "cacert.pem"))
    return candidates


def ensure_ca_bundle() -> Optional[str]:
    """把可用的 CA 证书固定到数据目录，避免临时目录被清理后 HTTPS 全部失败。

    PyInstaller 的 certifi 运行时钩子会把 REQUESTS_CA_BUNDLE / SSL_CERT_FILE 指向
    ``<_MEIPASS>/certifi/cacert.pem``；该临时目录一旦被系统清理，requests 会直接抛
    “Could not find a suitable TLS CA certificate bundle”。启动时把证书复制一份到
    数据目录并改写环境变量，后续请求不再依赖临时目录。

    返回最终使用的证书路径；找不到可用证书时返回 None（不改写环境变量）。
    """
    target = get_resource_path(os.path.join("output", "cacert.pem"))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    source = ""
    for candidate in _candidate_ca_bundles():
        if not candidate:
            continue
        if os.path.abspath(candidate) == os.path.abspath(target):
            continue
        if os.path.isfile(candidate) and os.path.getsize(candidate) > 0:
            source = candidate
            break

    if source:
        try:
            shutil.copyfile(source, target)
        except OSError:
            # 数据目录不可写时退回源文件，至少保证本次运行可用
            target = source
    elif not (os.path.isfile(target) and os.path.getsize(target) > 0):
        return None

    os.environ["REQUESTS_CA_BUNDLE"] = target
    os.environ["CURL_CA_BUNDLE"] = target
    os.environ["SSL_CERT_FILE"] = target
    return target
