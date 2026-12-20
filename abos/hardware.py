"""Detect RAM, CPU, GPU, disk and OS. Standard library only.

Every value that cannot be read is None with a warning, never a guess. All
outside access goes through Probes, so tests can simulate any machine.
"""
import glob
import os
import platform
import shutil
import subprocess

GB = 1024 ** 3


class Probes:
    def system(self):
        return platform.system()

    def release(self):
        return (platform.mac_ver()[0] if platform.system() == "Darwin" else "") or platform.release()

    def machine(self):
        return platform.machine()

    def processor(self):
        return platform.processor()

    def cpu_count(self):
        return os.cpu_count()

    def sysconf_ram(self):
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")

    def windows_memory(self):
        """(total, available) in bytes."""
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in
                ("total", "avail", "total_page", "avail_page", "total_virtual",
                 "avail_virtual", "avail_extended")]

        status = Status()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("GlobalMemoryStatusEx failed")
        return status.total, status.avail

    def read(self, path):
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()

    def glob(self, pattern):
        return sorted(glob.glob(pattern))

    def run(self, command):
        """stdout of a fixed command, or None if it is missing or fails."""
        if not shutil.which(command[0]):
            return None
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None

    def disk(self, path):
        usage = shutil.disk_usage(path)
        return usage.total, usage.free


def _try(fn):
    try:
        return fn()
    except (OSError, ValueError, AttributeError, KeyError, IndexError):
        return None


def _gb(value):
    return None if value is None else round(value / GB, 2)


def _meminfo(probes, field):
    for line in probes.read("/proc/meminfo").splitlines():
        if line.startswith(field + ":"):
            return int(line.split()[1]) * 1024
    return None


PRESSURE = {"1": "normal", "2": "warning", "4": "critical"}


def _pressure(probes):
    """macOS kernel memory pressure level, or None if it cannot be read."""
    text = _try(lambda: probes.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]))
    return PRESSURE.get((text or "").strip())


def _vm_stat_available(text, pressure=None):
    """An estimate. Inactive pages can need compressing or swapping before reuse,
    so they only count while the kernel is not reporting pressure."""
    page, pages = 4096, 0
    counted = ("Pages free", "Pages speculative")
    if pressure not in ("warning", "critical"):
        counted += ("Pages inactive",)
    for line in text.splitlines():
        if "page size of" in line:
            page = int(line.split("page size of")[1].split()[0])
        elif line.startswith(counted):
            pages += int(line.split(":")[1].strip().rstrip("."))
    return pages * page or None


def _memory(probes, system, pressure=None):
    """(total, available) in bytes. A Linux container limit lowers both."""
    if system == "Windows":
        return _try(probes.windows_memory) or (None, None)
    total = _try(probes.sysconf_ram)
    available = None
    if system == "Darwin":
        available = _try(lambda: _vm_stat_available(probes.run(["vm_stat"]) or "", pressure))
    elif system == "Linux":
        total = total or _try(lambda: _meminfo(probes, "MemTotal"))
        available = _try(lambda: _meminfo(probes, "MemAvailable"))
        limit = _try(lambda: int(probes.read("/sys/fs/cgroup/memory.max")))
        if limit and total and limit < total:
            used = _try(lambda: int(probes.read("/sys/fs/cgroup/memory.current"))) or 0
            total = limit
            available = min(limit - used, available if available is not None else limit)
    return total, available


def _cpu_model(probes, system):
    name = None
    if system == "Darwin":
        name = (probes.run(["sysctl", "-n", "machdep.cpu.brand_string"]) or "").strip()
    elif system == "Linux":
        name = _try(lambda: next(
            line.split(":", 1)[1].strip() for line in probes.read("/proc/cpuinfo").splitlines()
            if line.startswith("model name")) if "model name" in probes.read("/proc/cpuinfo") else None)
    return name or probes.processor() or None


def _gpus(probes, system, machine, cpu):
    if system == "Darwin" and machine == "arm64":
        # Apple silicon shares system RAM with the GPU, so there is no separate VRAM.
        return [{"name": cpu or "Apple GPU", "vram_gb": None, "unified": True}]
    found = []
    text = probes.run(["nvidia-smi", "--query-gpu=name,memory.total",
                       "--format=csv,noheader,nounits"])
    for line in (text or "").splitlines():
        name, _, mib = line.rpartition(",")
        if name and mib.strip().isdigit():
            found.append({"name": name.strip(), "vram_gb": round(int(mib) / 1024, 2),
                          "unified": False})
    if system == "Linux":
        for path in probes.glob("/sys/class/drm/card*/device/mem_info_vram_total"):
            size = _try(lambda: int(probes.read(path)))
            # Small values are integrated graphics carve-outs, not a usable pool.
            if size and size >= 2 * GB:
                found.append({"name": "AMD GPU", "vram_gb": _gb(size), "unified": False})
    return found


def detect(path=".", probes=None):
    probes = probes or Probes()
    system, machine = probes.system(), probes.machine()
    pressure = _pressure(probes) if system == "Darwin" else None
    total, available = _memory(probes, system, pressure)
    cpu = _cpu_model(probes, system)
    disk = _try(lambda: probes.disk(path)) or (None, None)
    gpus = _gpus(probes, system, machine, cpu)
    warnings = []
    if total is None:
        warnings.append("Total RAM could not be read.")
    if available is None:
        warnings.append("Available RAM could not be read.")
    if pressure in ("warning", "critical"):
        warnings.append("macOS reports %s memory pressure." % pressure)
    if not gpus:
        warnings.append("No GPU detected. Only NVIDIA, Linux AMD and Apple silicon are checked.")
    return {"os": system, "os_version": probes.release(), "arch": machine,
            "cpu_model": cpu, "cpu_cores": probes.cpu_count(),
            "ram_total_gb": _gb(total), "ram_available_gb": _gb(available),
            "memory_pressure": pressure, "gpus": gpus, "disk_total_gb": _gb(disk[0]), "disk_free_gb": _gb(disk[1]),
            "warnings": warnings}
