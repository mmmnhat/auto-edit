"""Cross-process hardware & concurrency guard + disk probe cache for VisionCut.

Prevents NVENC/CUDA VRAM saturation and driver freezes when multiple channels
(Bonk!, ITV, Animal Whoops) run in parallel, while keeping single-channel runs
fast via bounded hardware encoding and transparent fast libx264 spillover.
"""

from __future__ import annotations

import functools
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

if os.name == "nt":
    import msvcrt
else:  # pragma: no cover - POSIX fallback
    import fcntl


_THREAD_SLOT_LOCKS_GUARD = threading.Lock()
_THREAD_SLOT_LOCKS: Dict[str, threading.Lock] = {}
_DISK_CACHE_IO_GUARD = threading.Lock()


def _get_thread_lock(key: str) -> threading.Lock:
    with _THREAD_SLOT_LOCKS_GUARD:
        lk = _THREAD_SLOT_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _THREAD_SLOT_LOCKS[key] = lk
        return lk


def get_nvenc_slot_limit(default_slots: int = 5) -> int:
    """Return max concurrent NVENC sessions across all local processes."""
    raw = os.environ.get("VISIONCUT_MAX_NVENC", "").strip()
    if raw:
        try:
            return max(0, min(16, int(raw)))
        except ValueError:
            pass
    return max(0, int(default_slots))


def choose_safe_worker_count(requested: int = 4, cap: Optional[int] = None) -> int:
    """Return full requested worker count unless bounded by cap or VISIONCUT_MAX_WORKERS."""
    env_raw = os.environ.get("VISIONCUT_MAX_WORKERS", "").strip()
    if env_raw:
        try:
            return max(1, min(16, int(env_raw)))
        except ValueError:
            pass
    n = max(1, int(requested))
    return min(n, int(cap)) if cap is not None else n


def allow_cuda_decode() -> bool:
    """Keep CUDA decode enabled by default for fast zero-copy NVENC unless VISIONCUT_HW_DECODE=0."""
    return os.environ.get("VISIONCUT_HW_DECODE", "1").strip() not in ("0", "false", "no")


@functools.lru_cache(maxsize=1)
def ffmpeg_has_nvenc() -> bool:
    """Cached probe for h264_nvenc availability in system ffmpeg."""
    if not shutil.which("ffmpeg"):
        return False
    try:
        res = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
            check=False,
        )
        return "h264_nvenc" in (res.stdout or "")
    except Exception:
        return False


def _try_lock_fd(fd: int) -> bool:
    if os.name == "nt":
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    else:  # pragma: no cover
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:  # pragma: no cover
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


class NvencSlotLease:
    """Bounded cross-process + cross-thread lockfile lease for GPU NVENC encodes.

    When all slots are occupied within ``wait_timeout_s``, ``acquired`` stays False
    instead of deadlocking so callers can spill cleanly to fast CPU libx264.
    """

    def __init__(
        self,
        max_slots: Optional[int] = None,
        wait_timeout_s: float = 1.5,
        lock_dir: Optional[str] = None,
    ) -> None:
        self.max_slots = get_nvenc_slot_limit() if max_slots is None else max(0, int(max_slots))
        self.wait_timeout_s = max(0.0, float(wait_timeout_s))
        self.lock_dir = Path(lock_dir) if lock_dir else (Path(tempfile.gettempdir()) / "visioncut_nvenc_slots")
        self.acquired: bool = False
        self.slot_index: Optional[int] = None
        self._fd: Optional[int] = None
        self._thread_lock: Optional[threading.Lock] = None

    def __enter__(self) -> "NvencSlotLease":
        if self.max_slots <= 0:
            self.acquired = False
            return self

        self.lock_dir.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.wait_timeout_s

        while True:
            for slot in range(self.max_slots):
                slot_path = self.lock_dir / f"nvenc_slot_{slot}.lock"
                tlock = _get_thread_lock(str(slot_path))
                if not tlock.acquire(blocking=False):
                    continue
                fd: Optional[int] = None
                try:
                    fd = os.open(str(slot_path), os.O_CREAT | os.O_RDWR, 0o666)
                    if _try_lock_fd(fd):
                        self._fd = fd
                        self._thread_lock = tlock
                        self.slot_index = slot
                        self.acquired = True
                        return self
                    os.close(fd)
                    fd = None
                    tlock.release()
                except OSError:
                    if fd is not None:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                    tlock.release()

            if time.monotonic() >= deadline:
                self.acquired = False
                return self
            time.sleep(0.04)

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        fd = self._fd
        tlock = self._thread_lock
        self._fd = None
        self._thread_lock = None
        self.acquired = False
        self.slot_index = None
        if fd is not None:
            try:
                _unlock_fd(fd)
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if tlock is not None:
            try:
                tlock.release()
            except RuntimeError:
                pass


def run_ffmpeg_encode_safe(
    build_cmd_fn: Callable[[str, bool], List[str]],
    encoder_pref: str = "auto",
    wait_timeout_s: float = 0.35,
    allow_cpu_fallback: bool = True,
    max_slots: Optional[int] = None,
    lock_dir: Optional[str] = None,
    timeout: Optional[int] = 180,
    check: bool = True,
) -> Dict[str, Any]:
    """Run an FFmpeg encode command under cross-process NVENC lease with CPU fallback.

    ``build_cmd_fn(encoder_name, use_hwaccel)`` receives ``("h264_nvenc", bool)``
    or ``("libx264", False)`` and returns the full argv list.
    """
    want_nvenc = encoder_pref == "h264_nvenc" or (encoder_pref == "auto" and ffmpeg_has_nvenc())
    use_hwdec = allow_cuda_decode()

    if want_nvenc:
        with NvencSlotLease(max_slots=max_slots, wait_timeout_s=wait_timeout_s, lock_dir=lock_dir) as lease:
            if lease.acquired:
                cmd = build_cmd_fn("h264_nvenc", use_hwdec)
                res = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=timeout,
                    check=False,
                )
                if res.returncode == 0:
                    return {
                        "ok": True,
                        "encoder": "h264_nvenc",
                        "fallback": False,
                        "slot_index": lease.slot_index,
                        "returncode": 0,
                        "stderr": "",
                    }
                if not allow_cpu_fallback:
                    if check:
                        raise subprocess.CalledProcessError(res.returncode, cmd, res.stdout, res.stderr)
                    return {
                        "ok": False,
                        "encoder": "h264_nvenc",
                        "fallback": False,
                        "returncode": res.returncode,
                        "stderr": (res.stderr or b"").decode("utf-8", errors="ignore"),
                    }

    if not allow_cpu_fallback and want_nvenc:
        raise RuntimeError("No NVENC slot available and allow_cpu_fallback=False")

    cpu_enc = encoder_pref if (encoder_pref not in ("auto", "h264_nvenc")) else "libx264"
    cmd_cpu = build_cmd_fn(cpu_enc, False)
    res_cpu = subprocess.run(
        cmd_cpu,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    if res_cpu.returncode != 0 and check:
        raise subprocess.CalledProcessError(res_cpu.returncode, cmd_cpu, res_cpu.stdout, res_cpu.stderr)
    return {
        "ok": res_cpu.returncode == 0,
        "encoder": cpu_enc,
        "fallback": bool(want_nvenc),
        "slot_index": None,
        "returncode": res_cpu.returncode,
        "stderr": (res_cpu.stderr or b"").decode("utf-8", errors="ignore"),
    }


def file_signature(path: str | Path) -> str:
    """Return fast cache key ``normpath|size|mtime_ns`` for incremental disk caches."""
    p = Path(path)
    try:
        st = p.stat()
        return f"{os.path.normcase(os.path.abspath(str(p)))}|{int(st.st_size)}|{int(st.st_mtime_ns)}"
    except OSError:
        return f"{os.path.normcase(os.path.abspath(str(p)))}|missing"


def load_disk_cache(cache_path: str | Path) -> Dict[str, Any]:
    """Thread-safe load of a JSON probe/audio cache mapping."""
    p = Path(cache_path)
    if not p.exists():
        return {}
    with _DISK_CACHE_IO_GUARD:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def save_disk_cache(cache_path: str | Path, payload: Dict[str, Any]) -> None:
    """Atomic thread-safe write of a JSON probe/audio cache mapping."""
    p = Path(cache_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with _DISK_CACHE_IO_GUARD:
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(p))
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
