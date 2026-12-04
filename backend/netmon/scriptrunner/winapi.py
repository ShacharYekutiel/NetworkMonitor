"""[infra-S8] S8-02/03: the Windows API through `ctypes` (architecture § IT.13.3–13.5, S8-D1 (6)).

The structures use fixed-width types so their x64 layouts can be checked on any 64-bit platform
(`tests/test_scriptrunner_windows.py`); the DLLs are loaded only on Windows, on first use.
Behaviour (Job Object tree kill, no breakaway, pipe DACL, client SID) is tested by the Windows CI
job S8-D6; the layouts are those of S8-D1 (`b5f1cd3`).
"""

from __future__ import annotations

import ctypes
import sys
from functools import cache
from typing import Any

WINDOWS = sys.platform == "win32"
H = ctypes.c_void_p

# --- constants (winnt.h, winbase.h, processthreadsapi.h, accctrl.h) ----------------------------
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
GENERIC_ALL = 0x10000000
FILE_SHARE_READ = 0x00000001
OPEN_EXISTING = 3
CREATE_NEW = 1
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

JobObjectBasicAccountingInformation = 1
JobObjectExtendedLimitInformation = 9
JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002
JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

CREATE_SUSPENDED = 0x00000004
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_NO_WINDOW = 0x08000000
STARTF_USESTDHANDLES = 0x00000100
HANDLE_FLAG_INHERIT = 0x00000001
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102
INFINITE = 0xFFFFFFFF
STILL_ACTIVE = 259

PIPE_ACCESS_DUPLEX = 0x00000003
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
PIPE_TYPE_BYTE = 0x0
PIPE_READMODE_BYTE = 0x0
PIPE_WAIT = 0x0
PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
PIPE_UNLIMITED_INSTANCES = 255
ERROR_PIPE_CONNECTED = 535
ERROR_BROKEN_PIPE = 109

PROCESS_QUERY_LIMITED_INFORMATION = 0x00001000
TOKEN_QUERY = 0x0008
TokenUser = 1
SE_FILE_OBJECT = 1
OWNER_SECURITY_INFORMATION = 0x1
DACL_SECURITY_INFORMATION = 0x4
AclSizeInformation = 2
ACCESS_ALLOWED_ACE_TYPE = 0
INHERIT_ONLY_ACE = 0x08
SDDL_REVISION_1 = 1

# rights that let a SID change a file or folder (IT.13.4 owner check)
WRITE_RIGHTS = (
    0x00000002  # FILE_WRITE_DATA / FILE_ADD_FILE
    | 0x00000004  # FILE_APPEND_DATA / FILE_ADD_SUBDIRECTORY
    | 0x00000010  # FILE_WRITE_EA
    | 0x00000040  # FILE_DELETE_CHILD
    | 0x00000100  # FILE_WRITE_ATTRIBUTES
    | 0x00010000  # DELETE
    | 0x00040000  # WRITE_DAC
    | 0x00080000  # WRITE_OWNER
    | GENERIC_WRITE
    | GENERIC_ALL
)
SID_SYSTEM = "S-1-5-18"
SID_LOCAL_SERVICE = "S-1-5-19"
SID_NETWORK_SERVICE = "S-1-5-20"
SID_ADMINISTRATORS = "S-1-5-32-544"
SID_TRUSTED_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
ADMIN_SIDS = frozenset({SID_SYSTEM, SID_ADMINISTRATORS, SID_TRUSTED_INSTALLER})


# --- structures --------------------------------------------------------------------------------


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class IO_COUNTERS(ctypes.Structure):  # noqa: N801
    _fields_ = [
        (n, ctypes.c_uint64)
        for n in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", ctypes.c_uint32),
        ("TotalProcesses", ctypes.c_uint32),
        ("ActiveProcesses", ctypes.c_uint32),
        ("TotalTerminatedProcesses", ctypes.c_uint32),
    ]


class STARTUPINFOW(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("lpReserved", ctypes.c_wchar_p),
        ("lpDesktop", ctypes.c_wchar_p),
        ("lpTitle", ctypes.c_wchar_p),
        ("dwX", ctypes.c_uint32),
        ("dwY", ctypes.c_uint32),
        ("dwXSize", ctypes.c_uint32),
        ("dwYSize", ctypes.c_uint32),
        ("dwXCountChars", ctypes.c_uint32),
        ("dwYCountChars", ctypes.c_uint32),
        ("dwFillAttribute", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("wShowWindow", ctypes.c_uint16),
        ("cbReserved2", ctypes.c_uint16),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", ctypes.c_void_p),
        ("hStdOutput", ctypes.c_void_p),
        ("hStdError", ctypes.c_void_p),
    ]


class PROCESS_INFORMATION(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("hProcess", ctypes.c_void_p),
        ("hThread", ctypes.c_void_p),
        ("dwProcessId", ctypes.c_uint32),
        ("dwThreadId", ctypes.c_uint32),
    ]


class SECURITY_ATTRIBUTES(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("nLength", ctypes.c_uint32),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", ctypes.c_int32),
    ]


class ACL_SIZE_INFORMATION(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("AceCount", ctypes.c_uint32),
        ("AclBytesInUse", ctypes.c_uint32),
        ("AclBytesFree", ctypes.c_uint32),
    ]


class ACE_HEADER(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("AceType", ctypes.c_uint8),
        ("AceFlags", ctypes.c_uint8),
        ("AceSize", ctypes.c_uint16),
    ]


class ACCESS_ALLOWED_ACE(ctypes.Structure):  # noqa: N801
    _fields_ = [("Header", ACE_HEADER), ("Mask", ctypes.c_uint32), ("SidStart", ctypes.c_uint32)]


class SID_AND_ATTRIBUTES(ctypes.Structure):  # noqa: N801
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", ctypes.c_uint32)]


# --- DLLs --------------------------------------------------------------------------------------


@cache
def kernel32() -> Any:
    k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    u32, i32, wstr = ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p
    sig = {
        "CreateJobObjectW": ([H, wstr], H),
        "SetInformationJobObject": ([H, i32, H, u32], i32),
        "QueryInformationJobObject": ([H, i32, H, u32, H], i32),
        "AssignProcessToJobObject": ([H, H], i32),
        "TerminateJobObject": ([H, u32], i32),
        "CreateProcessW": (
            [
                wstr,
                wstr,
                H,
                H,
                i32,
                u32,
                H,
                wstr,
                ctypes.POINTER(STARTUPINFOW),
                ctypes.POINTER(PROCESS_INFORMATION),
            ],
            i32,
        ),  # fmt: skip
        "ResumeThread": ([H], u32),
        "WaitForSingleObject": ([H, u32], u32),
        "GetExitCodeProcess": ([H, ctypes.POINTER(u32)], i32),
        "TerminateProcess": ([H, u32], i32),
        "CloseHandle": ([H], i32),
        "CreateFileW": ([wstr, u32, u32, H, u32, u32, H], H),
        "ReadFile": ([H, H, u32, ctypes.POINTER(u32), H], i32),
        "WriteFile": ([H, H, u32, ctypes.POINTER(u32), H], i32),
        "GetFileSizeEx": ([H, ctypes.POINTER(ctypes.c_int64)], i32),
        "SetFilePointerEx": ([H, ctypes.c_int64, H, u32], i32),
        "CreatePipe": ([ctypes.POINTER(H), ctypes.POINTER(H), H, u32], i32),
        "SetHandleInformation": ([H, u32, u32], i32),
        "CreateNamedPipeW": ([wstr, u32, u32, u32, u32, u32, u32, H], H),
        "ConnectNamedPipe": ([H, H], i32),
        "DisconnectNamedPipe": ([H], i32),
        "FlushFileBuffers": ([H], i32),
        "GetNamedPipeClientProcessId": ([H, ctypes.POINTER(u32)], i32),
        "OpenProcess": ([u32, i32, u32], H),
        "GetCurrentProcess": ([], H),
        "LocalFree": ([H], H),
    }
    for name, (args, res) in sig.items():
        fn = getattr(k, name)
        fn.argtypes = args
        fn.restype = res
    return k


@cache
def advapi32() -> Any:
    a = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    u32, i32, wstr = ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p
    sig = {
        "OpenProcessToken": ([H, u32, ctypes.POINTER(H)], i32),
        "GetTokenInformation": ([H, i32, H, u32, ctypes.POINTER(u32)], i32),
        "ConvertSidToStringSidW": ([H, ctypes.POINTER(wstr)], i32),
        "ConvertStringSecurityDescriptorToSecurityDescriptorW": (
            [wstr, u32, ctypes.POINTER(H), ctypes.POINTER(u32)],
            i32,
        ),
        "GetNamedSecurityInfoW": (
            [
                wstr,
                i32,
                u32,
                ctypes.POINTER(H),
                ctypes.POINTER(H),
                ctypes.POINTER(H),
                ctypes.POINTER(H),
                ctypes.POINTER(H),
            ],
            u32,
        ),  # fmt: skip
        "GetAclInformation": ([H, H, u32, i32], i32),
        "GetAce": ([H, u32, ctypes.POINTER(H)], i32),
        "CheckTokenMembership": ([H, H, ctypes.POINTER(i32)], i32),
        "ConvertStringSidToSidW": ([wstr, ctypes.POINTER(H)], i32),
    }
    for name, (args, res) in sig.items():
        fn = getattr(a, name)
        fn.argtypes = args
        fn.restype = res
    return a


def check(ok: object) -> None:
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]


def sid_string(psid: int | None) -> str:
    out = ctypes.c_wchar_p()
    check(advapi32().ConvertSidToStringSidW(psid, ctypes.byref(out)))
    try:
        return str(out.value)
    finally:
        kernel32().LocalFree(ctypes.cast(out, H))


def token_sid(hprocess: int | None) -> str:
    """The user SID of a process's token."""
    a = advapi32()
    tok = H()
    check(a.OpenProcessToken(hprocess, TOKEN_QUERY, ctypes.byref(tok)))
    try:
        need = ctypes.c_uint32()
        a.GetTokenInformation(tok, TokenUser, None, 0, ctypes.byref(need))
        buf = ctypes.create_string_buffer(need.value)
        check(a.GetTokenInformation(tok, TokenUser, buf, need, ctypes.byref(need)))
        sa = SID_AND_ATTRIBUTES.from_buffer(buf)
        return sid_string(sa.Sid)
    finally:
        kernel32().CloseHandle(tok)


def current_sid() -> str:
    return token_sid(kernel32().GetCurrentProcess())


def is_admin() -> bool:
    a = advapi32()
    psid = H()
    check(a.ConvertStringSidToSidW(SID_ADMINISTRATORS, ctypes.byref(psid)))
    try:
        member = ctypes.c_int()
        check(a.CheckTokenMembership(None, psid, ctypes.byref(member)))
        return bool(member.value)
    finally:
        kernel32().LocalFree(psid)


def writers(path: str) -> tuple[str | None, set[str]]:
    """(owner SID, SIDs with an effective allow ACE holding any write right) of a file or
    folder (IT.13.4). Inherit-only ACEs do not apply to the object itself and are skipped."""
    a = advapi32()
    owner, dacl, sd = H(), H(), H()
    rc = a.GetNamedSecurityInfoW(
        path, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
        ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(sd),
    )  # fmt: skip
    if rc != 0:
        raise ctypes.WinError(rc)  # type: ignore[attr-defined]
    try:
        own = sid_string(owner.value) if owner.value else None
        out: set[str] = set()
        if not dacl.value:  # a NULL DACL grants everyone everything
            return own, {"S-1-1-0"}
        info = ACL_SIZE_INFORMATION()
        check(
            a.GetAclInformation(dacl, ctypes.byref(info), ctypes.sizeof(info), AclSizeInformation)
        )
        for i in range(info.AceCount):
            pace = H()
            check(a.GetAce(dacl, i, ctypes.byref(pace)))
            ace = ACCESS_ALLOWED_ACE.from_address(pace.value)
            if ace.Header.AceType != ACCESS_ALLOWED_ACE_TYPE:
                continue
            if ace.Header.AceFlags & INHERIT_ONLY_ACE or not ace.Mask & WRITE_RIGHTS:
                continue
            out.add(sid_string(pace.value + ACCESS_ALLOWED_ACE.SidStart.offset))
        return own, out
    finally:
        kernel32().LocalFree(sd)
