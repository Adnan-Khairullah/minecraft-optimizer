"""Makes dist/Minecraft Optimizer (the program) and dist/Minecraft Optimizer.zip (to send).

Needs nothing but this Python and the C# compiler that is part of Windows.
Only the files named here go in, so backups and other private files can't slip into the zip.
"""
import os
import py_compile
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "Minecraft Optimizer"
OUT = HERE / "dist" / NAME
PY = Path(sys.base_prefix)
TAG = f"python{sys.version_info[0]}{sys.version_info[1]}"
DLLS = ["_ctypes.pyd", "_socket.pyd", "_ssl.pyd", "_hashlib.pyd", "_bz2.pyd", "_lzma.pyd", "_queue.pyd", "select.pyd", "unicodedata.pyd",
        "libcrypto-*.dll", "libssl-*.dll", "libffi-*.dll"]
SKIP = {"test", "tests", "idlelib", "tkinter", "turtledemo", "lib2to3", "ensurepip", "distutils", "site-packages", "venv", "pydoc_data", "msilib", "__pycache__"}


def icon(path):
    """The diamond ore from the page, as a 256 pixel picture in an .ico file."""
    ore = {(1, 1), (2, 1), (1, 2), (5, 1), (6, 1), (5, 2), (6, 2), (3, 4), (4, 4), (3, 5), (6, 5), (1, 6), (2, 6)}
    rows = []
    for y in range(8):
        row = b"\0"
        for x in range(8):
            shade = (x * 7 + y * 13 + x * y * 5) % 4 * 6
            pixel = (85 + shade * 4, 230, 226, 255) if (x, y) in ore else (52 + shade, 55 + shade, 68 + shade, 255)
            row += bytes(pixel) * 32
        rows += [row] * 32

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 256, 256, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")
    path.write_bytes(struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 22) + png)


def runtime(folder):
    """A private Python: the same layout as python.org's embeddable package."""
    folder.mkdir()
    for f in ("pythonw.exe", "python3.dll", TAG + ".dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        shutil.copy2(PY / f, folder)
    for pattern in DLLS:
        for f in (PY / "DLLs").glob(pattern):
            shutil.copy2(f, folder)
    # this file makes Python ignore any other Python, its packages and its settings on the PC
    (folder / f"{TAG}._pth").write_text(f"{TAG}.zip\n.\n..\\app\n")
    with zipfile.ZipFile(folder / f"{TAG}.zip", "w", zipfile.ZIP_DEFLATED) as z, tempfile.TemporaryDirectory() as tmp:
        for f in sorted((PY / "Lib").rglob("*.py")):
            rel = f.relative_to(PY / "Lib")
            if SKIP.isdisjoint(rel.parts):
                pyc = py_compile.compile(str(f), str(Path(tmp) / "x.pyc"), dfile=str(rel), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
                z.write(pyc, str(rel.with_suffix(".pyc")))


def main():
    subprocess.run([sys.executable, "-B", "-m", "unittest", "-q"], cwd=HERE, check=True, stderr=subprocess.DEVNULL)
    shutil.rmtree(HERE / "dist", ignore_errors=True)
    (OUT / "app").mkdir(parents=True)
    for f in ("app.py", "optimizer.py", "lab.py", "index.html", "framelog.jar"):
        shutil.copy2(HERE / f, OUT / "app")
    shutil.copy2(HERE / "Read me first.txt", OUT)
    shutil.copy2(HERE / "LICENSE", OUT / "LICENSE.txt")
    runtime(OUT / "runtime")
    with tempfile.TemporaryDirectory() as tmp:
        icon(Path(tmp) / "ore.ico")
        csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        subprocess.run([str(csc), "/nologo", "/target:winexe", "/optimize", "/reference:System.Windows.Forms.dll", f"/win32icon:{Path(tmp) / 'ore.ico'}",
                        f"/out:{OUT / (NAME + '.exe')}", str(HERE / "launcher.cs")], check=True)
    package = shutil.make_archive(str(OUT), "zip", OUT.parent, NAME)
    print(f"{package}  {os.path.getsize(package) / 2**20:.1f} MB")


if __name__ == "__main__":
    main()
