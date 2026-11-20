#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
打包路径适配模块

在 PyInstaller 打包后，资源文件位于临时目录或应用目录中。
本模块提供统一的路径获取接口，兼容开发环境和打包环境。
"""

import os
import sys
from pathlib import Path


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


def get_data_dir() -> str:
    """
    获取用户数据目录（数据库、配置、日志、下载文件）

    优先级：
    1. 环境变量 ZSXQ_DATA_DIR（由 Electron 主进程注入）
       - 绿色便携版：便携版 exe 所在目录
       - 安装版：exe 所在安装目录（不可写时回退到系统 userData 目录）
    2. 打包环境：可执行文件所在目录
    3. 开发环境：项目根目录
    """
    env_dir = (os.getenv("ZSXQ_DATA_DIR") or "").strip()
    if env_dir:
        env_dir = os.path.abspath(os.path.expanduser(env_dir))
        os.makedirs(env_dir, exist_ok=True)
        return env_dir
    return get_project_root()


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
