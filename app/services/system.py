"""Load and temperature of the Pi, read from the files of the Linux kernel.

CPU and GPU are given as counters that only grow. The dashboard takes the difference between
two readings, so nothing has to run in the background here. A missing or odd file gives None.
"""
import shutil
from collections.abc import Callable
from pathlib import Path

ROOT = Path("/")
_CPU = "sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq"
_TEMPERATURE = "sys/class/thermal/thermal_zone0/temp"
_GPU = "sys/devices/platform/v3dbus/*/gpu_stats"


def _safe[T](read: Callable[[Path], T], path: Path) -> T | None:
    """One value that cannot be read must not hide the others."""
    try:
        return read(path)
    except (OSError, ValueError, IndexError, KeyError):
        return None


def _text(path: Path) -> str | None:
    return _safe(Path.read_text, path)


def _number(path: Path) -> int | None:
    return _safe(lambda file: int(file.read_text()), path)


def _cpu(root: Path) -> dict | None:
    """Ticks of all cores: user, nice, system, idle, iowait, irq, softirq, steal."""
    text = _text(root / "proc/stat")
    if not text:
        return None
    ticks = [int(value) for value in text.splitlines()[0].split()[1:9]]
    return {"busy": sum(ticks) - ticks[3] - ticks[4], "total": sum(ticks)}


def _gpu(root: Path) -> dict | None:
    """Nanoseconds of the busiest queue. The columns are: queue, timestamp, jobs, runtime."""
    text = next(filter(None, map(_text, root.glob(_GPU))), None)
    rows = [line.split() for line in (text or "").splitlines()[1:] if line.strip()]
    if not rows:
        return None
    return {"queues": {row[0]: int(row[3]) for row in rows}, "total": int(rows[0][1])}


def _memory(root: Path) -> dict | None:
    lines = (line.split(":") for line in (_text(root / "proc/meminfo") or "").splitlines())
    kilobytes = {name: int(value.split()[0]) for name, value in lines}
    if "MemAvailable" not in kilobytes:
        return None
    total = kilobytes["MemTotal"] * 1024
    return {"used": total - kilobytes["MemAvailable"] * 1024, "total": total}


def _uptime(path: Path) -> int:
    return int(float(path.read_text().split()[0]))


def _low_voltage(root: Path) -> bool:
    return any(_number(path) == 1 for path in root.glob("sys/class/hwmon/*/in0_lcrit_alarm"))


def read_system(root: Path = ROOT) -> dict:
    temperature, clock = _number(root / _TEMPERATURE), _number(root / _CPU)
    disk = shutil.disk_usage(root)
    return {
        "cpu": _safe(_cpu, root), "gpu": _safe(_gpu, root), "memory": _safe(_memory, root),
        "disk": {"used": disk.used, "total": disk.used + disk.free},
        "temperature": None if temperature is None else round(temperature / 1000, 1),
        "clock_mhz": None if clock is None else clock // 1000,
        "uptime_seconds": _safe(_uptime, root / "proc/uptime"),
        "low_voltage": _low_voltage(root),
    }
