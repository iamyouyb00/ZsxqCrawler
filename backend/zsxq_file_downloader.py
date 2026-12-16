#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
知识星球文件下载器
Author: AI Assistant
Date: 2024-12-19
Description: 专门用于下载知识星球文件的工具
"""

import datetime
import json
import math
import os
import random
import sys
import time
from typing import Dict, List, Optional, Any

import requests

# Windows 控制台默认 GBK，emoji 日志会导致 UnicodeEncodeError（测试/命令行直跑时尤其明显）
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from . import rate_limit_guard
from .zsxq_file_database import ZSXQFileDatabase
from .crawl_pacing import CrawlPacer, load_crawl_settings, parse_crawl_settings
from .download_paths import (
    is_within_directory,
    resolve_download_path,
    with_conflict_suffix,
)
from .zsxq_request_profiles import (
    build_zsxq_file_stream_headers,
    build_zsxq_mobile_headers,
    is_mobile_only_error,
)
from .zsxq_retry import (
    ensure_global_max_retries,
    is_global_retry_code,
    is_retryable_error_code,
)


class FileDownloadStopped(Exception):
    """用户停止下载时抛出的专用异常，调用方不得把它计入下载失败。"""


class ZSXQFileDownloader:
    """知识星球文件下载器"""

    # 默认后台任务属性；用户手动单文件下载由 file_routes 置为 True
    via_user = False

    @staticmethod
    def _beijing_timezone() -> datetime.timezone:
        """返回知识星球接口常用的东八区时区。"""
        return datetime.timezone(datetime.timedelta(hours=8))

    @classmethod
    def _parse_time_value(cls, value: Optional[str], end_of_day: bool = False) -> Optional[datetime.datetime]:
        """解析用户输入或接口返回的时间，统一转成东八区时间。"""
        if value is None:
            return None

        text = str(value).strip()
        if not text:
            return None

        bj_tz = cls._beijing_timezone()
        try:
            if text.isdigit():
                raw_timestamp = int(text)
                if raw_timestamp > 10_000_000_000:
                    raw_timestamp = raw_timestamp / 1000
                return datetime.datetime.fromtimestamp(raw_timestamp, tz=bj_tz)

            if len(text) == 10 and text[4] == '-' and text[7] == '-':
                parsed = datetime.datetime.strptime(text, '%Y-%m-%d')
                if end_of_day:
                    parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999000)
                return parsed.replace(tzinfo=bj_tz)

            if 'T' in text and len(text) == 16:
                text = f"{text}:00"
            if text.endswith('Z'):
                text = text[:-1] + '+00:00'
            if len(text) >= 5 and text[-5] in ['+', '-'] and text[-3] != ':':
                text = text[:-2] + ':' + text[-2:]

            parsed = datetime.datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=bj_tz)
            return parsed.astimezone(bj_tz)
        except Exception:
            return None

    @classmethod
    def _resolve_time_range(
        cls,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        last_days: Optional[int] = None,
    ) -> tuple:
        """解析最近N天或自定义日期范围。"""
        bj_tz = cls._beijing_timezone()
        now = datetime.datetime.now(bj_tz)
        start_dt = cls._parse_time_value(start_time)
        end_dt = cls._parse_time_value(end_time, end_of_day=True)

        if last_days and last_days > 0:
            if end_dt is None:
                end_dt = now
            start_dt = end_dt - datetime.timedelta(days=last_days)

        if start_dt and end_dt and start_dt > end_dt:
            start_dt, end_dt = end_dt, start_dt

        return start_dt, end_dt

    @classmethod
    def _datetime_to_api_index(cls, value: datetime.datetime) -> str:
        """将时间转为文件列表接口使用的毫秒级 index。"""
        if value.tzinfo is None:
            value = value.replace(tzinfo=cls._beijing_timezone())
        return str(int(value.timestamp() * 1000))

    @classmethod
    def _format_db_time_bound(cls, value: datetime.datetime, upper: bool = False) -> str:
        """生成适合和 create_time 字符串比较的边界值。"""
        if value.tzinfo is None:
            value = value.replace(tzinfo=cls._beijing_timezone())
        value = value.astimezone(cls._beijing_timezone())
        if upper:
            return value.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + '+0800'
        return value.strftime('%Y-%m-%dT%H:%M:%S')

    def __init__(self, cookie: str, group_id: str, db_path: str = None, download_dir: str = "downloads",
                 download_interval: float = None, long_sleep_interval: float = None,
                 files_per_batch: int = None, download_interval_min: float = None,
                 download_interval_max: float = None, long_sleep_interval_min: float = None,
                 long_sleep_interval_max: float = None):
        """
        初始化文件下载器

        Args:
            cookie: 登录凭证
            group_id: 星球ID
            db_path: 数据库文件路径（如果为None，使用默认路径）
            download_dir: 下载目录
            download_interval: 单次下载间隔（秒）；None 表示跟随系统设置
            long_sleep_interval: 长休眠间隔（秒）；None 表示跟随系统设置
            files_per_batch: 下载多少文件后触发长休眠；None 表示跟随系统设置
            download_interval_min/max: 随机下载间隔范围（秒）
            long_sleep_interval_min/max: 随机长休眠范围（秒）

        未显式传入的节奏参数会回落到 config.toml 的 [crawl] 段，
        这样「采集中心 → 下载设置」对后台下载任务真正生效，且重启后不丢失。
        """
        self.cookie = self.clean_cookie(cookie)
        self.group_id = group_id
        # 最近一次列表收集过程中发生的失败次数（网络失败/存储失败/中止），供任务结果展示
        self.last_collect_errors = 0

        # 系统设置里的下载节奏（唯一出处：[crawl]）；显式传参优先于它
        try:
            pacing_settings = load_crawl_settings()
        except Exception:
            pacing_settings = parse_crawl_settings(None)

        if download_interval_min is None:
            download_interval_min = float(pacing_settings["download_interval_min"])
        if download_interval_max is None:
            download_interval_max = float(pacing_settings["download_interval_max"])
        if long_sleep_interval_min is None:
            long_sleep_interval_min = float(pacing_settings["long_sleep_interval_min"])
        if long_sleep_interval_max is None:
            long_sleep_interval_max = float(pacing_settings["long_sleep_interval_max"])
        if files_per_batch is None:
            files_per_batch = int(pacing_settings["download_files_per_batch"])

        # 下载间隔控制参数
        self.download_interval = download_interval
        self.long_sleep_interval = long_sleep_interval
        self.files_per_batch = files_per_batch
        self.current_batch_count = 0  # 当前批次已下载文件数

        # 随机区间始终可用：显式传参 → 系统设置 → 默认
        self.use_random_interval = True
        self.download_interval_min = download_interval_min
        self.download_interval_max = download_interval_max
        self.long_sleep_interval_min = long_sleep_interval_min
        self.long_sleep_interval_max = long_sleep_interval_max
        # 固定间隔模式仅在显式给出固定值时启用（此时以固定值为准，忽略随机区间）
        if download_interval is not None and long_sleep_interval is not None:
            self.use_random_interval = False

        # 如果没有指定数据库路径，使用默认路径
        if db_path is None:
            from .db_path_manager import get_db_path_manager
            path_manager = get_db_path_manager()
            self.db_path = path_manager.get_files_db_path(group_id)
        else:
            self.db_path = db_path

        # 为每个群组创建专属的下载目录
        if download_dir == "downloads":  # 默认目录
            from .db_path_manager import get_db_path_manager
            path_manager = get_db_path_manager()
            group_dir = path_manager.get_group_dir(group_id)
            self.download_dir = os.path.join(group_dir, "downloads")
        else:
            # 如果指定了自定义目录，也在其下创建群组子目录
            self.download_dir = os.path.join(download_dir, f"group_{group_id}")

        print(f"📁 群组 {group_id} 下载目录: {self.download_dir}")
        self.base_url = "https://api.zsxq.com"

        # 日志回调和停止检查函数
        self.log_callback = None
        self.stop_check_func = None
        self.stop_flag = False  # 本地停止标志
        self.via_user = False  # True 表示用户手动动作：不等待冷却，命中 1059 立即返回

        # 反检测设置：请求间隔取自系统设置（config.toml [crawl]），见 _crawl_pacing()
        self.min_delay = 2.0  # 最小延迟（秒）
        self.max_delay = 5.0  # 最大延迟（秒）
        self._crawl_pacer: Optional[CrawlPacer] = None
        # 批次大小与 files_per_batch 同源，避免两套互不相干的计数
        self.long_delay_interval = int(self.files_per_batch or 1)
        # 兼容旧属性名：长休眠范围就是随机区间，避免出现第二份独立配置
        self.long_delay_min = self.long_sleep_interval_min
        self.long_delay_max = self.long_sleep_interval_max

        # 统计
        self.request_count = 0
        self.download_count = 0
        self.debug_mode = False

        # 创建session
        self.session = requests.Session()

        # 确保下载目录存在
        os.makedirs(self.download_dir, exist_ok=True)
        self.log(f"📁 下载目录: {os.path.abspath(self.download_dir)}")

        # 使用完整的文件数据库
        self.file_db = ZSXQFileDatabase(self.db_path)
        self.log(f"📊 完整文件数据库初始化完成: {self.db_path}")

    def log(self, message: str):
        """统一的日志输出方法"""
        if self.log_callback:
            self.log_callback(message)
        else:
            print(message)

    def set_stop_flag(self):
        """设置停止标志"""
        self.stop_flag = True
        self.log("🛑 收到停止信号，任务将在下一个检查点停止")

    def is_stopped(self):
        """检查是否被停止（综合检查本地标志和外部函数）"""
        # 首先检查本地停止标志
        if self.stop_flag:
            return True
        # 然后检查外部停止检查函数
        if self.stop_check_func and self.stop_check_func():
            self.stop_flag = True  # 同步本地标志
            return True
        return False

    def check_stop(self):
        """检查是否需要停止（兼容旧方法名）"""
        return self.is_stopped()

    def _wait_rate_limit_cooldown(self) -> bool:
        """1059 命中后等待账号冷却结束；被停止时返回 False。

        统一复用 ``rate_limit_guard.sleep_until_ready``，一次等待只记一条日志。
        """
        if self.check_stop():
            return False
        remaining = float(rate_limit_guard.wait_seconds() or 0)
        if remaining <= 0:
            return True
        self.log(
            f"   ⏳ 账号处于 1059 冷却中（剩余 {max(1, math.ceil(remaining))} 秒），等待后继续..."
        )
        if not rate_limit_guard.sleep_until_ready(should_stop=self.check_stop):
            return False
        return not self.check_stop()

    # ---------- 下载目标路径解析 ----------
    def _existing_local_path(self, file_id) -> str:
        """读取数据库中该文件已登记的本地路径（存在则直接沿用，避免改名后重复下载）。"""
        if file_id is None or not getattr(self, "file_db", None):
            return ""
        try:
            row = self.file_db.cursor.execute(
                "SELECT local_path FROM files WHERE file_id = ?", (file_id,)
            ).fetchone()
        except Exception:
            return ""
        if not row or not row[0]:
            return ""
        registered = str(row[0])
        if os.path.isfile(registered) and is_within_directory(self.download_dir, registered):
            return registered
        return ""

    def _resolve_download_target(self, file_id, file_name: str, file_size: int = 0) -> str:
        """确定文件的落地路径。

        - 数据库已登记且文件仍在下载目录内时沿用，保证升级后不重复下载；
        - 否则按净化后的文件名生成路径；
        - 同名但属于不同文件时追加 `__<file_id>`，避免互相覆盖。
        """
        registered = self._existing_local_path(file_id)
        if registered:
            return registered

        target = resolve_download_path(self.download_dir, file_name, file_id)
        conflict = self._find_conflicting_file(file_id, target, file_size)
        if conflict:
            self.log(f"   ⚠️ 文件名与本群另一个文件冲突，追加文件 ID 后缀避免覆盖: {os.path.basename(conflict)}")
            return conflict
        return target

    def _find_conflicting_file(self, file_id, target: str, file_size: int) -> str:
        """当同一路径已属于其他 file_id 时，返回带 ID 后缀的替代路径；无冲突返回空串。"""
        if not os.path.exists(target):
            return ""
        if file_id is None or not getattr(self, "file_db", None):
            return ""
        try:
            row = self.file_db.cursor.execute(
                "SELECT file_id FROM files WHERE local_path = ?", (target,)
            ).fetchone()
        except Exception:
            return ""
        if not row or row[0] in (None, file_id):
            return ""
        alternative = os.path.join(
            self.download_dir, with_conflict_suffix(os.path.basename(target), file_id)
        )
        if not is_within_directory(self.download_dir, alternative):
            alternative = os.path.join(self.download_dir, f"file_{file_id}")
        return alternative

    def clean_cookie(self, cookie: str) -> str:
        """清理Cookie字符串，去除不合法字符

        Args:
            cookie (str): 原始Cookie字符串

        Returns:
            str: 清理后的Cookie字符串
        """
        try:
            # 如果是bytes类型，先解码
            if isinstance(cookie, bytes):
                cookie = cookie.decode('utf-8')

            # 去除多余的空格和换行符
            cookie = cookie.strip()

            # 如果有多行，只取第一行
            if '\n' in cookie:
                cookie = cookie.split('\n')[0]

            # 去除末尾的反斜杠
            cookie = cookie.rstrip('\\')

            # 去除可能的前缀b和引号
            if cookie.startswith("b'") and cookie.endswith("'"):
                cookie = cookie[2:-1]
            elif cookie.startswith('b"') and cookie.endswith('"'):
                cookie = cookie[2:-1]
            elif cookie.startswith("'") and cookie.endswith("'"):
                cookie = cookie[1:-1]
            elif cookie.startswith('"') and cookie.endswith('"'):
                cookie = cookie[1:-1]

            # 处理转义字符
            cookie = cookie.replace('\\n', '')
            cookie = cookie.replace('\\"', '"')
            cookie = cookie.replace("\\'", "'")

            # 确保分号后有空格
            cookie = '; '.join(part.strip() for part in cookie.split(';'))

            return cookie
        except Exception as e:
            print(f"Cookie清理失败: {e}")
            return cookie  # 返回原始值

    def get_stealth_headers(self, mobile: bool = False) -> Dict[str, str]:
        """获取反检测请求头（每次调用随机化）"""
        if mobile:
            return build_zsxq_mobile_headers(self.cookie, self.group_id)

        # 更丰富的User-Agent池
        user_agents = [
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) Gecko/20100101 Firefox/131.0",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Safari/605.1.15",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0"
        ]

        # 随机选择User-Agent
        selected_ua = random.choice(user_agents)

        # 根据User-Agent生成对应的Sec-Ch-Ua
        if "Chrome" in selected_ua:
            if "131.0.0.0" in selected_ua:
                sec_ch_ua = '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"'
            elif "130.0.0.0" in selected_ua:
                sec_ch_ua = '"Google Chrome";v="130", "Chromium";v="130", "Not?A_Brand";v="99"'
            elif "129.0.0.0" in selected_ua:
                sec_ch_ua = '"Google Chrome";v="129", "Not=A?Brand";v="8", "Chromium";v="129"'
            else:
                sec_ch_ua = '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"'
        else:
            sec_ch_ua = '"Not_A Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"'

        # 随机化其他头部
        accept_languages = [
            'zh-CN,zh;q=0.9,en;q=0.8',
            'zh-CN,zh;q=0.9,en;q=0.8,zh-TW;q=0.7',
            'zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7',
            'zh-CN,zh;q=0.8,zh-TW;q=0.7,zh-HK;q=0.5,en-US;q=0.3,en;q=0.2'
        ]

        platforms = ['"Windows"', '"macOS"', '"Linux"']

        # 基础头部
        headers = {
            'Accept': 'application/json, text/plain, */*',
            'Accept-Language': random.choice(accept_languages),
            'Accept-Encoding': 'gzip, deflate, br',
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'Cookie': self.cookie,
            'Host': 'api.zsxq.com',
            'Origin': 'https://wx.zsxq.com',
            'Pragma': 'no-cache',
            'Referer': f'https://wx.zsxq.com/dweb2/index/group/{self.group_id}',
            'Sec-Ch-Ua': sec_ch_ua,
            'Sec-Ch-Ua-Mobile': '?0',
            'Sec-Ch-Ua-Platform': random.choice(platforms),
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-site',
            'User-Agent': selected_ua
        }

        # 随机添加可选头部
        optional_headers = {
            'DNT': '1',
            'Sec-GPC': '1',
            'Upgrade-Insecure-Requests': '1',
            'X-Requested-With': 'XMLHttpRequest'
        }

        for key, value in optional_headers.items():
            if random.random() > 0.5:  # 50%概率添加
                headers[key] = value

        # 随机调整时间戳相关头部
        if random.random() > 0.7:  # 30%概率添加
            headers['X-Timestamp'] = str(int(time.time()) + random.randint(-30, 30))

        if random.random() > 0.6:  # 40%概率添加
            headers['X-Request-Id'] = f"req-{random.randint(100000000000, 999999999999)}"

        return headers

    def _crawl_pacing(self) -> CrawlPacer:
        """文件列表采集的节奏器：每次调用都重新读取系统设置，改配置后无需重启。"""
        settings = load_crawl_settings()
        pacer = self._crawl_pacer
        if pacer is None or pacer.settings != settings:
            pacer = CrawlPacer(settings)
            self._crawl_pacer = pacer
            self.min_delay = pacer.interval_min
            self.max_delay = pacer.interval_max
        return pacer

    def smart_delay(self):
        """按系统设置（config.toml [crawl]）等待；请求数满一批后长休眠。"""
        pacer = self._crawl_pacing()
        delay = pacer.next_delay()
        if self.debug_mode:
            print(f"   ⏱️ 延迟 {delay:.1f}秒")
        time.sleep(delay)
        if pacer.should_long_sleep():
            long_delay = pacer.long_sleep_delay()
            print(
                f"🛌 文件采集长休眠: {long_delay:.0f}秒 ({long_delay/60:.1f}分钟) "
                f"[系统设置，已请求 {pacer.request_count} 次]"
            )
            time.sleep(long_delay)

    def download_delay(self):
        """下载间隔延迟"""
        if self.use_random_interval or self.download_interval is None:
            # 随机范围（来自任务参数或系统设置）
            delay = random.uniform(self.download_interval_min, self.download_interval_max)
            print(f"⏳ 下载间隔: {delay:.0f}秒 ({delay/60:.1f}分钟) [随机范围: {self.download_interval_min}-{self.download_interval_max}秒]")
        else:
            # 使用固定间隔
            delay = self.download_interval
            print(f"⏳ 下载间隔: {delay:.1f}秒 [固定间隔]")

        start_time = datetime.datetime.now()
        end_time = start_time + datetime.timedelta(seconds=delay)

        print(f"   ⏰ 开始时间: {start_time.strftime('%H:%M:%S')}")
        print(f"   🕐 预计恢复: {end_time.strftime('%H:%M:%S')}")

        time.sleep(delay)

        actual_end_time = datetime.datetime.now()
        print(f"   🕐 实际结束: {actual_end_time.strftime('%H:%M:%S')}")

    def check_long_delay(self):
        """检查是否需要长休眠。

        触发条件同时考虑两个来源，取较严的一个：
        - `files_per_batch`（任务参数：每下载 N 个文件长休眠一次）
        - `long_delay_interval`（系统设置里的批次大小，任务下载器默认 5）
        这样任务参数里的 `files_per_batch` 不再被忽略。
        """
        if self.download_count <= 0:
            return

        batch = int(self.files_per_batch or 0)
        interval = int(self.long_delay_interval or 0)
        triggers = [n for n in (batch, interval) if n > 0]
        if not triggers:
            return
        effective = min(triggers)
        if self.download_count % effective != 0:
            return

        if self.use_random_interval:
            # 使用API传入的随机长休眠间隔范围
            delay = random.uniform(self.long_sleep_interval_min, self.long_sleep_interval_max)
            print(f"🛌 长休眠开始: {delay:.0f}秒 ({delay/60:.1f}分钟) [随机范围: {self.long_sleep_interval_min/60:.1f}-{self.long_sleep_interval_max/60:.1f}分钟]")
        else:
            # 使用固定长休眠间隔
            delay = self.long_sleep_interval
            print(f"🛌 长休眠开始: {delay:.0f}秒 ({delay/60:.1f}分钟) [固定间隔]")

        start_time = datetime.datetime.now()
        end_time = start_time + datetime.timedelta(seconds=delay)

        print(f"   已下载 {self.download_count} 个文件（每 {effective} 个一批），进入长休眠模式...")
        print(f"   ⏰ 开始时间: {start_time.strftime('%H:%M:%S')}")
        print(f"   🕐 预计恢复: {end_time.strftime('%H:%M:%S')}")

        time.sleep(delay)

        actual_end_time = datetime.datetime.now()
        print("😴 长休眠结束，继续下载...")
        print(f"   🕐 实际结束: {actual_end_time.strftime('%H:%M:%S')}")

    def fetch_file_list(self, count: int = 20, index: Optional[str] = None, sort: str = "by_download_count") -> Optional[Dict[str, Any]]:
        """获取文件列表（带重试机制）"""
        url = f"{self.base_url}/v2/groups/{self.group_id}/files"
        max_retries = ensure_global_max_retries(10)

        params = {
            "count": str(count),
            "sort": sort
        }

        if index:
            params["index"] = index

        self.log("🌐 获取文件列表")
        self.log(f"   📊 参数: count={count}, sort={sort}")
        if index:
            self.log(f"   📑 索引: {index}")
        self.log(f"   🌐 请求URL: {url}")

        for attempt in range(max_retries):
            if self.check_stop():
                return None
            if rate_limit_guard.should_defer(via_user=self.via_user):
                if not self._wait_rate_limit_cooldown():
                    return None
            if attempt > 0:
                # 重试延迟：15-30秒
                retry_delay = random.uniform(15, 30)
                print(f"   🔄 第{attempt}次重试，等待{retry_delay:.1f}秒...")
                time.sleep(retry_delay)

            # 每次重试都获取新的请求头（包含新的User-Agent等）
            self.smart_delay()
            self.request_count += 1
            headers = self.get_stealth_headers()

            if attempt > 0:
                print(f"   🔄 重试#{attempt}: 使用新的User-Agent: {headers.get('User-Agent', 'N/A')[:50]}...")

            try:
                response = self.session.get(url, headers=headers, params=params, timeout=30)

                print(f"   📊 响应状态: {response.status_code}")

                if response.status_code == 200:
                    try:
                        data = response.json()

                        # 只在第一次尝试或最后一次失败时显示完整响应
                        if attempt == 0 or attempt == max_retries - 1 or data.get('succeeded'):
                            print(f"   📋 响应内容: {json.dumps(data, ensure_ascii=False, indent=2)}")

                        if data.get('succeeded'):
                            rate_limit_guard.mark_success()
                            files = data.get('resp_data', {}).get('files', [])
                            if attempt > 0:
                                print(f"   ✅ 重试成功！第{attempt}次重试获取到文件列表")
                            else:
                                print(f"   ✅ 获取成功: {len(files)}个文件")
                            return data
                        else:
                            error_msg = data.get('message', data.get('error', '未知错误'))
                            error_code = data.get('code', 'N/A')
                            print(f"   ❌ API返回失败: {error_msg} (代码: {error_code})")
                            if is_global_retry_code(error_code):
                                rate_limit_guard.mark_1059("file_downloader_files")
                                if self.via_user:
                                    self.log(f"   ⏳ 手动文件列表请求命中平台限流（1059）: {error_msg}")
                                    raise rate_limit_guard.RateLimitExceeded(
                                        "file_downloader_files",
                                        f"平台限流（1059）: {error_msg}",
                                    )

                            # 检查是否是可重试的错误，包含全局 API 重试错误码。
                            if is_retryable_error_code(error_code, 500, 502, 503, 504):  # 内部错误、服务器错误等
                                if attempt < max_retries - 1:
                                    retry_reason = "全局重试错误码" if is_global_retry_code(error_code) else "可重试错误"
                                    print(f"   🔄 检测到{retry_reason}，准备重试...")
                                    continue
                            else:
                                print("   🚫 非可重试错误，停止重试")
                                return None

                    except json.JSONDecodeError as e:
                        print(f"   ❌ JSON解析失败: {e}")
                        print(f"   📄 原始响应: {response.text[:500]}...")
                        if attempt < max_retries - 1:
                            print("   🔄 JSON解析失败，准备重试...")
                            continue

                elif response.status_code in [429, 500, 502, 503, 504]:  # 频率限制或服务器错误
                    print(f"   ❌ HTTP错误: {response.status_code}")
                    print(f"   📄 响应内容: {response.text[:200]}...")
                    if attempt < max_retries - 1:
                        print("   🔄 服务器错误，准备重试...")
                        continue
                else:
                    print(f"   ❌ HTTP错误: {response.status_code}")
                    print(f"   📄 响应内容: {response.text[:200]}...")
                    print("   🚫 非可重试HTTP错误，停止重试")
                    return None

            except rate_limit_guard.RateLimitExceeded:
                raise
            except Exception as e:
                print(f"   ❌ 请求异常: {e}")
                if self.check_stop():
                    return None
                if attempt < max_retries - 1:
                    print("   🔄 请求异常，准备重试...")
                    continue

        print(f"   🚫 已重试{max_retries}次，全部失败")
        return None

    def get_download_url(self, file_id: int) -> Optional[str]:
        """获取文件下载链接（带重试机制）

        注意：file_id 参数在不同场景下含义不同：
        - 边获取边下载时：传入的是真实的 file_id
        - 从数据库下载时：传入的是 topic_id
        """
        url = f"{self.base_url}/v2/files/{file_id}/download_url"
        max_retries = ensure_global_max_retries(10)

        self.log(f"   🔗 获取下载链接: ID={file_id}")
        self.log(f"   🌐 请求URL: {url}")
        self.log("   📱 使用移动端请求画像获取下载链接")

        for attempt in range(max_retries):
            if self.check_stop():
                return None
            if rate_limit_guard.should_defer(via_user=self.via_user):
                if not self._wait_rate_limit_cooldown():
                    return None
            if attempt > 0:
                # 重试延迟：15-30秒
                retry_delay = random.uniform(15, 30)
                print(f"   🔄 第{attempt}次重试，等待{retry_delay:.1f}秒...")
                time.sleep(retry_delay)

            # 每次重试都获取新的请求头（包含新的User-Agent等）
            self.smart_delay()
            self.request_count += 1
            headers = self.get_stealth_headers(mobile=True)

            if attempt > 0:
                print(f"   🔄 重试#{attempt}: 使用新的User-Agent: {headers.get('User-Agent', 'N/A')[:50]}...")

            try:
                response = self.session.get(url, headers=headers, timeout=30)

                print(f"   📊 响应状态: {response.status_code}")

                if response.status_code == 200:
                    try:
                        data = response.json()

                        # 只在第一次尝试或最后一次失败时显示完整响应
                        if attempt == 0 or attempt == max_retries - 1 or data.get('succeeded'):
                            print(f"   📋 响应内容: {json.dumps(data, ensure_ascii=False, indent=2)}")

                        if data.get('succeeded'):
                            rate_limit_guard.mark_success()
                            download_url = data.get('resp_data', {}).get('download_url')
                            if download_url:
                                if attempt > 0:
                                    print(f"   ✅ 重试成功！第{attempt}次重试获取到下载链接")
                                else:
                                    print("   ✅ 获取下载链接成功")
                                return download_url
                            else:
                                print("   ❌ 响应中无下载链接字段")
                        else:
                            error_msg = data.get('message', data.get('error', '未知错误'))
                            error_code = data.get('code', 'N/A')
                            self.log(f"   ❌ API返回失败: {error_msg} (代码: {error_code})")
                            if is_global_retry_code(error_code):
                                rate_limit_guard.mark_1059("file_downloader_url")
                                if self.via_user:
                                    self.log(f"   ⏳ 手动下载请求命中平台限流（1059）: {error_msg}")
                                    raise rate_limit_guard.RateLimitExceeded(
                                        "file_downloader_url",
                                        f"平台限流（1059）: {error_msg}",
                                    )

                            # 1030 通常是“禁止网页端下载文件”，移动端画像仍失败时只跳过当前文件。
                            if is_mobile_only_error(error_code, error_msg):
                                self.log(f"   🚫 移动端请求画像仍被拒绝: {error_msg} (代码: {error_code})")
                                return None

                            # 检查是否是可重试的错误，包含全局 API 重试错误码。
                            if is_retryable_error_code(error_code, 500, 502, 503, 504):  # 内部错误、服务器错误等
                                if attempt < max_retries - 1:
                                    retry_reason = "全局重试错误码" if is_global_retry_code(error_code) else "可重试错误"
                                    self.log(f"   🔄 检测到{retry_reason}，准备重试...")
                                    continue
                            else:
                                self.log("   🚫 非可重试错误，停止重试")
                                return None

                    except json.JSONDecodeError as e:
                        print(f"   ❌ JSON解析失败: {e}")
                        print(f"   📄 原始响应: {response.text[:500]}...")
                        if attempt < max_retries - 1:
                            print("   🔄 JSON解析失败，准备重试...")
                            continue

                elif response.status_code in [429, 500, 502, 503, 504]:  # 频率限制或服务器错误
                    print(f"   ❌ HTTP错误: {response.status_code}")
                    print(f"   📄 响应内容: {response.text[:200]}...")
                    if attempt < max_retries - 1:
                        print("   🔄 服务器错误，准备重试...")
                        continue
                else:
                    print(f"   ❌ HTTP错误: {response.status_code}")
                    print(f"   📄 响应内容: {response.text[:200]}...")
                    print("   🚫 非可重试HTTP错误，停止重试")
                    return None

            except rate_limit_guard.RateLimitExceeded:
                raise
            except Exception as e:
                print(f"   ❌ 请求异常: {e}")
                if self.check_stop():
                    return None
                if attempt < max_retries - 1:
                    print("   🔄 请求异常，准备重试...")
                    continue

        print(f"   🚫 已重试{max_retries}次，全部失败")
        return None

    def download_file(self, file_info: Dict[str, Any]):
        """下载单个文件。

        Returns:
            True 下载成功；"skipped" 本地已有同名且大小一致的文件；False 失败。
        """
        file_data = file_info.get('file', {})
        file_id = file_data.get('id')
        file_name = file_data.get('name', 'Unknown')
        file_size = file_data.get('size', 0)
        download_count = file_data.get('download_count', 0)

        self.log("📥 准备下载文件:")
        self.log(f"   📄 名称: {file_name}")
        self.log(f"   📊 大小: {file_size:,} bytes ({file_size/1024/1024:.2f} MB)")
        self.log(f"   📈 下载次数: {download_count}")

        # 检查是否需要停止
        if self.check_stop():
            self.log("🛑 下载任务被停止")
            raise FileDownloadStopped("下载任务被停止")

        # 清理文件名：只取 basename、过滤非法字符/保留名/超长，并保证不越出下载目录
        file_path = self._resolve_download_target(file_id, file_name, file_size)
        safe_filename = os.path.basename(file_path)

        # 🚀 优化：先检查本地文件，避免无意义的API请求
        if os.path.exists(file_path):
            existing_size = os.path.getsize(file_path)
            if existing_size == file_size:
                self.log("   ✅ 文件已存在且大小匹配，跳过下载")
                return "skipped"  # 返回特殊值表示跳过
            else:
                self.log("   ⚠️ 文件已存在但大小不匹配，重新下载")

        # 只有在需要下载时才获取下载链接
        download_url = self.get_download_url(file_id)
        if self.check_stop():
            self.log("🛑 下载任务被停止")
            raise FileDownloadStopped("下载任务被停止")
        if not download_url:
            self.log("   ❌ 无法获取下载链接")
            return False

        response = None
        part_path = file_path + ".part"
        try:
            # 下载文件
            self.log("   🚀 开始下载...")
            stream_headers = build_zsxq_file_stream_headers(self.cookie, self.group_id, include_cookie=False)
            response = self.session.get(download_url, headers=stream_headers, timeout=300, stream=True)
            if response.status_code in [401, 403]:
                response.close()
                self.log(f"   🔁 无 Cookie 文件流请求返回 HTTP {response.status_code}，携带 Cookie 重试")
                stream_headers = build_zsxq_file_stream_headers(self.cookie, self.group_id, include_cookie=True)
                response = self.session.get(download_url, headers=stream_headers, timeout=300, stream=True)

            # 如果文件名是默认的，尝试从响应头获取真实文件名
            if file_name.startswith('file_') and 'content-disposition' in response.headers:
                content_disposition = response.headers['content-disposition']
                if 'filename=' in content_disposition:
                    # 提取文件名
                    import re
                    filename_match = re.search(r'filename[*]?=([^;]+)', content_disposition)
                    if filename_match:
                        real_filename = filename_match.group(1).strip('"\'')
                        if real_filename:
                            file_name = real_filename
                            # 响应头文件名同样不可信：重新走一遍净化与冲突检测
                            resolved = self._resolve_download_target(file_id, file_name, file_size)
                            if resolved != file_path:
                                file_path = resolved
                                part_path = file_path + ".part"
                            safe_filename = os.path.basename(file_path)
                            self.log(f"   📝 从响应头获取到真实文件名: {file_name}")

            if response.status_code == 200:
                total_size = int(response.headers.get('content-length', 0))
                downloaded_size = 0

                with open(part_path, 'wb') as f:
                    for chunk in response.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)
                            downloaded_size += len(chunk)

                            # 显示进度（每10MB显示一次）
                            if downloaded_size % (10 * 1024 * 1024) == 0 or downloaded_size == total_size:
                                if total_size > 0:
                                    progress = (downloaded_size / total_size) * 100
                                    self.log(f"   📊 进度: {progress:.1f}% ({downloaded_size:,}/{total_size:,} bytes)")

                            # 检查是否需要停止
                            if self.check_stop():
                                self.log("🛑 下载过程中被停止")
                                raise FileDownloadStopped("下载过程中被停止")

                            if downloaded_size % (10 * 1024 * 1024) != 0 and downloaded_size != total_size:
                                if total_size == 0:
                                    self.log(f"   📊 已下载: {downloaded_size:,} bytes")

                # 大小校验通过后才原子替换，停止/异常不会破坏已有完整文件。
                final_size = os.path.getsize(part_path)
                if (total_size > 0 and final_size != total_size) or (file_size > 0 and final_size != file_size):
                    self.log(f"   ❌ 文件大小不匹配: API={file_size:,}, HTTP={total_size:,}, 实际={final_size:,}")
                    return False

                os.replace(part_path, file_path)
                self.log(f"   ✅ 下载完成: {safe_filename}")
                self.log(f"   💾 保存路径: {file_path}")

                self.download_count += 1
                self.current_batch_count += 1

                # 注意：这里不再自行休眠。节流统一由调用方控制
                # （download_files_from_database / download_files_batch 里的
                #   check_long_delay + download_delay），否则同一文件会被计两次等待。

                return True
            else:
                self.log(f"   ❌ 下载失败: HTTP {response.status_code}")
                return False

        except FileDownloadStopped:
            raise
        except Exception as e:
            self.log(f"   ❌ 下载异常: {e}")
            if os.path.exists(part_path):
                os.remove(part_path)
                self.log("   🗑️ 删除不完整临时文件")
            return False
        finally:
            if os.path.exists(part_path):
                try:
                    os.remove(part_path)
                except OSError:
                    pass
            if response is not None:
                response.close()

    def download_files_batch(self, max_files: Optional[int] = None, start_index: Optional[str] = None) -> Dict[str, int]:
        """批量下载文件"""
        if max_files is None:
            self.log("📥 开始无限下载文件 (直到没有更多文件)")
        else:
            self.log(f"📥 开始批量下载文件 (最多{max_files}个)")

        # 检查是否需要停止
        if self.check_stop():
            self.log("🛑 任务被停止")
            return {'total_files': 0, 'downloaded': 0, 'skipped': 0, 'failed': 0}

        stats = {'total_files': 0, 'downloaded': 0, 'skipped': 0, 'failed': 0}
        current_index = start_index
        downloaded_in_batch = 0

        while max_files is None or downloaded_in_batch < max_files:
            # 检查是否需要停止
            if self.check_stop():
                self.log("🛑 批量下载任务被停止")
                break

            # 获取文件列表
            data = self.fetch_file_list(count=20, index=current_index)
            if not data:
                self.log("❌ 获取文件列表失败")
                break

            files = data.get('resp_data', {}).get('files', [])
            next_index = data.get('resp_data', {}).get('index')

            if not files:
                self.log("📭 没有更多文件")
                break

            self.log(f"📋 当前批次: {len(files)} 个文件")

            for i, file_info in enumerate(files):
                # 检查是否需要停止
                if self.check_stop():
                    self.log("🛑 文件下载过程中被停止")
                    break

                if max_files is not None and downloaded_in_batch >= max_files:
                    break

                file_data = file_info.get('file', {})
                file_name = file_data.get('name', 'Unknown')

                if max_files is None:
                    self.log(f"【第{downloaded_in_batch + 1}个文件】{file_name}")
                else:
                    self.log(f"【{downloaded_in_batch + 1}/{max_files}】{file_name}")

                # 下载文件
                try:
                    result = self.download_file(file_info)
                except FileDownloadStopped:
                    self.log("🛑 文件下载过程中被停止")
                    break

                if result == "skipped":
                    stats['skipped'] += 1
                    self.log("   ⚠️ 文件已跳过，继续下一个")
                elif result:
                    stats['downloaded'] += 1
                    downloaded_in_batch += 1

                    # 长休眠与单次间隔都由这里统一触发（download_file 内部已不再休眠）
                    self.check_long_delay()

                    # 如果不是最后一个文件，进行下载间隔
                    has_more_in_batch = (i + 1) < len(files)
                    not_reached_limit = max_files is None or downloaded_in_batch < max_files
                    if has_more_in_batch and not_reached_limit:
                        self.download_delay()
                else:
                    stats['failed'] += 1

                self.current_batch_count = stats['downloaded'] + stats['skipped']
                stats['total_files'] += 1

            # 准备下一页
            should_continue = max_files is None or downloaded_in_batch < max_files
            if next_index and should_continue:
                current_index = next_index
                self.log(f"📄 准备获取下一页: {next_index}")
                # 翻页请求间隔由 fetch_file_list 内的 smart_delay() 按系统设置节流
            else:
                break

        self.log("🎉 批量下载完成:")
        self.log(f"   📊 总文件数: {stats['total_files']}")
        self.log(f"   ✅ 下载成功: {stats['downloaded']}")
        self.log(f"   ⚠️ 跳过: {stats['skipped']}")
        self.log(f"   ❌ 失败: {stats['failed']}")

        return stats

    def show_file_list(self, count: int = 20, index: Optional[str] = None) -> Optional[str]:
        """显示文件列表"""
        data = self.fetch_file_list(count=count, index=index)
        if not data:
            return None

        files = data.get('resp_data', {}).get('files', [])
        next_index = data.get('resp_data', {}).get('index')

        print(f"\n📋 文件列表 ({len(files)} 个文件):")
        print("="*80)

        for i, file_info in enumerate(files, 1):
            file_data = file_info.get('file', {})
            topic_data = file_info.get('topic', {})

            file_name = file_data.get('name', 'Unknown')
            file_size = file_data.get('size', 0)
            download_count = file_data.get('download_count', 0)
            create_time = file_data.get('create_time', 'Unknown')

            topic_title = topic_data.get('talk', {}).get('text', '')[:50] if topic_data.get('talk') else ''

            print(f"{i:2d}. 📄 {file_name}")
            print(f"    📊 大小: {file_size:,} bytes ({file_size/1024/1024:.2f} MB)")
            print(f"    📈 下载: {download_count} 次")
            print(f"    ⏰ 时间: {create_time}")
            if topic_title:
                print(f"    💬 话题: {topic_title}...")
            print()

        if next_index:
            print(f"📑 下一页索引: {next_index}")
        else:
            print("📭 没有更多文件")

        return next_index

    def collect_all_files_to_database(self) -> Dict[str, int]:
        """收集所有文件信息到数据库"""
        print("\n📊 开始收集文件列表到数据库...")

        # 创建收集记录
        self.file_db.cursor.execute("INSERT INTO collection_log (start_time) VALUES (?)",
                      (datetime.datetime.now().isoformat(),))
        log_id = self.file_db.cursor.lastrowid
        self.file_db.conn.commit()

        stats = {'total_files': 0, 'new_files': 0, 'skipped_files': 0}
        current_index = None
        page_count = 0

        store_failures = 0
        self.last_collect_errors = 0
        try:
            while True:
                page_count += 1
                print(f"\n📄 收集第{page_count}页文件列表...")

                # 获取文件列表
                data = self.fetch_file_list(count=20, index=current_index)
                if not data:
                    self.last_collect_errors += 1
                    print(f"❌ 第{page_count}页获取失败，收集过程中断")
                    print(f"💾 已成功收集前{page_count-1}页的数据")
                    print("⚠️ 后续页面未收集，任务结果将标记为不完整")
                    break

                files = data.get('resp_data', {}).get('files', [])
                next_index = data.get('resp_data', {}).get('index')

                if not files:
                    print("📭 没有更多文件")
                    break

                print(f"   📋 当前页面: {len(files)} 个文件")

                # 使用完整数据库导入整个API响应
                try:
                    page_stats = self.file_db.import_file_response(data)

                    stats['new_files'] += page_stats.get('files', 0)
                    stats['total_files'] += len(files)

                    print(f"      ✅ 新增文件: {page_stats.get('files', 0)}")
                    print(f"      📊 其他数据: 话题+{page_stats.get('topics', 0)}, 用户+{page_stats.get('users', 0)}")

                except Exception as e:
                    # 存储失败不能原地 continue：那会不推进 current_index 无限重取同一页
                    store_failures += 1
                    self.last_collect_errors += 1
                    print(f"   ❌ 第{page_count}页存储失败: {e}")
                    if store_failures >= 3:
                        print(f"   🛑 连续 {store_failures} 页存储失败，中止收集（已获取的数据不受影响）")
                        break
                    if not next_index:
                        break
                    current_index = next_index
                    print(f"   ⏭️ 跳过本页，继续下一页时间戳: {current_index}")
                    continue

                store_failures = 0
                print(f"   ✅ 第{page_count}页存储完成")

                # 准备下一页
                if next_index:
                    current_index = next_index
                    # 页间隔已由 smart_delay() 按系统设置节流，这里不再额外等待
                else:
                    break

        except KeyboardInterrupt:
            print("\n⏹️ 用户中断收集")
        except Exception as e:
            print(f"\n❌ 收集过程异常: {e}")

        # 更新收集记录
        self.file_db.cursor.execute('''
            UPDATE collection_log SET
                end_time = ?, total_files = ?, new_files = ?, status = 'completed'
            WHERE id = ?
        ''', (datetime.datetime.now().isoformat(), stats['total_files'],
              stats['new_files'], log_id))
        self.file_db.conn.commit()

        print("\n🎉 文件列表收集完成:")
        print(f"   📊 处理文件数: {stats['total_files']}")
        print(f"   ✅ 新增文件: {stats['new_files']}")
        print(f"   ⚠️ 跳过重复: {stats.get('skipped_files', 0)}")
        print(f"   📄 收集页数: {page_count}")

        return stats

    def get_database_time_range(self) -> Dict[str, Any]:
        """获取完整数据库中文件的时间范围信息"""
        # 使用新数据库检查是否有数据
        stats = self.file_db.get_database_stats()
        total_files = stats.get('files', 0)

        if total_files == 0:
            return {'has_data': False, 'total_files': 0}

        # 获取时间范围
        self.file_db.cursor.execute('''
            SELECT MIN(create_time) as oldest_time,
                   MAX(create_time) as newest_time,
                   COUNT(*) as total_count
            FROM files
            WHERE create_time IS NOT NULL AND create_time != ''
        ''')

        result = self.file_db.cursor.fetchone()

        return {
            'has_data': True,
            'total_files': total_files,
            'oldest_time': result[0] if result else None,
            'newest_time': result[1] if result else None,
            'time_based_count': result[2] if result else 0
        }

    def collect_files_by_time(
        self,
        sort: str = "by_create_time",
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        last_days: Optional[int] = None,
        range_start_time: Optional[str] = None,
        range_end_time: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, int]:
        """按时间顺序收集文件列表到数据库（使用完整的数据库结构）"""
        self.last_collect_errors = 0
        self.log("📊 开始按时间顺序收集文件列表到完整数据库...")
        self.log(f"   📅 排序方式: {sort}")
        if start_time:
            self.log(f"   📑 起始索引: {start_time}")
        if last_days:
            self.log(f"   📆 最近天数: {last_days}")

        range_start_input = range_start_time
        range_end_input = range_end_time if range_end_time is not None else end_time
        if range_start_input is None and (range_end_input is not None or last_days is not None):
            range_start_input = start_time

        range_start_dt, range_end_dt = self._resolve_time_range(range_start_input, range_end_input, last_days)
        has_time_range = sort == "by_create_time" and (range_start_dt is not None or range_end_dt is not None)
        if has_time_range:
            start_label = range_start_dt.isoformat() if range_start_dt else "不限"
            end_label = range_end_dt.isoformat() if range_end_dt else "不限"
            self.log(f"   🗓️ 收集时间范围: {start_label} ~ {end_label}")

        # 检查是否强制刷新
        force_refresh = kwargs.get('force_refresh', False)
        if force_refresh:
            self.log("   🔄 强制刷新模式: 将收集所有文件（包括已存在的）")
        elif sort == "by_create_time":
            self.log("   ✅ 智能去重模式: 遇到已存在的文件将停止收集")

        # 检查是否需要停止
        if self.check_stop():
            self.log("🛑 任务被停止")
            return {'total_files': 0, 'new_files': 0}

        # 使用完整数据库的统计信息
        initial_stats = self.file_db.get_database_stats()
        initial_files = initial_stats.get('files', 0)
        self.log(f"   📊 数据库初始状态: {initial_files} 个文件")

        # 如果是按时间排序且非强制刷新模式，获取数据库中最新文件的时间戳
        # 仅从最新页开始增量刷新时使用；从历史 index 续采时不能用最新时间拦截。
        db_latest_time = None
        if sort == "by_create_time" and not force_refresh and initial_files > 0 and not start_time and not has_time_range:
            self.file_db.cursor.execute('''
                SELECT MAX(create_time) FROM files
                WHERE create_time IS NOT NULL AND create_time != ''
            ''')
            result = self.file_db.cursor.fetchone()
            if result and result[0]:
                db_latest_time = result[0]
                self.log(f"   📅 数据库最新文件时间: {db_latest_time}")

        existing_file_ids = set()
        if initial_files > 0 and not force_refresh:
            self.file_db.cursor.execute("SELECT file_id FROM files")
            existing_file_ids = {row[0] for row in self.file_db.cursor.fetchall()}

        total_imported_stats = {
            'files': 0, 'topics': 0, 'users': 0, 'groups': 0,
            'images': 0, 'comments': 0, 'likes': 0, 'columns': 0, 'solutions': 0
        }
        current_index = self._datetime_to_api_index(range_end_dt) if range_end_dt else start_time
        page_count = 0
        store_failures = 0

        try:
            while True:
                # 检查是否需要停止
                if self.check_stop():
                    self.log("🛑 文件收集任务被停止")
                    break

                page_count += 1
                self.log(f"📄 收集第{page_count}页文件列表...")

                # 获取文件列表（按时间排序）
                data = self.fetch_file_list(count=20, index=current_index, sort=sort)
                if not data:
                    self.last_collect_errors += 1
                    self.log(f"❌ 第{page_count}页获取失败，收集过程中断")
                    self.log(f"💾 已成功收集前{page_count-1}页的数据")
                    self.log("⚠️ 后续页面未收集，任务结果将标记为不完整")
                    break

                files = data.get('resp_data', {}).get('files', [])
                next_index = data.get('resp_data', {}).get('index')

                if not files:
                    self.log("📭 没有更多文件")
                    break

                self.log(f"   📋 当前页面: {len(files)} 个文件")

                should_stop_after_range = False
                if has_time_range:
                    filtered_files = []
                    newer_count = 0
                    older_count = 0
                    missing_time_count = 0

                    for file_info in files:
                        create_time = file_info.get('file', {}).get('create_time')
                        file_dt = self._parse_time_value(create_time)
                        if not file_dt:
                            missing_time_count += 1
                            continue

                        if range_end_dt and file_dt > range_end_dt:
                            newer_count += 1
                            continue

                        if range_start_dt and file_dt < range_start_dt:
                            older_count += 1
                            should_stop_after_range = True
                            continue

                        filtered_files.append(file_info)

                    self.log(
                        f"   📊 范围分析: 范围内{len(filtered_files)}个, "
                        f"晚于结束{newer_count}个, 早于开始{older_count}个"
                        + (f", 缺少时间{missing_time_count}个" if missing_time_count else "")
                    )

                    if not filtered_files and should_stop_after_range:
                        self.log("   ✅ 已到达起始时间之前，停止收集")
                        break

                    if not filtered_files:
                        self.log("   ⏭️ 当前页无范围内文件，继续翻页")
                        files = []
                        data['resp_data']['files'] = []
                    elif len(filtered_files) < len(files):
                        data['resp_data']['files'] = filtered_files
                        files = filtered_files

                # 按时间排序时判断翻页收敛点。注意：不再把已存在文件从响应里剔除，
                # 而是让 import_file_response 对整页数据做 upsert，这样文件名/大小/
                # 下载次数以及随响应返回的话题正文、评论、图片变化都能刷新。
                should_stop_after_insert = False
                if sort == "by_create_time" and not force_refresh and db_latest_time:
                    newer_count = 0
                    for file_info in files:
                        create_time = file_info.get('file', {}).get('create_time', '')
                        if create_time > db_latest_time:
                            newer_count += 1
                    older_count = len(files) - newer_count

                    self.log(f"   📊 时间分析: 新于数据库{newer_count}个, 旧于或等于数据库{older_count}个（旧文件仍会刷新元数据）")

                    # 本页没有新文件：说明后续都是旧数据，刷新本页后停止翻页
                    if newer_count == 0:
                        should_stop_after_insert = True
                        self.log("   ✅ 本页无新于数据库的文件，刷新本页后停止收集")
                    elif older_count > 0:
                        self.log(f"   🔄 本页含{older_count}个旧文件，将一并刷新后停止")
                        should_stop_after_insert = True

                if existing_file_ids and not force_refresh:
                    existing_count = 0
                    for file_info in files:
                        file_id = file_info.get('file', {}).get('file_id')
                        if file_id in existing_file_ids:
                            existing_count += 1

                    new_count = len(files) - existing_count
                    self.log(
                        f"   📊 去重分析: 新文件{new_count}个, 已存在{existing_count}个（已存在文件仍会刷新元数据）"
                    )

                    # 整页都是已存在文件：不再提前 break，让 import_file_response 刷新；
                    # 时间范围内继续翻页，非时间范围则在刷新本页后停止（由 db_latest_time 分支保证）
                    if new_count == 0 and not has_time_range and not db_latest_time:
                        should_stop_after_insert = True
                        self.log("   ✅ 当前页文件均已存在，刷新本页后停止收集")

                # 使用完整数据库导入整个API响应
                try:
                    if files:
                        page_stats = self.file_db.import_file_response(data)
                    else:
                        page_stats = {key: 0 for key in total_imported_stats}

                    if existing_file_ids and not force_refresh:
                        existing_file_ids.update(
                            file_info.get('file', {}).get('file_id')
                            for file_info in files
                            if file_info.get('file', {}).get('file_id')
                        )

                    # 累计统计
                    for key in total_imported_stats:
                        total_imported_stats[key] += page_stats.get(key, 0)

                    store_failures = 0
                    self.log(f"   ✅ 第{page_count}页存储完成: 文件+{page_stats.get('files', 0)}, 话题+{page_stats.get('topics', 0)}")

                    # 如果本页有旧数据，插入新数据后停止
                    if should_stop_after_insert:
                        self.log("   ✅ 已插入本页新数据，后续页面均为旧数据，停止收集")
                        self.log("   💡 提示: 如需强制重新收集，请传入 force_refresh=True 参数")
                        break

                    if should_stop_after_range:
                        self.log("   ✅ 已处理时间范围内文件，后续页面早于起始时间，停止收集")
                        break

                except Exception as e:
                    # 存储失败不能原地 continue：那会不推进 current_index 无限重取同一页
                    store_failures += 1
                    self.last_collect_errors += 1
                    self.log(f"   ❌ 第{page_count}页存储失败: {e}")
                    if store_failures >= 3:
                        self.log(f"   🛑 连续 {store_failures} 页存储失败，中止收集（已获取的数据不受影响）")
                        break
                    if not next_index:
                        break
                    current_index = next_index
                    self.log(f"   ⏭️ 跳过本页，继续下一页时间戳: {current_index}")
                    continue

                # 准备下一页
                if next_index:
                    current_index = next_index
                    self.log(f"   ⏭️ 下一页时间戳: {current_index}")
                    # 页间隔已由 smart_delay() 按系统设置节流，这里不再额外等待
                else:
                    self.log("📭 已到达最后一页")
                    break

        except KeyboardInterrupt:
            self.log("⏹️ 用户中断收集")
        except Exception as e:
            self.log(f"❌ 收集过程异常: {e}")

        # 最终统计
        final_stats = self.file_db.get_database_stats()
        final_files = final_stats.get('files', 0)
        new_files = final_files - initial_files

        self.log("🎉 完整文件列表收集完成:")
        self.log(f"   📊 处理页数: {page_count}")
        self.log(f"   📁 新增文件: {new_files} (总计: {final_files})")
        self.log("   📋 累计导入统计:")
        for key, value in total_imported_stats.items():
            if value > 0:
                self.log(f"      {key}: +{value}")

        print("\n📊 当前数据库状态:")
        for table, count in final_stats.items():
            if count > 0:
                print(f"   {table}: {count}")

        return {
            'total_files': final_files,
            'new_files': new_files,
            'pages': page_count,
            **total_imported_stats
        }

    def collect_incremental_files(self) -> Dict[str, int]:
        """增量收集：从数据库最老时间戳开始继续收集"""
        self.log("🔄 开始增量文件收集...")

        # 检查是否需要停止
        if self.check_stop():
            self.log("🛑 任务被停止")
            return {'total_files': 0, 'new_files': 0}

        # 获取数据库时间范围
        time_info = self.get_database_time_range()

        if not time_info['has_data']:
            self.log("📊 数据库为空，将进行全量收集")
            return self.collect_files_by_time()

        oldest_time = time_info['oldest_time']
        newest_time = time_info['newest_time']
        total_files = time_info['total_files']

        self.log("📊 数据库现状:")
        self.log(f"   现有文件数: {total_files}")
        self.log(f"   最老时间: {oldest_time}")
        self.log(f"   最新时间: {newest_time}")

        if not oldest_time:
            self.log("⚠️ 数据库中没有有效的时间信息，进行全量收集")
            return self.collect_files_by_time()

        # 从最老时间戳开始收集更早的文件
        self.log("🎯 将从最老时间戳开始收集更早的文件...")

        # 将时间戳转换为毫秒数用作index
        try:
            if '+' in oldest_time:
                # 处理带时区的时间戳
                from datetime import datetime
                dt = datetime.fromisoformat(oldest_time.replace('+0800', '+08:00'))
                timestamp_ms = int(dt.timestamp() * 1000)
            else:
                # 如果已经是毫秒时间戳
                timestamp_ms = int(oldest_time)

            start_index = str(timestamp_ms)
            self.log(f"🚀 增量收集起始时间戳: {start_index}")

            return self.collect_files_by_time(start_time=start_index)

        except Exception as e:
            self.log(f"⚠️ 时间戳处理失败: {e}")
            self.log("🔄 改为全量收集")
            return self.collect_files_by_time()

    def download_files_from_database(
        self,
        max_files: Optional[int] = None,
        status_filter: str = 'pending',
        file_ids: Optional[List[str]] = None,
        **kwargs,
    ) -> Dict[str, int]:
        """从完整数据库下载文件，状态与文件ID均使用参数化过滤。"""
        self.log("📥 开始从完整数据库下载文件...")
        if max_files:
            self.log(f"   🎯 下载限制: {max_files}个文件")
        self.log(f"   🔍 状态筛选: {status_filter}")
        if file_ids is not None:
            self.log(f"   🎯 文件ID筛选: {len(file_ids)}个")
        recent_days = kwargs.get('recent_days')
        if recent_days:
            self.log(f"   📅 时间筛选: 最近{recent_days}天")
        range_start_dt, range_end_dt = self._resolve_time_range(
            kwargs.get('start_time') or kwargs.get('range_start_time'),
            kwargs.get('end_time') or kwargs.get('range_end_time'),
            kwargs.get('last_days')
        )
        if range_start_dt or range_end_dt:
            start_label = range_start_dt.isoformat() if range_start_dt else "不限"
            end_label = range_end_dt.isoformat() if range_end_dt else "不限"
            self.log(f"   🗓️ 时间范围: {start_label} ~ {end_label}")
        order_by = kwargs.get('order_by', 'create_time DESC')
        self.log(f"   🔃 排序方式: {order_by}")

        # 检查是否需要停止
        if self.check_stop():
            self.log("🛑 任务被停止")
            return {'total_files': 0, 'downloaded': 0, 'skipped': 0, 'failed': 0}

        # 构建查询条件
        query_conditions = "download_status = ?"
        query_params = [status_filter]

        if file_ids is not None:
            if not file_ids:
                query_conditions += " AND 0 = 1"
            else:
                placeholders = ', '.join('?' for _ in file_ids)
                query_conditions += f" AND CAST(file_id AS TEXT) IN ({placeholders})"
                query_params.extend(str(file_id) for file_id in file_ids)

        # 如果指定了recent_days，添加时间筛选条件
        if recent_days:
            from datetime import datetime, timedelta
            cutoff_date = (datetime.now() - timedelta(days=recent_days)).strftime('%Y-%m-%dT%H:%M:%S')
            query_conditions += " AND create_time >= ?"
            query_params.append(cutoff_date)

        if range_start_dt:
            query_conditions += " AND create_time >= ?"
            query_params.append(self._format_db_time_bound(range_start_dt))

        if range_end_dt:
            query_conditions += " AND create_time <= ?"
            query_params.append(self._format_db_time_bound(range_end_dt, upper=True))

        # 从完整数据库获取文件列表（使用状态筛选和时间筛选）
        if max_files:
            query = f'''
                SELECT file_id, name, size, download_count, create_time
                FROM files
                WHERE {query_conditions}
                ORDER BY {order_by}
                LIMIT ?
            '''
            query_params.append(max_files)
            self.file_db.cursor.execute(query, tuple(query_params))
        else:
            query = f'''
                SELECT file_id, name, size, download_count, create_time
                FROM files
                WHERE {query_conditions}
                ORDER BY {order_by}
            '''
            self.file_db.cursor.execute(query, tuple(query_params))

        files_to_download = self.file_db.cursor.fetchall()

        if not files_to_download:
            self.log(f"📭 数据库中没有状态为 '{status_filter}' 的文件可下载")
            return {'total_files': 0, 'downloaded': 0, 'skipped': 0, 'failed': 0}

        self.log(f"📋 找到 {len(files_to_download)} 个待下载文件")

        stats = {'total_files': len(files_to_download), 'downloaded': 0, 'skipped': 0, 'failed': 0}

        for i, (file_id, file_name, file_size, download_count, _create_time) in enumerate(files_to_download, 1):
            # 检查是否需要停止
            if self.check_stop():
                self.log("🛑 下载任务被停止")
                break

            try:
                self.log(f"【{i}/{len(files_to_download)}】{file_name}")
                self.log(f"   📊 文件ID: {file_id}, 大小: {file_size/1024:.1f}KB, 下载次数: {download_count}")

                # 构造文件信息结构（使用正确的file_id）
                file_info = {
                    'file': {
                        'id': file_id,  # 使用正确的file_id
                        'name': file_name,
                        'size': file_size,
                        'download_count': download_count
                    }
                }

                # 下载文件
                result = self.download_file(file_info)

                if result == "skipped":
                    stats['skipped'] += 1
                    self.log("   ⚠️ 文件已存在，跳过下载")
                    # 与单文件下载保持一致：本地已有完整文件就是「已完成」，
                    # 统一写 completed，避免同一件事在库里出现 completed/skipped 两种状态。
                    self.file_db.cursor.execute('''
                        UPDATE files
                        SET download_status = 'completed',
                            local_path = COALESCE(NULLIF(local_path, ''), ?),
                            download_time = CURRENT_TIMESTAMP
                        WHERE file_id = ?
                    ''', (self._resolve_download_target(file_id, file_name, file_size), file_id,))
                    self.file_db.conn.commit()
                elif result:
                    stats['downloaded'] += 1
                    # 更新数据库状态为已完成
                    self.file_db.cursor.execute('''
                        UPDATE files
                        SET download_status = 'completed',
                            local_path = ?,
                            download_time = CURRENT_TIMESTAMP
                        WHERE file_id = ?
                    ''', (self._resolve_download_target(file_id, file_name, file_size), file_id))
                    self.file_db.conn.commit()
                    self.log("   ✅ 数据库状态已更新为: completed")

                    # 检查长休眠
                    self.check_long_delay()

                    # 如果不是最后一个文件，进行下载间隔
                    if i < len(files_to_download):
                        self.download_delay()
                else:
                    stats['failed'] += 1
                    self.log("   ❌ 下载失败")
                    # 更新数据库状态为失败
                    self.file_db.cursor.execute('''
                        UPDATE files
                        SET download_status = 'failed',
                            download_time = CURRENT_TIMESTAMP
                        WHERE file_id = ?
                    ''', (file_id,))
                    self.file_db.conn.commit()

            except FileDownloadStopped:
                self.log("🛑 下载任务被停止")
                break
            except KeyboardInterrupt:
                self.log("⏹️ 用户中断下载")
                break
            except Exception as e:
                self.log(f"   ❌ 处理文件异常: {e}")
                stats['failed'] += 1
                continue

        self.log("🎉 数据库下载完成:")
        self.log(f"   📊 总文件数: {stats['total_files']}")
        self.log(f"   ✅ 下载成功: {stats['downloaded']}")
        self.log(f"   ⚠️ 跳过: {stats['skipped']}")
        self.log(f"   ❌ 失败: {stats['failed']}")

        return stats

    def show_database_stats(self):
        """显示完整数据库统计信息"""
        print("\n📊 完整数据库统计信息:")
        print("="*60)
        print(f"📁 数据库文件: {self.db_path}")

        # 使用新数据库的统计方法
        stats = self.file_db.get_database_stats()

        # 主要数据统计
        total_files = stats.get('files', 0)
        total_topics = stats.get('topics', 0)
        total_users = stats.get('users', 0)
        total_groups = stats.get('groups', 0)

        print("📈 核心数据:")
        print(f"   📄 文件数量: {total_files:,}")
        print(f"   💬 话题数量: {total_topics:,}")
        print(f"   👥 用户数量: {total_users:,}")
        print(f"   🏠 群组数量: {total_groups:,}")

        # 文件大小统计
        self.file_db.cursor.execute("SELECT SUM(size) FROM files WHERE size IS NOT NULL")
        result = self.file_db.cursor.fetchone()
        total_size = result[0] if result and result[0] else 0

        if total_size > 0:
            print(f"💾 总文件大小: {total_size/1024/1024:.2f} MB")

        # 详细表统计
        print("\n📋 详细表统计:")
        for table_name, count in stats.items():
            if count > 0:
                # 添加表情符号
                emoji_map = {
                    'files': '📄', 'groups': '🏠', 'users': '👥', 'topics': '💬',
                    'talks': '💭', 'images': '🖼️', 'topic_files': '📎',
                    'latest_likes': '👍', 'comments': '💬', 'like_emojis': '😊',
                    'user_liked_emojis': '❤️', 'columns': '📚', 'topic_columns': '🔗',
                    'solutions': '💡', 'solution_files': '📋', 'file_topic_relations': '🔗',
                    'api_responses': '📡'
                }
                emoji = emoji_map.get(table_name, '📊')
                print(f"   {emoji} {table_name}: {count:,}")

        # 文件创建时间范围
        self.file_db.cursor.execute('''
            SELECT MIN(create_time), MAX(create_time), COUNT(*)
            FROM files
            WHERE create_time IS NOT NULL
        ''')
        time_result = self.file_db.cursor.fetchone()

        if time_result and time_result[2] > 0:
            min_time, max_time, time_count = time_result
            print("\n⏰ 文件时间范围:")
            print(f"   最早文件: {min_time}")
            print(f"   最新文件: {max_time}")
            print(f"   有时间信息的文件: {time_count:,}")

        # API响应统计
        self.file_db.cursor.execute('''
            SELECT succeeded, COUNT(*)
            FROM api_responses
            GROUP BY succeeded
        ''')
        api_stats = self.file_db.cursor.fetchall()

        if api_stats:
            print("\n📡 API响应统计:")
            for succeeded, count in api_stats:
                status = "成功" if succeeded else "失败"
                emoji = "✅" if succeeded else "❌"
                print(f"   {emoji} {status}: {count:,}")

        print("="*60)

    def adjust_settings(self):
        """调整下载设置"""
        print("\n🔧 当前下载设置:")
        print(f"   下载间隔: {self.download_interval_min}-{self.download_interval_max}秒 ({self.download_interval_min/60:.1f}-{self.download_interval_max/60:.1f}分钟)")
        print(f"   长休眠间隔: 每{self.long_delay_interval}个文件")
        print(f"   长休眠时间: {self.long_delay_min}-{self.long_delay_max}秒 ({self.long_delay_min/60:.1f}-{self.long_delay_max/60:.1f}分钟)")
        print(f"   下载目录: {self.download_dir}")

        try:
            new_interval = int(input(f"长休眠间隔 (当前每{self.long_delay_interval}个文件): ") or self.long_delay_interval)
            new_dir = input(f"下载目录 (当前: {self.download_dir}): ").strip() or self.download_dir

            self.long_delay_interval = max(new_interval, 1)

            if new_dir != self.download_dir:
                self.download_dir = new_dir
                os.makedirs(new_dir, exist_ok=True)
                print(f"📁 下载目录已更新: {os.path.abspath(new_dir)}")

            print("✅ 设置已更新")

        except ValueError:
            print("❌ 输入无效，保持原设置")

    def close(self):
        """关闭资源"""
        if hasattr(self, 'file_db') and self.file_db:
            self.file_db.close()
            print("🔒 文件数据库连接已关闭")
