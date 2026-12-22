"""Notice workspace writes while a model is waiting for its tools, without reading the files."""
import os
import stat
import time


# Bound the work on a watchdog tick, even if a tool is creating a very large tree.
_MAX_ENTRIES = 25_000
_MAX_DEPTH = 32
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK


class WorkspaceProgress:
    """Create before submission. Poll during quiet spells for the last observed change, in Unix seconds."""

    def __init__(self, workspace):
        self.workspace = workspace
        self.started_ns = time.time_ns()
        self.latest_ns = 0

    def __call__(self):
        remaining = _MAX_ENTRIES
        now = time.time_ns()

        def scan(path, parent=None, depth=0):
            nonlocal remaining
            # Every lookup is relative to an open directory. A concurrent rename to a symlink
            # must never lead the worker into a different tree or block it on a pipe.
            fd = os.open(path, _DIR_FLAGS, dir_fd=parent)
            try:
                with os.scandir(fd) as entries:
                    for entry in entries:
                        if remaining <= 0:
                            break
                        remaining -= 1
                        try:
                            info = entry.stat(follow_symlinks=False)
                            if stat.S_ISDIR(info.st_mode) and depth < _MAX_DEPTH:
                                scan(entry.name, fd, depth + 1)
                            elif stat.S_ISREG(info.st_mode) and self.started_ns < info.st_ctime_ns <= now:
                                # The kernel records inode changes even for in-place writes or
                                # copies with preserved dates. A file's mtime can be in the future.
                                self.latest_ns = max(self.latest_ns, info.st_ctime_ns)
                        except OSError:
                            continue  # a tool moved, deleted or locked the entry
            finally:
                os.close(fd)

        try:
            scan(self.workspace)
        except OSError:
            pass  # the workspace itself can also disappear
        return self.latest_ns / 1e9
