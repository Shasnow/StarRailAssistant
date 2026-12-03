# Yukki/ssyb：采集候选进入人工审核后才可导出为新特征样本，保留原帧与裁图的对应关系。
"""管理 S2 头像采集、证据审核和导出。"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from threading import Lock
from time import time
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from PIL import Image

if __package__:
    from .characters import normalize_character_name
    from .feature_bank_demo import REFERENCE_SIZE, _star_shape, reference_boxes
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from characters import normalize_character_name
    from feature_bank_demo import REFERENCE_SIZE, _star_shape, reference_boxes


ZONES = ("shop", "in_hand", "on_field", "off_field")
# 这些角色在对应赛季可通过普通商店以外的途径获得。
NON_REGULAR_SHOP_ROLES = {"s2-4.7-1": frozenset({"帕姆王"})}
HERE = Path(__file__).resolve().parent
CATALOG = HERE / "season_47_catalog.json"
BANK_MANIFEST = HERE / "feature_demo_assets/manifest.json"
DEFAULT_POLICY = HERE / "collection_policy.json"
POLICY_INT_LIMITS = {
    "min_collection_refresh_level": 20,
    "max_collection_purchases_per_preparation": 5,
    "max_collection_refreshes_per_preparation": 5,
    "purchase_reserve_gold": 999,
    "min_confirmed_frontline": 4,
    "min_protected_fielded": 16,
    "max_collection_moves_per_preparation": 20,
    "max_evidence_per_cell": 10,
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS images (
    sha TEXT PRIMARY KEY, png BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    cell_key TEXT NOT NULL,
    zone TEXT NOT NULL,
    run_id TEXT NOT NULL,
    captured REAL NOT NULL,
    source TEXT NOT NULL,
    slot INTEGER NOT NULL,
    box TEXT NOT NULL,
    crop_sha TEXT NOT NULL REFERENCES images(sha),
    frame_sha TEXT NOT NULL REFERENCES images(sha),
    stars INTEGER,
    price INTEGER,
    evidence TEXT NOT NULL,
    positions TEXT NOT NULL,
    proof TEXT NOT NULL,
    rejection_id INTEGER REFERENCES reviews(id),
    UNIQUE (frame_sha, zone, slot, cell_key)
);
CREATE INDEX IF NOT EXISTS observations_cell ON observations(cell_key, zone, run_id);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY,
    reviewed REAL NOT NULL,
    observation INTEGER NOT NULL REFERENCES observations(id),
    decision TEXT NOT NULL CHECK (decision IN ('accept', 'reject')),
    reviewer TEXT NOT NULL,
    note TEXT NOT NULL,
    independent TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accepted (
    name TEXT NOT NULL,
    zone TEXT NOT NULL,
    review_id INTEGER NOT NULL REFERENCES reviews(id),
    was_new_role INTEGER NOT NULL,
    PRIMARY KEY (name, zone)
);
CREATE TABLE IF NOT EXISTS run_windows (
    token TEXT PRIMARY KEY, run_id TEXT NOT NULL,
    started REAL NOT NULL, last_seen REAL NOT NULL
);
"""


def _json(value, *, pretty=False):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2 if pretty else None)


def _utc(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


@contextmanager
def _publication_directory(parent, prefix=".collection-"):
    # Windows 的硬链接和重命名会保留暂存对象的访问控制权限，普通目录则继承目标目录的权限。
    directory = parent / (prefix + uuid4().hex[:16])
    directory.mkdir()
    try:
        yield directory
    finally:
        if directory.is_dir():
            for artifact in directory.iterdir():
                artifact.unlink()
            directory.rmdir()


def _publish_file(target, contents):
    """完整文件只发布一次，两个进程同时启动时也遵循这一规则。"""
    with _publication_directory(target.parent) as directory:
        staged = directory / "payload"
        with staged.open("wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(staged, target)


def _image_bytes(image):
    stream = BytesIO()
    image.save(stream, format="PNG", compress_level=1)
    return stream.getvalue()


def _pixels_sha(image):
    return sha256(f"{image.width}x{image.height}:".encode("ascii") + image.tobytes()).hexdigest()


def _scaled(box, size):
    return tuple(round(coord * actual / base) for coord, actual, base in
                 zip(box, size * 2, REFERENCE_SIZE * 2))


def _valid_image(path):
    try:
        with Image.open(path) as image:
            return image.format == "PNG" and _textured(image.convert("RGB"))
    except (OSError, ValueError):
        return False


def _textured(image):
    return any(upper - lower >= 12 for lower, upper in image.getextrema())


def _clean_text(value, label, *, maximum=500):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or not value.isprintable():
        raise ValueError(f"{label}必须为 1–{maximum} 个可见字符")
    return value.strip()


class CollectionPlan:
    def __init__(self, directory, *, catalog_path=None, bank_manifest=None, policy_path=None):
        self.directory = Path(directory)
        self.policy_path = Path(policy_path) if policy_path is not None else self.directory / DEFAULT_POLICY.name
        if policy_path is None and not self.policy_path.is_file():
            self.directory.mkdir(parents=True, exist_ok=True)
            try:
                _publish_file(self.policy_path, DEFAULT_POLICY.read_bytes())
            except FileExistsError:
                pass
        catalog_bytes = Path(catalog_path or CATALOG).read_bytes()
        catalog = json.loads(catalog_bytes)
        self.season = str(catalog["season_id"])
        self.version = str(catalog["game_version"])
        self.sub_season = str(catalog["sub_season_id"])
        scope = f"s{self.season}-{self.version}-{self.sub_season}"
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", scope):
            raise ValueError("角色目录赛季或版本无效")
        self.catalog_sha = sha256(catalog_bytes).hexdigest()
        self.scope = scope
        self.database = self.directory / f"{scope}.sqlite3"
        self.non_regular_shop = NON_REGULAR_SHOP_ROLES.get(scope, frozenset())
        self.roles = {role["name"]: role for role in catalog["roles"]
                      if role["purchasable"] and not role["hidden"] and role["name"] not in self.non_regular_shop}
        self._names = {normalize_character_name(name): name for name in self.roles}
        self.reload_policy()
        self.legal = {}
        for name, role in self.roles.items():
            position = role["position"]
            legal = {"shop", "in_hand", *{
                "Front": ("on_field",), "Back": ("off_field",),
                "Common": ("on_field", "off_field"),
            }[position]}
            self.legal[name] = frozenset(legal)

        manifest_path = Path(bank_manifest or BANK_MANIFEST)
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        if manifest["schema"] != 1 or str(manifest["season"]) != self.season:
            raise ValueError("特征库版本与角色目录不符")
        if str(manifest.get("game_version", self.version)) != self.version:
            raise ValueError("特征库游戏版本与角色目录不符")
        self.bank_sha = sha256(manifest_bytes).hexdigest()
        self.base = {zone: set() for zone in ZONES}
        self.star_base = {zone: set() for zone in ZONES if zone != "shop"}
        for entry in manifest["examples"]:
            zone, name, file = entry.get("zone"), entry.get("label"), entry.get("file")
            if not isinstance(file, str) or not re.fullmatch(r"[^/\\:]+[.]png", file):
                continue
            path = manifest_path.parent / file
            if entry.get("kind") == "portrait" and zone in self.legal.get(name, ()) and _valid_image(path):
                self.base[zone].add(name)
            if entry.get("kind") == "star" and zone in self.star_base and type(name) is int:
                try:
                    with Image.open(path) as image:
                        if _star_shape(np.asarray(image.convert("RGB")))[0] == name:
                            self.star_base[zone].add(name)
                except (OSError, ValueError):
                    continue
        self._baseline_roles = set().union(*self.base.values())
        self._lock = Lock()
        self._windows = {}
        self._schema_ready = False

    def reload_policy(self):
        policy = json.loads(self.policy_path.read_text(encoding="utf-8-sig"))
        if not isinstance(policy, dict) or policy.get("schema") != 1:
            raise ValueError("采集配置 schema 必须为 1")
        policy.setdefault("max_collection_refreshes_per_preparation", 2)
        policy.setdefault("min_collection_refresh_level", 0)
        for field, maximum in POLICY_INT_LIMITS.items():
            value = policy.get(field)
            lower = 1 if field == "max_evidence_per_cell" else 0
            if type(value) is not int or not lower <= value <= maximum:
                raise ValueError(f"采集配置 {field} 必须为 {lower}–{maximum} 的整数")
        protected = policy.get("protected_roles")
        if (type(policy.get("allow_collection_rotation")) is not bool
                or not isinstance(protected, list)
                or any(not normalize_character_name(name) for name in protected)):
            raise ValueError("采集配置的前后台轮换开关或保护角色列表无效")
        requested = policy.get("priority_roles", [])
        if not isinstance(requested, list):
            raise ValueError("采集配置 priority_roles 必须为按优先顺序排列的角色名列表")
        priority_roles = []
        for value in requested:
            if normalize_character_name(value) in self.non_regular_shop:
                continue  # 旧版保存的采集策略曾明确优先处理帕姆王。
            name = self._name(value)
            if name is None:
                raise ValueError(f"采集配置 priority_roles 中的 {value!r} 不是本赛季可购买角色名")
            if name in priority_roles:
                raise ValueError(f"采集配置 priority_roles 中的角色重复：{name}")
            priority_roles.append(name)
        policy["priority_roles"] = priority_roles
        self.policy = policy
        return policy

    @contextmanager
    def _db(self, *, write=False):
        if not write and not self.database.is_file():
            yield None
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.database, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if not self._schema_ready:
                db.executescript(SCHEMA)
                self._schema_ready = True
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                yield db
        finally:
            db.close()

    def _name(self, name):
        return self._names.get(normalize_character_name(name))

    def _cell_available(self, name, zone, star_only=False, stars=None):
        if zone not in self.legal.get(name, ()):
            return False
        if star_only:
            return zone != "shop" and type(stars) is int and 1 <= stars <= 3 and stars not in self.star_base[zone]
        return name not in self.base[zone]

    def _covered_zones(self, db, name):
        if db is None:
            return set(), set()
        accepted = {row["zone"] for row in db.execute("SELECT zone FROM accepted WHERE name = ?", (name,))}
        pending = {row["zone"] for row in db.execute(
            "SELECT DISTINCT zone FROM observations WHERE cell_key = ? AND rejection_id IS NULL", (name,))}
        return accepted, pending - accepted

    def remaining(self, name):
        """可合法采集且仍缺首份视觉样本的项目。"""
        name = self._name(name)
        with self._db() as db:
            accepted, pending = self._covered_zones(db, name)
        return {zone for zone in self.legal.get(name, ())
                if name not in self.base[zone] and zone not in accepted | pending}

    def rank(self, name):
        """按升序计算采购优先级。只缺商店样本时无需购买。"""
        name = self._name(name)
        with self._db() as db:
            accepted, pending = self._covered_zones(db, name)
        missing = {zone for zone in self.legal.get(name, ())
                   if name not in self.base[zone] and zone not in accepted | pending}
        return (not bool(missing - {"shop"}), name in self._baseline_roles or bool(accepted or pending),
                -len(missing - {"shop"}), -len(missing), self.roles.get(name, {}).get("cost", 0), name or "")

    def _eligible(self, db, cell_key, zone, run_id):
        if db is None:
            return True
        if db.execute("SELECT 1 FROM accepted WHERE name = ? AND zone = ?", (cell_key, zone)).fetchone():
            return False
        rows = db.execute(
            "SELECT run_id FROM observations WHERE cell_key = ? AND zone = ? AND rejection_id IS NULL",
            (cell_key, zone)).fetchall()
        return len(rows) < self.policy["max_evidence_per_cell"] and all(row["run_id"] != run_id for row in rows)

    def eligible(self, name, zone, run_id):
        """待审核项目可在另一场独立对局中补采新样本。"""
        name = self._name(name)
        if not self._cell_available(name, zone) or not isinstance(run_id, str) or not run_id.strip():
            return False
        with self._db() as db:
            return self._eligible(db, name, zone, run_id.strip())

    def has_zone_targets(self, zone, run_id):
        """检查该区域在本次运行可采集的缺项，避免反复连接数据库。"""
        if not isinstance(run_id, str) or not run_id.strip():
            return False
        with self._db() as db:
            return any(self._cell_available(name, zone) and self._eligible(db, name, zone, run_id.strip())
                       for name in self.legal)

    def eligible_star(self, name, zone, stars, run_id):
        """在自然且稳定的棋盘画面中采集缺失区域和星级。"""
        name = self._name(name)
        if (not self._cell_available(name, zone, True, stars)
                or not isinstance(run_id, str) or not run_id.strip()):
            return False
        with self._db() as db:
            return self._eligible(db, f"star:{stars}", zone, run_id.strip())

    def start_run(self, run_id):
        run_id = _clean_text(run_id, "对局标识", maximum=128)
        with self._lock:
            if run_id in self._windows:
                return
            stamp, token = time(), uuid4().hex
            with self._db(write=True) as db:
                db.execute("INSERT INTO run_windows VALUES (?, ?, ?, ?)", (token, run_id, stamp, stamp))
            self._windows[run_id] = token

    def _advance_run(self, run_id, *, finish):
        with self._lock:
            token = self._windows.get(run_id)
            if token is None:
                return
            with self._db(write=True) as db:
                db.execute("UPDATE run_windows SET last_seen = MAX(last_seen, ?) WHERE token = ?", (time(), token))
            if finish:
                del self._windows[run_id]

    def checkpoint_run(self, run_id):
        self._advance_run(run_id, finish=False)

    def finish_run(self, run_id):
        self._advance_run(run_id, finish=True)

    def record_candidate(self, name, zone, image, *, run_id, source, slot, source_box,
                         frame_image, positions=None, evidence=None, stars=None, price=None,
                         proof_images=None, star_only=False):
        """标准化裁图须与对应的完整原帧一并保存，否则放弃本次观测。"""
        name = self._name(name)
        if zone not in self.legal.get(name, ()):
            return "rejected"
        if not self._cell_available(name, zone, star_only, stars):
            return "covered"
        cell_key = f"star:{stars}" if star_only else name
        try:
            run_id = _clean_text(run_id, "对局标识", maximum=128)
            source = _clean_text(source, "原帧来源")
        except ValueError:
            return "rejected"
        if (not isinstance(image, Image.Image) or not isinstance(frame_image, Image.Image)
                or not 450 <= frame_image.height <= 4320 or not 0 < frame_image.width <= 7680
                or abs(frame_image.width / frame_image.height - 16 / 9) > .025
                or type(slot) is not int or not isinstance(source_box, (list, tuple))
                or (stars is not None and (zone == "shop" or type(stars) is not int or not 1 <= stars <= 3))
                or (price is not None and (zone != "shop" or type(price) is not int or not 0 <= price <= 99))
                or (evidence is not None and not isinstance(evidence, dict))):
            return "rejected"
        try:
            positions = tuple((float(x), float(y)) for x, y in positions) if zone == "off_field" else ()
        except (TypeError, ValueError, OverflowError):
            return "rejected"
        boxes = reference_boxes(zone, positions)
        if not 0 <= slot < len(boxes):
            return "rejected"
        bounds = _scaled(boxes[slot]["star" if star_only else "portrait"], frame_image.size)
        if bounds != tuple(source_box):
            return "rejected"
        with self._db() as db:
            if not self._eligible(db, cell_key, zone, run_id):
                return "duplicate"
        crop = image.convert("RGB")
        frame = frame_image.convert("RGB")
        if (crop.size != (bounds[2] - bounds[0], bounds[3] - bounds[1])
                or not _textured(crop) or crop.tobytes() != frame.crop(bounds).tobytes()
                or star_only and _star_shape(np.asarray(crop))[0] != stars):
            return "rejected"
        try:
            details = _json(evidence or {})
        except (ValueError, TypeError):
            return "rejected"
        if len(details) > 12_000:
            return "rejected"
        frame_sha, crop_sha = _pixels_sha(frame), _pixels_sha(crop)
        pictures = [(frame_sha, _image_bytes(frame)), (crop_sha, _image_bytes(crop))]
        proof = {}
        if proof_images is not None:
            if not isinstance(proof_images, dict) or len(proof_images) > 3:
                return "rejected"
            for label, extra in proof_images.items():
                if (not isinstance(label, str) or not re.fullmatch(r"[a-z][a-z_0-9]{0,39}", label)
                        or label in {"crop", "frame"} or not isinstance(extra, Image.Image)
                        or extra.size != frame.size):
                    return "rejected"
                extra = extra.convert("RGB")
                digest = _pixels_sha(extra)
                if digest == frame_sha or digest in proof.values():
                    return "rejected"
                proof[label] = digest
                pictures.append((digest, _image_bytes(extra)))
        self.start_run(run_id)
        with self._lock, self._db(write=True) as db:
            if not self._eligible(db, cell_key, zone, run_id):
                return "duplicate"
            previous = db.execute(
                """SELECT cell_key FROM observations WHERE frame_sha = ? AND zone = ? AND slot = ?
                    AND (cell_key LIKE 'star:%') = ?""", (frame_sha, zone, slot, star_only)).fetchone()
            if previous is not None:
                return "duplicate" if previous["cell_key"] == cell_key else "rejected"
            db.executemany("INSERT OR IGNORE INTO images VALUES (?, ?)", pictures)
            stamp = time()
            db.execute("""INSERT INTO observations
                    (name, cell_key, zone, run_id, captured, source, slot, box, crop_sha, frame_sha, stars, price, evidence,
                     positions, proof)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                       (name, cell_key, zone, run_id, stamp, source, slot, _json(bounds),
                        crop_sha, frame_sha, stars, price, details, _json(positions), _json(proof)))
            token = self._windows.get(run_id)
            if token is not None:
                db.execute("UPDATE run_windows SET last_seen = MAX(last_seen, ?) WHERE token = ?", (stamp, token))
        return "pending"

    def _accepted_rows(self, db):
        return db.execute("""SELECT o.*, a.was_new_role, r.id AS review_id, r.reviewed, r.note, r.reviewer, r.independent
            FROM accepted a JOIN reviews r ON r.id = a.review_id JOIN observations o ON o.id = r.observation
            ORDER BY o.captured, o.id""").fetchall() if db is not None else []

    def list_candidates(self, *, status="pending"):
        if status not in {"pending", "accepted", "rejected", "superseded", "all"}:
            raise ValueError("无效的审核状态")
        with self._db() as db:
            if db is None:
                return []
            rows = db.execute("""SELECT o.*, r.reviewed, r.note, r.reviewer, r.independent, r.observation AS primary_id,
               CASE WHEN o.rejection_id IS NOT NULL THEN 'rejected'
                    WHEN r.decision = 'accept' THEN 'accepted' ELSE 'pending' END AS status
               FROM observations o LEFT JOIN accepted a ON a.name = o.cell_key AND a.zone = o.zone
               LEFT JOIN reviews r ON r.id = COALESCE(o.rejection_id, a.review_id)
               ORDER BY o.name, o.zone, o.captured, o.id""")
            observations = [self._observation(row) for row in rows]
            for item in observations:
                if item["status"] == "accepted" and item["id"] not in [item["primary_id"], *item["independent"]]:
                    item["status"] = "superseded"
            return [item for item in observations if status == "all" or item["status"] == status]

    @staticmethod
    def _observation(row):
        item = dict(row)
        item["feature_kind"] = "portrait" if row["cell_key"] == row["name"] else "star"
        item["captured"] = _utc(item["captured"])
        for key in ("box", "evidence", "positions", "proof"):
            item[key] = json.loads(item[key])
        if item.get("reviewed") is not None:
            item["reviewed"] = _utc(item["reviewed"])
            item["independent"] = json.loads(item["independent"])
        return item

    def _row(self, db, observation_id):
        row = db.execute("SELECT * FROM observations WHERE id = ?", (observation_id,)).fetchone() if db else None
        if row is None:
            raise ValueError(f"找不到候选 {observation_id}")
        return row

    def review(self, observation_id, decision, *, reviewer, note, independent=()):
        """记录人工审核结论，可附独立复核的匹配结果。"""
        if decision not in {"accept", "reject"} or decision == "reject" and independent:
            raise ValueError("审核决定或独立佐证参数无效")
        reviewer = _clean_text(reviewer, "审核人", maximum=120)
        note = _clean_text(note, "审核理由", maximum=1000)
        independent = tuple(independent)
        if not self.database.is_file():
            raise ValueError(f"找不到候选 {observation_id}")
        with self._db(write=True) as db:
            row = self._row(db, observation_id)
            name, key, zone = row["name"], row["cell_key"], row["zone"]
            star_only = key != name
            accepted = db.execute("""SELECT r.* FROM accepted a JOIN reviews r ON r.id = a.review_id
                WHERE a.name = ? AND a.zone = ?""", (key, zone)).fetchone()
            rejected = (db.execute("SELECT * FROM reviews WHERE id = ?", (row["rejection_id"],)).fetchone()
                        if row["rejection_id"] is not None else None)
            prior = rejected or accepted
            if prior is not None:
                if (prior["decision"], prior["observation"], prior["reviewer"], prior["note"],
                        tuple(json.loads(prior["independent"]))) == (decision, observation_id, reviewer, note, independent):
                    return dict(review_id=prior["id"], decision=decision, observation_id=observation_id)
                raise ValueError("已做过审核决定")
            if not self._cell_available(name, zone, star_only, row["stars"]):
                raise ValueError("候选不再属于当前特征缺口")
            run_ids, frames = {row["run_id"]}, {row["frame_sha"]}
            for candidate in independent:
                support = self._row(db, candidate)
                if (support["rejection_id"] is not None or (support["cell_key"], support["zone"]) != (key, zone)
                        or support["run_id"] in run_ids or support["frame_sha"] in frames):
                    raise ValueError("独立佐证须来自同角色同区域的不同对局和不同原帧")
                run_ids.add(support["run_id"])
                frames.add(support["frame_sha"])
                self._checked_frame(db, support)
            if decision == "accept":
                self._checked_frame(db, row)
            review_id = db.execute("""INSERT INTO reviews
                    (reviewed, observation, decision, reviewer, note, independent) VALUES (?, ?, ?, ?, ?, ?)""",
                                   (time(), observation_id, decision, reviewer, note, _json(independent))).lastrowid
            if decision == "accept":
                db.execute("INSERT INTO accepted VALUES (?, ?, ?, ?)",
                           (key, zone, review_id, not star_only and name not in self._baseline_roles))
            else:
                db.execute("UPDATE observations SET rejection_id = ? WHERE id = ?", (review_id, observation_id))
        return dict(review_id=review_id, decision=decision, observation_id=observation_id)

    def report(self):
        with self._db() as db:
            accepted = self._accepted_rows(db)
            windows = db.execute("SELECT started, last_seen FROM run_windows ORDER BY started").fetchall() if db else []
            candidates = db.execute("""SELECT DISTINCT name, cell_key, zone, stars FROM observations
                    WHERE rejection_id IS NULL""").fetchall() if db else []
            pending = {(row["name"], row["zone"]) for row in candidates if row["name"] == row["cell_key"]}
        portraits = [row for row in accepted if row["name"] == row["cell_key"]]
        current = {(row["name"], row["zone"]) for row in portraits if self._cell_available(row["name"], row["zone"])}
        pending = {cell for cell in pending - current if self._cell_available(*cell)}
        expected = {(name, zone) for name, zones in self.legal.items() for zone in zones}
        baseline = {(name, zone) for zone, names in self.base.items() for name in names}
        missing = expected - baseline - current - pending
        zones = {}
        for zone in ZONES:
            zones[zone] = {
                "expected": sum(cell[1] == zone for cell in expected),
                "bank": len(self.base[zone]),
                "accepted": sorted(name for name, region in current if region == zone),
                "pending": sorted(name for name, region in pending if region == zone),
                "missing": sorted(name for name, region in missing if region == zone),
            }
        star_levels = {}
        for zone, stars in self.star_base.items():
            verified = {row["stars"] for row in accepted if row["zone"] == zone and row["name"] != row["cell_key"]}
            waiting = {row["stars"] for row in candidates if row["zone"] == zone and row["name"] != row["cell_key"]}
            star_levels[zone] = {
                "bank": sorted(stars), "accepted": sorted(verified - stars),
                "pending": sorted(waiting - stars - verified),
                "missing": sorted({1, 2, 3} - stars - verified - waiting),
            }
        return {
            "scope": self.scope, "catalog_sha256": self.catalog_sha, "bank_sha256": self.bank_sha,
            "policy_file": str(self.policy_path),
            "min_collection_refresh_level": self.policy["min_collection_refresh_level"],
            "priority_roles": [{"name": name, "missing_zones": [zone for zone in ZONES if (name, zone) in missing]}
                               for name in self.policy["priority_roles"]],
            "purchasable_roles": len(self.roles), "bank_roles": len(self._baseline_roles),
            "accepted_roles": len(self._baseline_roles | {name for name, _ in current}),
            "zero_bank_roles": sorted(self.roles.keys() - self._baseline_roles),
            "expected_cells": len(expected), "bank_cells": len(baseline),
            "uncovered_bank_cells": len(expected - baseline),
            "accepted_cells": len(current), "pending_cells": len(pending), "missing_cells": len(missing),
            "zones": zones, "star_levels": star_levels, "sampling": self._sampling(portraits, windows),
        }

    def _sampling(self, accepted, windows):
        intervals = []
        for start, stop in windows:
            if stop <= start:
                continue
            if intervals and start <= intervals[-1][1]:
                intervals[-1][1] = max(stop, intervals[-1][1])
            else:
                intervals.append([start, stop])
        hours = {}
        for start, stop in intervals:
            bucket = int(start // 3600) * 3600
            while bucket < stop:
                row = hours.setdefault(bucket, [0., 0, 0])
                row[0] += min(stop, bucket + 3600) - max(start, bucket)
                bucket += 3600
        new_roles = {item["name"] for item in accepted if item["was_new_role"]}
        for item in accepted:
            if item["zone"] not in self.legal.get(item["name"], ()):
                continue
            row = hours.setdefault(int(item["captured"] // 3600) * 3600, [0., 0, 0])
            row[2] += 1
            if item["name"] in new_roles:
                row[1] += 1
                new_roles.remove(item["name"])

        def rate(seconds, roles, cells):
            return dict(observed_seconds=round(seconds, 3), new_roles=roles, new_cells=cells,
                        roles_per_hour=round(3600 * roles / seconds, 3) if seconds else None,
                        cells_per_hour=round(3600 * cells / seconds, 3) if seconds else None)

        total = rate(*(sum(row[i] for row in hours.values()) for i in range(3)))
        return dict(**total, period="UTC capture hour, accepted only; overlapping checkpointed run time counted once",
                    hours=[dict(start=_utc(hour), **rate(*row)) for hour, row in sorted(hours.items())])

    @staticmethod
    def _png(db, digest):
        row = db.execute("SELECT png FROM images WHERE sha = ?", (digest,)).fetchone()
        if row is None:
            raise ValueError(f"候选图片缺失：{digest}")
        return row["png"]

    @staticmethod
    def _pictures(row):
        return {"crop": row["crop_sha"], "frame": row["frame_sha"], **json.loads(row["proof"])}

    def _checked_frame(self, db, row):
        pictures = {}
        for kind, digest in self._pictures(row).items():
            with Image.open(BytesIO(self._png(db, digest))) as raw:
                picture = raw.convert("RGB")
            if _pixels_sha(picture) != digest:
                raise ValueError(f"候选 {row['id']} 的 {kind} 图与记录摘要不符")
            pictures[kind] = picture
        frame = pictures["frame"]
        if frame.crop(json.loads(row["box"])).tobytes() != pictures["crop"].tobytes():
            raise ValueError(f"候选 {row['id']} 的裁切与原帧不符")
        return frame

    def show(self, observation_id, *, output=None):
        """查看候选样本，可另存其原始截图和裁图供复核。"""
        with self._db() as db:
            row = self._row(db, observation_id)
            item = self._observation(row)
            if output is not None:
                output = Path(output)
                output.mkdir(parents=True, exist_ok=True)
                for kind, digest in self._pictures(row).items():
                    target = output / f"{row['id']}-{kind}.png"
                    contents = self._png(db, digest)
                    try:
                        _publish_file(target, contents)
                    except FileExistsError:
                        if target.read_bytes() != contents:
                            raise
                    item[kind + "_file"] = str(target)
            return item

    def export(self, output):
        """写出已审核且固定的证据与审核记录，供后续特征库发布使用。"""
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db, _publication_directory(output.parent) as directory:
            rows = self._accepted_rows(db)
            if not rows:
                raise ValueError("没有已验收的候选")
            manifest = dict(schema=1, scope=self.scope, bank_sha256=self.bank_sha,
                            catalog_sha256=self.catalog_sha, evidence=[])
            archive = directory / "export.zip"
            with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
                included = set()
                for row in rows:
                    item = self._observation(row)
                    item["feature"] = dict(zone=row["zone"], kind=item["feature_kind"], slot=row["slot"],
                                           source_box=item["box"],
                                           label=row["name"] if item["feature_kind"] == "portrait" else row["stars"])
                    ids = [row["id"], *item["independent"]]
                    item["observations"] = []
                    for candidate in ids:
                        sample = self._row(db, candidate)
                        example = self._observation(sample)
                        self._checked_frame(db, sample)
                        for kind, digest in self._pictures(sample).items():
                            path = f"images/{digest}.png"
                            if path not in included:
                                bundle.writestr(path, self._png(db, digest))
                                included.add(path)
                            example[kind + "_file"] = path
                        item["observations"].append(example)
                    manifest["evidence"].append(item)
                bundle.writestr("manifest.json", _json(manifest, pretty=True) + "\n")
            os.link(archive, output)
        return {"archive": str(output), "cells": len(rows)}

    def export_for_import(self, report_root):
        """从已核验的原始帧生成当前特征库的回放输入。"""
        report_root = Path(report_root).resolve()
        if report_root.name != "fullscreen" or report_root.parent.name != "reports" or not report_root.is_dir():
            raise ValueError("请选择现有体验包的 reports/fullscreen 目录")
        samples = report_root / "samples"
        samples.mkdir(exist_ok=True)
        session = "cw-" + uuid4().hex[:20]
        report_path = report_root / f"comparison-{session}.jsonl"
        review_path = report_root / f"review-{session}.json"
        with self._db() as db, _publication_directory(samples, prefix=".cw-") as folder:
            reports, reviews, omitted = [], [], []
            for row in self._accepted_rows(db):
                zone = row["zone"]
                for candidate in [row["id"], *json.loads(row["independent"])]:
                    sample = self._row(db, candidate)
                    if sample["name"] != sample["cell_key"]:
                        omitted.append(candidate)
                        continue
                    frame = self._checked_frame(db, sample)
                    portrait = tuple(json.loads(sample["box"]))
                    if zone == "off_field":
                        if frame.size != REFERENCE_SIZE:
                            omitted.append(candidate)
                            continue
                        center_x, bottom = portrait[0] + 43, portrait[3]
                        boxes = [portrait, (center_x - 36, bottom, center_x + 36, bottom + 29)]
                    else:
                        boxes = [_scaled(box, frame.size) for box in reference_boxes(zone)[sample["slot"]].values()]
                    union = (min(box[0] for box in boxes), min(box[1] for box in boxes),
                             max(box[2] for box in boxes), max(box[3] for box in boxes))
                    slot_image = frame.crop(union)
                    fingerprint = sha256(slot_image.tobytes()).hexdigest()[:16]
                    slot = sample["slot"]
                    filename = f"{zone}-{slot}-{fingerprint}.png"
                    sample_path = f"samples/{session}/{filename}"
                    if (folder / filename).exists():
                        continue
                    (folder / filename).write_bytes(_image_bytes(slot_image))
                    scope = "fullscreen_ocr_identity_gap" if zone == "shop" else "fullscreen_identity_miss"
                    report = dict(schema=1, event="slot", session=session, zone=zone, slot=slot,
                                  sample=sample_path, frame_size=list(frame.size), scope=scope,
                                  collection_observation=candidate, collection_run_id=sample["run_id"],
                                  collection_source=sample["source"], collection_frame_sha256=sample["frame_sha"],
                                  collection_review_id=row["review_id"])
                    if zone == "shop":
                        report.update(capture_stage="shop_ocr", planning=True, portrait_box=portrait)
                    else:
                        report.update(capture_stage="board_fallback", feature={"box": portrait})
                    reports.append(report)
                    reviews.append(dict(sample=sample_path, name=row["name"]))
            if not reports:
                raise ValueError("没有当前导入器可回放的已验收候选，使用 ZIP 导出保留原帧")
            folder.rename(samples / session)
            _publish_file(report_path, "".join(_json(report) + "\n" for report in reports).encode("utf-8"))
            _publish_file(review_path, (_json(reviews, pretty=True) + "\n").encode("utf-8"))
        return dict(report=str(report_path), review=str(review_path), samples=len(reviews), omitted=omitted)


def main():
    parser = argparse.ArgumentParser(description="S2 专用采集进度、候选复核和特征导出")
    parser.add_argument("--root", required=True, type=Path, help="专用采集目录")
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--bank-manifest", type=Path)
    parser.add_argument("--policy", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("report", help="统计角色和合法区域的缺口与采集效率")
    listing = commands.add_parser("list", help="列出待审、已验收或已驳回的候选")
    listing.add_argument("--status", choices=("pending", "accepted", "rejected", "superseded", "all"),
                         default="pending")
    show = commands.add_parser("show", help="查看候选元数据并导出原帧和头像")
    show.add_argument("id", type=int)
    show.add_argument("--output", type=Path)
    review = commands.add_parser("review", help="记录人工确认或驳回")
    review.add_argument("id", type=int)
    review.add_argument("decision", choices=("accept", "reject"))
    review.add_argument("--reviewer", required=True)
    review.add_argument("--note", required=True)
    review.add_argument("--independent", type=int, action="append", default=[])
    export = commands.add_parser("export", help="导出已验收图片和复核记录")
    destinations = export.add_mutually_exclusive_group(required=True)
    destinations.add_argument("--output", type=Path, help="跨版本 ZIP 路径")
    destinations.add_argument("--import-root", type=Path, help="现有特征体验包的 reports/fullscreen")
    args = parser.parse_args()
    try:
        plan = CollectionPlan(args.root, catalog_path=args.catalog, bank_manifest=args.bank_manifest,
                              policy_path=args.policy)
        if args.command == "report":
            result = plan.report()
        elif args.command == "list":
            result = plan.list_candidates(status=args.status)
        elif args.command == "show":
            result = plan.show(args.id, output=args.output)
        elif args.command == "review":
            result = plan.review(args.id, args.decision, reviewer=args.reviewer, note=args.note,
                                 independent=args.independent)
        else:
            result = plan.export(args.output) if args.output else plan.export_for_import(args.import_root)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        parser.exit(1, f"采集账本操作失败：{error}\n")
    print(_json(result, pretty=True))


if __name__ == "__main__":
    main()
