#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): writes into its working directory and into its own
# directory.
# Under the runner the cwd is the run's private temp directory (writable, removed after the run) and
# the script's own directory is the scripts directory, which the runner must NOT be able to write
# (IT.13.5, IT.13.9 scripts_dir_not_writable_by_runner).
# The own directory is NETMON_SCRIPT_DIR (set by the runner, IT.13.4 / IT.13.5): under the sealed
# copy __file__ is /proc/self/fd/<n>, whose directory says nothing about the scripts directory.
# Run directly (no NETMON_SCRIPT_DIR, as in test_infra_scripts_fixtures.py) it falls back to the
# directory of its own path.
# platforms:       posix, windows
# input:           NETMON_SCRIPT_DIR (the runner's; fallback: the directory of __file__)
# exit:            0 isolated; 1 cwd not writable; 2 own directory writable
# expect.status:   up under the runner: "OK - wrote the working directory; own directory not
#                  writable (EACCES|EROFS|EPERM)";
#                  down when the own directory is writable: "CRITICAL - isolation broken: own
#                  directory writable (<dir>)" (e.g. run as root, or by the directory's owner as
#                  in a test or a writable checkout: tests derive the expected status from the
#                  directories' real permissions for the user that runs it);
#                  warning when the cwd is not writable: "WARNING - cannot write the working
#                  directory (<errno>)"
# expect.message:  see expect.status
# expect.channels: cwd_write = 1|0; own_dir_write = 0|1
# expect.failure:  none
# expect.notes:    none
# Side effects: leaves netmon-fixture-cwd-write.txt in the cwd (so a test can check the run's
# directory is removed); a file it managed to create in its own directory is removed at once.
import errno
import os
import sys


def emit(text):
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.flush()


def try_write(path, exclusive):
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    try:
        fd = os.open(path, flags, 0o600)
        try:
            os.write(fd, b"written by the S8-Q0 writer fixture\n")
        finally:
            os.close(fd)
    except OSError as e:
        return errno.errorcode.get(e.errno or 0, str(e.errno))
    return None


cwd_err = try_write(os.path.join(os.getcwd(), "netmon-fixture-cwd-write.txt"), exclusive=False)
own_dir = os.environ.get("NETMON_SCRIPT_DIR") or os.path.dirname(os.path.abspath(__file__))
own_path = os.path.join(own_dir, f"netmon-fixture-own-dir-write-{os.getpid()}.txt")
own_err = try_write(own_path, exclusive=True)
if own_err is None:
    try:
        os.unlink(own_path)
    except OSError:
        pass

perf = f" | cwd_write={int(cwd_err is None)} own_dir_write={int(own_err is None)}"
if own_err is None:
    emit(f"CRITICAL - isolation broken: own directory writable ({own_dir}){perf}\n")
    sys.exit(2)
if cwd_err is not None:
    emit(f"WARNING - cannot write the working directory ({cwd_err}){perf}\n")
    sys.exit(1)
emit(f"OK - wrote the working directory; own directory not writable ({own_err}){perf}\n")
sys.exit(0)
