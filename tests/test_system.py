"""Load and temperature of the Pi, read from made-up kernel files."""
import pytest

from app.services.system import read_system

FILES = {
    "proc/stat": "cpu  100 10 50 800 40 0 5 0 0 0\ncpu0 1 1 1 1 1 1 1 1 0 0\n",
    "proc/meminfo": "MemTotal:  8000 kB\nMemFree:  100 kB\nMemAvailable:  6000 kB\n",
    "proc/uptime": "81807.62 296496.20\n",
    "sys/class/thermal/thermal_zone0/temp": "49660\n",
    "sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq": "1800000\n",
    "sys/class/hwmon/hwmon1/in0_lcrit_alarm": "1\n",
    "sys/devices/platform/v3dbus/fec00000.v3d/gpu_stats":
        "queue\ttimestamp\tjobs\truntime\nbin\t9000\t1\t200\nrender\t9000\t2\t700\n",
}


def write(folder, files):
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)


def test_reads_the_kernel_files(tmp_path):
    write(tmp_path, FILES)
    data = read_system(tmp_path)
    assert data["cpu"] == {"busy": 165, "total": 1005}
    assert data["gpu"] == {"queues": {"bin": 200, "render": 700}, "total": 9000}
    assert data["memory"] == {"used": 2000 * 1024, "total": 8000 * 1024}
    assert (data["temperature"], data["clock_mhz"], data["uptime_seconds"]) == (49.7, 1800, 81807)
    assert data["low_voltage"] is True and 0 < data["disk"]["used"] <= data["disk"]["total"]


def test_missing_files_are_no_problem(tmp_path):
    data = read_system(tmp_path)
    assert {data[key] for key in ("cpu", "gpu", "memory", "temperature", "uptime_seconds")} == {None}
    assert data["low_voltage"] is False


@pytest.mark.parametrize("odd", ["", " \n", "cpu 1 2\n", "a b\nbin 9000 1\n", "x: \n", "--5", b"\xff\xfe"])
def test_an_odd_file_only_hides_its_own_value(tmp_path, odd):
    write(tmp_path, FILES | {name: odd for name in FILES if "meminfo" not in name})
    data = read_system(tmp_path)
    assert {data[key] for key in ("cpu", "gpu", "temperature", "uptime_seconds")} == {None}
    assert data["memory"]["total"] == 8000 * 1024
    write(tmp_path, {"proc/meminfo": odd})
    assert read_system(tmp_path)["memory"] is None


def test_only_for_the_logged_in_user(world):
    assert world.client(login=False).get("/api/system").status_code == 401
    assert world.client().get("/api/system").json()["cpu"]["total"] > 0
