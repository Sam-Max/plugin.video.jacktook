"""Arm a Linux parent-death signal before replacing this helper with TorrServer."""
import ctypes
import os
import signal
import sys


def main(expected_parent, argv):
    # Keep this out of subprocess preexec_fn: Kodi is multithreaded.
    libc = ctypes.CDLL(None, use_errno=True)
    pr_set_pdeathsig = 1
    if libc.prctl(pr_set_pdeathsig, signal.SIGTERM, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_PDEATHSIG")
    if os.getppid() != expected_parent:
        return 1
    os.execv(argv[0], argv)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), sys.argv[2:]))
