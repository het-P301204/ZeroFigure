"""Resource limits for worker processes (Windows Job Objects via ctypes).

Every worker process that parses untrusted PDFs is assigned to a Job Object with a
per-process memory limit, so a malicious or pathological document cannot exhaust system
memory.  The job is configured with KILL_ON_JOB_CLOSE so workers never outlive the app.
"""
from __future__ import annotations

import os
import sys

_JOBS: list = []  # keep handles alive


def limit_process(pid: int, memory_bytes: int | None) -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
        JobObjectExtendedLimitInformation = 9
        PROCESS_SET_QUOTA = 0x0100
        PROCESS_TERMINATE = 0x0001

        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return False
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        if memory_bytes:
            flags |= JOB_OBJECT_LIMIT_PROCESS_MEMORY
            info.ProcessMemoryLimit = int(memory_bytes)
        info.BasicLimitInformation.LimitFlags = flags
        if not kernel32.SetInformationJobObject(job, JobObjectExtendedLimitInformation,
                                                ctypes.byref(info), ctypes.sizeof(info)):
            kernel32.CloseHandle(job)
            return False
        hproc = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        if not hproc:
            kernel32.CloseHandle(job)
            return False
        ok = bool(kernel32.AssignProcessToJobObject(job, hproc))
        kernel32.CloseHandle(hproc)
        if ok:
            _JOBS.append(job)
        else:
            kernel32.CloseHandle(job)
        return ok
    except Exception:
        return False


def lower_priority() -> None:
    """Run the current (worker) process at below-normal priority so the UI stays fluid."""
    if os.name != "nt":
        try:
            os.nice(5)
        except Exception:
            pass
        return
    try:
        import ctypes
        BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),
                                                BELOW_NORMAL_PRIORITY_CLASS)
    except Exception:
        pass


NETWORK_BLOCKED_MSG = "Network access is disabled in ZeroFigure worker processes."


def _is_loopback(address) -> bool:
    import ipaddress
    host = address[0] if isinstance(address, (tuple, list)) else address
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    if host in (None, "", "localhost"):
        return True
    try:
        return ipaddress.ip_address(str(host).split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def block_network() -> None:
    """Defence in depth: refuse all non-loopback network traffic inside worker processes.

    Document processing never needs the network; this guarantees no library or crafted document
    can trigger a connection or DNS lookup from a worker.  Loopback stays usable because asyncio
    (used by pyHanko) builds its internal self-pipe from a localhost socket pair on Windows.  The
    ``socket.socket`` class itself is kept intact (``ssl`` subclasses it); only its connecting /
    sending methods and name resolution are guarded.
    """
    try:
        import socket

        cls = socket.socket
        orig_connect, orig_connect_ex, orig_sendto = cls.connect, cls.connect_ex, cls.sendto
        orig_getaddrinfo, orig_gethostbyname = socket.getaddrinfo, socket.gethostbyname

        def connect(self, address):
            if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address):
                raise OSError(NETWORK_BLOCKED_MSG)
            return orig_connect(self, address)

        def connect_ex(self, address):
            if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address):
                raise OSError(NETWORK_BLOCKED_MSG)
            return orig_connect_ex(self, address)

        def sendto(self, data, *args):
            address = args[-1] if args else None
            if self.family in (socket.AF_INET, socket.AF_INET6) and address is not None and not _is_loopback(address):
                raise OSError(NETWORK_BLOCKED_MSG)
            return orig_sendto(self, data, *args)

        def getaddrinfo(host, *args, **kwargs):
            if not _is_loopback(host):
                raise socket.gaierror(NETWORK_BLOCKED_MSG)
            return orig_getaddrinfo(host, *args, **kwargs)

        def gethostbyname(host):
            if not _is_loopback(host):
                raise socket.gaierror(NETWORK_BLOCKED_MSG)
            return orig_gethostbyname(host)

        cls.connect, cls.connect_ex, cls.sendto = connect, connect_ex, sendto
        socket.getaddrinfo, socket.gethostbyname = getaddrinfo, gethostbyname

        # the remaining resolver entry points and datagram send variants
        def _guard_name(orig):
            def guarded(host, *a, **kw):
                target = host[0] if isinstance(host, (tuple, list)) else host
                if not _is_loopback(target):
                    raise socket.gaierror(NETWORK_BLOCKED_MSG)
                return orig(host, *a, **kw)
            return guarded

        for name in ("gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            if hasattr(socket, name):
                setattr(socket, name, _guard_name(getattr(socket, name)))
        if hasattr(cls, "sendmsg"):
            orig_sendmsg = cls.sendmsg

            def sendmsg(self, buffers, ancdata=(), flags=0, address=None):
                if self.family in (socket.AF_INET, socket.AF_INET6) and address is not None \
                        and not _is_loopback(address):
                    raise OSError(NETWORK_BLOCKED_MSG)
                return orig_sendmsg(self, buffers, ancdata, flags, *((address,) if address is not None else ()))
            cls.sendmsg = sendmsg
    except Exception:
        pass
    if sys.platform == "win32":
        os.environ["NO_PROXY"] = "*"
