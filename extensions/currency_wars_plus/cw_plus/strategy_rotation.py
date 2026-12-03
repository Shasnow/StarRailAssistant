# Yukki/ssyb：轮换签名绑定攻略内容和配置，恢复半局时继续使用原攻略。
"""只在确认整局完成后保存轮换进度，不读写游戏界面。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import uuid


def strategy_digest(path):
    raw = Path(path).read_bytes()
    if len(raw) > 1024 * 1024:
        raise ValueError('轮换攻略文件过大')
    data = json.loads(raw.decode('utf-8-sig'))
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()


def parse_rotation_list(value, resolve):
    """按分号或换行分隔，路径中的空格和逗号保留。"""
    entries = [part.strip() for part in re.split(r'[;；\r\n]+', value) if part.strip()]
    if not entries or len(entries) > 100:
        raise ValueError('开启攻略轮换时请填写 1 至 100 份攻略，以分号或换行分隔')
    paths = tuple(resolve(entry) for entry in entries)
    for path in paths:
        if not path.is_file():
            raise ValueError(f'轮换攻略不存在：{path}')
    return paths


def _previous_install_paths(paths, previous_name='StarRailAssistant_Official_v2.25.1_20261112'):
    # 在列出的宿主升级之间兼容既有签名。只有内置攻略随宿主移动，外部文件保留其原始路径身份。
    bundled = Path(__file__).resolve().parent / 'strategies'
    host = bundled.parents[3]
    if host.name not in {'StarRailAssistant_Official_v2.25.5_20261117',
                         'StarRailAssistant_Official_v2.25.6_20261117',
                         'StarRailAssistant_Official_v2.27.0_20261124'}:
        return paths
    previous = host.with_name(previous_name)
    return tuple(previous / path.relative_to(host) if path.is_relative_to(bundled) else path
                 for path in paths)


class StrategyRotation:
    def __init__(self, paths, state_path, *, username, condition=0, repeat=True,
                 batch=1, checkpoint=None):
        self.paths = tuple(Path(p).resolve() for p in paths)
        self.fingerprints = tuple(strategy_digest(p) for p in self.paths)
        if not self.paths or condition not in (0, 1) or type(repeat) is not bool or batch < 1:
            raise ValueError('轮换选项无效')
        self.condition, self.repeat = condition, repeat
        self.path = Path(state_path)
        def signature_for(paths):
            signature = json.dumps([str(p) for p in paths] + list(self.fingerprints)
                + [username, condition, repeat, batch], ensure_ascii=False)
            return hashlib.sha256(signature.encode('utf-8')).hexdigest()

        self.signature = signature_for(_previous_install_paths(self.paths))
        saved = self._read()
        compatible_signatures = {
            signature_for(self.paths),
            signature_for(_previous_install_paths(
                self.paths, 'StarRailAssistant_Official_v2.25.5_20261117')),
            signature_for(_previous_install_paths(
                self.paths, 'StarRailAssistant_Official_v2.25.6_20261117')),
        }
        if saved is not None and saved['signature'] in compatible_signatures:
            self.signature = saved['signature']
        if saved is not None and saved['signature'] == self.signature and saved['index'] >= len(self.paths):
            raise ValueError('轮换进度超出攻略列表')
        unfinished = checkpoint is not None and not checkpoint.finalized
        if saved is not None and saved['signature'] != self.signature:
            if unfinished:
                raise ValueError('原对局尚未结算，开拓者名称、轮换攻略内容/顺序、批次或轮换选项与旧存档不一致；'
                    '请恢复原配置后继续。若已决定放弃旧续跑，请确认游戏中旧对局的处置后使用“重置续跑统计”')
            saved = None
        self.state = saved or dict(version=1, signature=self.signature, index=0,
            active_run=None, last_completed=None, exhausted=False)
        active = self.state['active_run']
        if active is not None:
            if (checkpoint is not None and not checkpoint.finalized
                    and getattr(checkpoint, 'previous_run_id', None) == active):
                # SessionStore 可能为归属不确定的会话重新分配 ID。此时仍属恢复，应保留原攻略和轮换进度。
                self.bind(checkpoint)
            elif checkpoint is None or checkpoint.run_id != active:
                raise ValueError('轮换进度与对局存档不一致，请保留文件并检查原运行记录')
            if checkpoint.finalized:
                self.complete(checkpoint)
        if unfinished and (self.exhausted or
                checkpoint.strategy_fingerprint != self.fingerprints[self.state['index']]):
            raise ValueError('未完成对局的攻略与轮换进度不一致，禁止中途更换攻略')

    def _read(self):
        if not self.path.exists():
            return None
        if self.path.stat().st_size > 8192:
            raise ValueError('轮换进度文件过大')
        value = json.loads(self.path.read_text(encoding='utf-8'))
        keys = {'version', 'signature', 'index', 'active_run', 'last_completed', 'exhausted'}
        if (not isinstance(value, dict) or set(value) != keys or value['version'] != 1
                or not isinstance(value['signature'], str)
                or re.fullmatch('[0-9a-f]{64}', value['signature']) is None
                or type(value['index']) is not int or value['index'] < 0
                or type(value['exhausted']) is not bool):
            raise ValueError('轮换进度文件无效，禁止自动重置')
        for key in ('active_run', 'last_completed'):
            if value[key] is not None:
                if not isinstance(value[key], str) or str(uuid.UUID(value[key])) != value[key]:
                    raise ValueError('轮换对局标识无效')
        return value

    def _save(self, state):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        name = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                    dir=self.path.parent, prefix='.rotation-', suffix='.tmp', delete=False) as stream:
                name = stream.name
                json.dump(state, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            self.state = state
        finally:
            if name is not None and os.path.exists(name):
                os.unlink(name)

    @property
    def exhausted(self):
        return self.state['exhausted']

    @property
    def current_path(self):
        return self.paths[self.state['index']]

    def prepare(self, engine):
        """在 start_game 前调用，导航和恢复重试不触发此逻辑。"""
        if self.exhausted:
            return False
        if strategy_digest(self.current_path) != self.fingerprints[self.state['index']]:
            raise ValueError(f'轮换攻略运行期间发生变化，请停止后重新检查：{self.current_path}')
        if (getattr(engine, '_strategy_path', None) != self.current_path
                or engine._strategy_fingerprint != self.fingerprints[self.state['index']]):
            engine.load_strategy(str(self.current_path))
        return True

    def ensure_new_game_allowed(self):
        if self.state['active_run'] is not None:
            raise ValueError('上一轮换对局尚未确认结算，已停止新开局以保留续跑记录；'
                '请继续原对局，或确认游戏已结束后使用“重置续跑统计”')

    def bind(self, checkpoint):
        if checkpoint.finalized or checkpoint.strategy_fingerprint != self.fingerprints[self.state['index']]:
            raise ValueError('不能将轮换绑定到已结束或攻略不一致的对局')
        if (self.state['active_run'] not in (None, checkpoint.run_id)
                and getattr(checkpoint, 'previous_run_id', None) != self.state['active_run']):
            raise ValueError('上一轮换对局尚未完成，禁止推进')
        if self.state['active_run'] != checkpoint.run_id:
            self._save({**self.state, 'active_run': checkpoint.run_id})

    def complete(self, checkpoint):
        if checkpoint.run_id == self.state['last_completed']:
            return False
        if (not checkpoint.finalized or checkpoint.terminal_navigation_step != 'complete'
                or checkpoint.execution_status != 'completed'):
            raise ValueError('只有结算完毕并返回主菜单后才能推进攻略轮换')
        if (checkpoint.run_id != self.state['active_run']
                or checkpoint.strategy_fingerprint != self.fingerprints[self.state['index']]):
            raise ValueError('结算对局与当前轮换攻略不一致')
        state = {**self.state, 'active_run': None, 'last_completed': checkpoint.run_id}
        if self.condition == 0 or checkpoint.terminal_outcome == 'won':
            if state['index'] + 1 < len(self.paths):
                state['index'] += 1
            elif self.repeat:
                state['index'] = 0
            else:
                state['exhausted'] = True
        self._save(state)
        return True
