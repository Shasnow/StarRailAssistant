# Yukki/ssyb：诊断采集以本拓展配置启用，保留独立日志和失败上下文供复核。
"""保存本拓展的原生故障证据，并生成容量受限的本地诊断包。"""
from contextlib import contextmanager
from pathlib import Path
import json
import os
import sys
import threading
import time
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

_FAULT_LOCK = threading.Lock()


def build_support_bundle(data_dir, *, max_files=48, max_bytes=24 * 1024 * 1024):
    """诊断包只收录本拓展的诊断和日志，宿主配置不入包。"""
    root = Path(data_dir).resolve()
    candidates = []
    for folder in ('diagnostics', 'logs'):
        directory = root / folder
        if not directory.is_dir() or not directory.resolve().is_relative_to(root):
            continue
        for path in directory.rglob('*'):
            if (not path.is_file() or path.is_symlink() or
                    not path.resolve().is_relative_to(root) or
                    path.suffix.lower() not in {'.png', '.json', '.jsonl', '.log', '.txt'}):
                continue
            stat = path.stat()
            candidates.append((stat.st_mtime_ns, path, stat.st_size))
    selected, total = [], 0
    for _, path, size in sorted(candidates, key=lambda item: item[0], reverse=True):
        if len(selected) >= max_files:
            break
        if size > max_bytes - total:
            continue
        selected.append(path)
        total += size
    output = root / 'support'
    output.mkdir(parents=True, exist_ok=True)
    destination = output / f'currency-wars-diagnostics-{time.time_ns()}-{uuid4().hex[:8]}.zip'
    with ZipFile(destination, 'x', ZIP_DEFLATED) as archive:
        for path in selected:
            archive.write(path, path.relative_to(root).as_posix())
        archive.writestr('manifest.json', json.dumps(dict(version=1,
            files=[path.relative_to(root).as_posix() for path in selected],
            uncompressed_bytes=total, max_files=max_files, max_bytes=max_bytes,
            includes_original_frames=any(path.suffix.lower()=='.png' for path in selected),
            excludes=['host settings', 'credentials', 'game saves']), ensure_ascii=False, indent=2))
    return destination


class RuntimeDiagnostics:
    def __init__(self, data_dir, logger, run_log=None):
        self.data_dir, self.logger = Path(data_dir), logger
        self.run_log = run_log
        self.events = self.fault_file = self.fault_handler = None
        self.owns_handler = self.has_lease = False
        self.result = None
        self.directory = self.data_dir / 'diagnostics' / 'native'

    def start(self):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            stem = f'{time.time_ns()}-pid-{os.getpid()}-{uuid4().hex[:8]}'
            self.events = (self.directory / (stem + '.jsonl')).open('a', encoding='utf-8', buffering=1)
            dependencies = {name: dict(version=str(getattr(sys.modules[name], '__version__', 'unknown')),
                file=str(getattr(sys.modules[name], '__file__', 'unknown')))
                for name in ('cv2', 'numpy', 'onnxruntime', 'rapidocr') if name in sys.modules}
            self.mark('run_started', python=sys.version[:120], run_log=str(self.run_log or ''),
                dependencies=dependencies)
            self.has_lease = _FAULT_LOCK.acquire(blocking=False)
            if self.has_lease:
                import faulthandler
                self.fault_handler = faulthandler
                if not faulthandler.is_enabled():
                    self.fault_file = (self.directory / (stem + '-fault.log')).open('a', encoding='utf-8')
                    faulthandler.enable(file=self.fault_file, all_threads=True)
                    self.owns_handler = True
                    self.mark('native_fault_handler_enabled')
                else:
                    self.mark('native_fault_handler_owned_by_host')
        except Exception as error:
            self.logger.warning(f'[原生诊断] 部分诊断不可用，保留原运行流程：{type(error).__name__}')

    def mark(self, operation, **details):
        if self.events is None:
            return
        try:
            encoded = json.dumps(dict(time_ns=time.time_ns(), pid=os.getpid(),
                thread_id=threading.get_ident(), operation=operation, **details), ensure_ascii=False)
            if len(encoded) > 4096:
                encoded = json.dumps(dict(time_ns=time.time_ns(), pid=os.getpid(),
                    thread_id=threading.get_ident(), operation=operation,
                    details_truncated=True), ensure_ascii=False)
            self.events.write(encoded + '\n')
            self.events.flush()
        except Exception:
            pass  # 诊断失败不能中断游戏流程。

    def finish(self, result):
        self.result = bool(result)
        self.mark('run_completed' if result else 'run_failed')

    def close(self):
        try:
            if self.owns_handler:
                # Python 会保留文件描述符，应先禁用故障处理器再关闭文件。
                self.fault_handler.disable()
                self.owns_handler = False
            if self.fault_file is not None:
                self.fault_file.close()
        finally:
            if self.has_lease:
                _FAULT_LOCK.release()
                self.has_lease = False
            if self.events is not None:
                self.mark('run_closed', result=self.result)
                self.events.close()
                self.events = None

    def export(self):
        try:
            path = build_support_bundle(self.data_dir)
            self.logger.warning(f'[诊断打包] 已保存截图、操作记录和扩展日志：{path}')
            return path
        except Exception as error:
            self.logger.warning(f'[诊断打包] 未完成，可手动运行 Collect-Diagnostics.ps1：{type(error).__name__}')
            return None


@contextmanager
def runtime_diagnostics(data_dir, logger, run_log=None, *, enabled=False):
    if not enabled:
        # 关闭诊断时，跳过目录、文件、进程级故障处理器和失败压缩包的创建。
        yield None
        return
    diagnostics = RuntimeDiagnostics(data_dir, logger, run_log)
    diagnostics.start()
    try:
        yield diagnostics
    except BaseException as error:
        stopped = isinstance(error, (InterruptedError, KeyboardInterrupt)) or type(error).__name__ == 'ThreadStoppedError'
        diagnostics.mark('run_stopped' if stopped else 'run_exception', error=type(error).__name__)
        diagnostics.result = None if stopped else False
        raise
    finally:
        try:
            diagnostics.close()
        except Exception as error:
            logger.warning(f'[原生诊断] 释放未完成：{type(error).__name__}')
        if diagnostics.result is False:
            diagnostics.export()
