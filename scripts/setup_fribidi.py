"""Install the verified MSYS2 FriBidi runtime for Windows x64 Pillow wheels."""

import hashlib
import io
import sys
import tarfile
from pathlib import Path
from urllib.request import urlopen

URL = "https://repo.msys2.org/mingw/mingw64/mingw-w64-x86_64-fribidi-1.0.18-1-any.pkg.tar.zst"
SHA256 = "0855a60a2060e2d07d71531839fcd05ef75043c93b8feeede2087533c5bc9b64"


def install():
    import zstandard

    if sys.prefix == sys.base_prefix:
        raise RuntimeError("Run with the project virtual environment")
    dest = Path(sys.prefix) / "Scripts" / "libfribidi-0.dll"
    if dest.exists():
        return
    with urlopen(URL, timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise RuntimeError("FriBidi archive checksum mismatch")
    with zstandard.ZstdDecompressor().stream_reader(io.BytesIO(data)) as archive:
        with tarfile.open(fileobj=archive, mode="r|") as files:
            for member in files:
                if member.name == "mingw64/bin/libfribidi-0.dll" and member.isfile():
                    dest.write_bytes(files.extractfile(member).read())
                    return
    raise RuntimeError("Missing FriBidi runtime")


if __name__ == "__main__" and sys.platform == "win32":
    install()
