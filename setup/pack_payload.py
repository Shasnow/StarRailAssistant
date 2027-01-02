"""将发布 ZIP 与卸载器打包为单个 BCJ + LZMA2 固实流，供安装器顺序解压。"""
import json
import lzma
import shutil
import stat
import sys
from pathlib import Path
from zipfile import ZipFile


def pack(archive: Path, uninstall: Path, target: Path) -> None:
    with ZipFile(archive) as source, uninstall.open("rb") as exe:
        items = [i for i in source.infolist() if not i.is_dir()]
        items.sort(key=lambda i: (Path(i.filename).suffix.lower(), i.filename))
        if any(stat.S_ISLNK(i.external_attr >> 16) for i in items):
            raise ValueError("安装包不能含有符号链接")
        index = [(i.filename, i.file_size) for i in items]
        index.append(("SRA-uninstall.exe", uninstall.stat().st_size))
        header = json.dumps(index, separators=(",", ":")).encode()
        filters = [
            {"id": lzma.FILTER_X86},
            {"id": lzma.FILTER_LZMA2, "preset": 9},
        ]
        with lzma.open(target, "xb", filters=filters) as stream:
            stream.write(len(header).to_bytes(4, "little"))
            stream.write(header)
            for item in items:
                with source.open(item) as file:
                    shutil.copyfileobj(file, stream, 256 * 1024)
            shutil.copyfileobj(exe, stream)


if __name__ == "__main__":
    pack(*(Path(arg) for arg in sys.argv[1:]))
