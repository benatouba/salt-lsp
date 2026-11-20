"""Small byte-bounded disk boundary for static source and tool selection."""

import os
import stat


def read_regular_bytes(path, limit):
    """Validate the opened regular file and bound bytes, even after a path swap.

    Nonblocking open prevents a regular-file-to-FIFO swap from hanging a
    request. Raises OSError for special files and ValueError for oversize.
    """
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("Expected a regular file")
        if metadata.st_size > limit:
            raise ValueError("File exceeds byte budget")
        data = bytearray()
        while len(data) <= limit:
            chunk = os.read(descriptor, min(65536, limit + 1 - len(data)))
            if not chunk:
                return bytes(data)
            data.extend(chunk)
        raise ValueError("File exceeds byte budget")
    finally:
        os.close(descriptor)
