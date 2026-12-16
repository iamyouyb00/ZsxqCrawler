# -*- coding: utf-8 -*-
"""pytest 全局隔离：把数据目录固定到临时目录。

`backend.packaged_path.get_data_dir()` 在未显式指定 `ZSXQ_DATA_DIR` 时，
会回退到 Electron 的 userData 目录（与安装版共用同一份真实数据）。
测试若直接 import `backend.main`，`ensure_ca_bundle()` 会覆盖真实数据目录里的
`output/cacert.pem`，`DatabasePathManager` 也可能写入 `config.toml`。

这里在导入被测模块之前就把环境变量指向临时目录，保证测试永远不碰真实数据。

会话根目录的选取顺序（任一候选目录「能建 output/logs 且能写探针文件」即采用）：

1. `ZSXQ_TEST_TMP`：显式指定，CI 与企业受控机器用这个；
2. 仓库内 `.pytest_tmp/session-<pid>-<rand>`：本地默认，避免写系统 TEMP；
3. 系统临时目录下的 `mkdtemp()`：仅仓库目录不可写时兜底。

之所以要三级回退：`mkdtemp()` 建出的目录在某些受限环境（沙箱、组策略、
带显式 DACL 的 TEMP）里对当前令牌不可写，此时 `mkdir` 会抛
`PermissionError [WinError 5]`，而 conftest 在 import 阶段抛异常会让
**整套用例一个都跑不起来**。优先用仓库内目录可以避开这个限制。
"""

import atexit
import os
import pathlib
import shutil
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _relax_directory_mode() -> None:
    """让测试创建的目录使用继承权限，而不是 pytest 的 0o700。

    pytest 建 basetemp 用 `Path.mkdir(mode=0o700)`。在 Windows 上这会写入一条
    只授予当前用户 SID 的显式 DACL，替换掉从父目录继承的权限项；受限令牌
    （沙箱/AppContainer）拿不到继承来的包 SID，于是「自己刚建的目录」也读不了、
    写不了，报 `PermissionError [WinError 5]`。

    测试只需要一个可读写的普通目录，不需要私有权限，因此这里把 mkdir 的 mode
    固定成默认值。只影响本进程内的测试，不改产品代码。
    """
    original_mkdir = pathlib.Path.mkdir

    def _mkdir(self, mode: int = 0o777, parents: bool = False, exist_ok: bool = False):
        return original_mkdir(self, 0o777, parents=parents, exist_ok=exist_ok)

    pathlib.Path.mkdir = _mkdir


def _relax_os_mkdir_mode() -> None:
    """同上，但覆盖 `tempfile.mkdtemp()` 直接调用的 `os.mkdir`。

    不少用例用 `tempfile.TemporaryDirectory()` 建临时库目录，而 `mkdtemp`
    固定传 `0o700`。受限令牌下该目录随后无法写（sqlite 报
    `unable to open database file`）也无法删除。测试目录不需要私有权限。
    """
    original_mkdir = os.mkdir

    def _mkdir(path, mode: int = 0o777, *, dir_fd=None):
        if dir_fd is not None:
            return original_mkdir(path, 0o777, dir_fd=dir_fd)
        return original_mkdir(path, 0o777)

    os.mkdir = _mkdir


_relax_directory_mode()
_relax_os_mkdir_mode()


def _ensure_basetemp_parent() -> None:
    """提前建出 `--basetemp` 的父目录。

    pytest 处理 `--basetemp` 时只做 `basetemp.mkdir(mode=0o700)`，**不带 parents**：
    父目录不存在就直接 `FileNotFoundError: [WinError 3]`。本机因为 `.pytest_tmp`
    是历史遗留目录所以一直没暴露，干净检出（CI）上一跑就是 217 个 ERROR at setup。
    这里在 collection 阶段先建出父目录，让 `--basetemp` 在全新工作区也可用。
    """
    for parent in {_REPO_ROOT / ".pytest_tmp", Path.cwd() / ".pytest_tmp"}:
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


_ensure_basetemp_parent()


def _candidates():
    override = os.environ.get("ZSXQ_TEST_TMP")
    if override:
        yield Path(override).expanduser()
    yield _REPO_ROOT / ".pytest_tmp" / f"session-{os.getpid()}-{os.urandom(4).hex()}"
    try:
        yield Path(tempfile.mkdtemp(prefix="zsxq-tests-"))
    except OSError:
        pass


def _usable(root: Path) -> bool:
    """建出 output/logs 并写一个探针文件，确认该目录对当前进程真的可写。"""
    try:
        (root / "output" / "logs").mkdir(parents=True, exist_ok=True)
        probe = root / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _pick_session_root() -> Path:
    for root in _candidates():
        if _usable(root):
            return root
    raise RuntimeError(
        "无法创建可写的测试临时目录：请设置 ZSXQ_TEST_TMP 指向一个当前用户可写的目录"
    )


_session_root = _pick_session_root()

os.environ["ZSXQ_DATA_DIR"] = str(_session_root)
os.environ["ZSXQ_LOG_DIR"] = str(_session_root / "output" / "logs")
os.environ["ZSXQ_TEST_TMP_ROOT"] = str(_session_root)
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
# Loguru 的 enqueue 走 multiprocessing 命名管道，受限环境（沙箱/只读 CI runner）
# 下会在 import 阶段抛 PermissionError，让整套用例收集失败。测试不需要异步写盘。
os.environ["ZSXQ_LOG_ENQUEUE"] = "0"


def _cleanup() -> None:
    """尽力清理会话目录；失败不影响测试结果（受限环境可能删不掉）。"""
    shutil.rmtree(_session_root, ignore_errors=True)


atexit.register(_cleanup)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_rate_limit_guard():
    """每个用例前后清空进程级全局状态：1059 冷却与出网并发名额。

    两者都是进程级全局量：某个用例里模拟一次 1059、或留下一个没退出的任务线程占着
    出网名额，都会让后面的用例静默走本地回退 / 排队不返回，产生难查的连锁失败。
    """
    from backend import outbound_queue, rate_limit_guard

    rate_limit_guard.reset()
    outbound_queue.reset()
    yield
    rate_limit_guard.reset()
    outbound_queue.reset()
