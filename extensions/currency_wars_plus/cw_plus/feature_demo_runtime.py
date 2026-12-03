"""提供只读特征对照，以及显式启用的部分商店采购校验。"""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4
import json
import os
import re
import sqlite3

from SRACore.util.errors import ThreadStoppedError

from .characters import Characters
from .logic import (ShopCard, ShopState, permits_store_feature_name, read_independent_store_digit,
                    scan_store_slot, store_slot_review_bounds)
from .shop_overlay import shop_character_detail_present
from .shop_stall_recovery import reliable_balance
from .vision import has_aha_phantasmoon_marker


MODES = {"fullscreen", "shadow", "verified-shop"}
STORE_ROI = (.19, .26, .88, .31)
PRICE_PROOF = "same_slot_independent_digit"
FEATURE_PRICE_PROOF = "portrait_and_glyph_with_independent_digit"
MAX_SAMPLES = 120
MAX_UNKNOWN_SAMPLES = 20
NON_VISUAL_REFERENCES = {"new_game_empty", "zero_population"}


def _value(state):
    return getattr(state, "value", state)


def _label(text):
    return re.sub(r"[^\u4e00-\u9fff]", "", str(text))


def _card_identity(card):
    return card.slot_index, card.character.name, card.price


def _trusted_price(card):
    return (type(card.price) is int and 0 < card.price <= 99
            and card.price_evidence in {PRICE_PROOF, FEATURE_PRICE_PROOF})


def _scaled_bounds(frame, bounds):
    return tuple(round(value * actual / base) for value, actual, base in
                 zip(bounds, (frame.width, frame.height) * 2, (1920, 1080, 1920, 1080)))


def _crop(frame, bounds):
    return frame.crop(_scaled_bounds(frame, bounds))


# Yukki/ssyb：保留商店和棋盘的观测出处，特征命中必须经过对应交易分支的独立检查。
class FeatureDemoRuntime:
    def __init__(self, mode, directory, warn, *, bank=None, record_evidence=True):
        self.mode = mode
        self.directory = Path(directory)
        self.warn = warn
        self._record_evidence = record_evidence
        self._bank = bank
        self._bank_failed = False
        self._write_failed = False
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.session = f"{stamp}-{os.getpid()}-{uuid4().hex[:8]}"
        self.file = self.directory / f"comparison-{self.session}.jsonl"
        self._samples = set()
        self._sample_names = set()
        self._unknown_samples = 0
        self._unknown_shop_footers = set()
        self.active_zone = None
        self.collection = None
        self.collection_shop_new_names = frozenset()
        self.collection_shop_page = None
        self.collection_shop_close_sample_key = None
        self._collection_window = None
        collection_dir = os.environ.get("SRA_CW_COLLECTION_DIR")
        if self.fullscreen and collection_dir:
            from .collection_plan import CollectionPlan

            self.collection = CollectionPlan(Path(collection_dir))
        self.emit("session", stage="start", mode=mode, index_base=0)

    @classmethod
    def from_environment(cls, data_dir, warn, *, fullscreen=False, diagnostics_enabled=False):
        override = os.environ.get("SRA_CW_FEATURE_DEMO_MODE")
        mode = override.strip().lower() if override is not None else ("fullscreen" if fullscreen else "")
        if mode not in MODES:
            return None
        directory = os.environ.get("SRA_CW_FEATURE_DEMO_DIR") or Path(data_dir) / "feature_demo"
        return cls(mode, directory, warn, record_evidence=override is not None or diagnostics_enabled)

    @property
    def verified(self):
        return self.mode == "verified-shop"

    def save_collection_probability_panel(self, frame):
        """保存首张已认证的 S2 商店概率表供人工核对。"""
        if self.collection is None:
            return
        path = self.directory / "shop-odds-4.7-s2-1.png"
        if path.is_file():
            return
        temporary = path.with_suffix(f".{self.session}.tmp")
        try:
            width, height = frame.size
            bounds = (round(.17 * width), round(.20 * height), round(.83 * width), round(.81 * height))
            frame.crop(bounds).save(temporary, format="PNG")
            temporary.replace(path)
            self.emit("collection_shop_probability", sample=path.name, status="pending_review")
        except OSError as error:
            self.warn(f"[采集] 商店概率表留图失败：{error}")
        finally:
            temporary.unlink(missing_ok=True)

    @property
    def fullscreen(self):
        return self.mode == "fullscreen"

    def emit(self, event, **values):
        if not self._record_evidence or self._write_failed:
            return
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            record = dict(schema=1, session=self.session, time=datetime.now(timezone.utc).isoformat(),
                          event=event, **values)
            with self.file.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        except (OSError, UnicodeError) as error:
            self._write_failed = True
            self.warn(f"[特征对照] 写入失败：{error}")

    def _predict(self, task, frame, zone, positions, indices=None):
        if self._bank_failed:
            return None
        try:
            if self._bank is None:
                from .feature_bank_demo import FeatureBank
                self._bank = FeatureBank()
            task._check_stop()
            specific = {"indices": indices} if indices is not None else {}
            prediction = self._bank.predict_zone(frame, zone, positions=positions, **specific)
            task._check_stop()
            return prediction
        except (InterruptedError, KeyboardInterrupt):
            raise
        except Exception as error:
            task._check_stop()
            # 可选匹配器失败时继续使用原有读取结果。
            self._bank_failed = True
            self.emit("matcher_error", zone=zone, reason=type(error).__name__)
            return None

    @staticmethod
    def comparison_context(task):
        return (getattr(task, "_cycle_number", None), getattr(task, "_preparation_round", None),
                getattr(task, "_layout_revision", None), getattr(task, "_shop_visibility_revision", None),
                getattr(task, "_reward_transaction_epoch", 0))

    @staticmethod
    def collection_run(task):
        checkpoint = getattr(getattr(task, "_session_store", None), "checkpoint", None)
        return getattr(checkpoint, "run_id", None)

    def track_collection_window(self, run_id, *, finished=False):
        if self.collection is None or not run_id:
            return
        now = monotonic()
        window = self._collection_window
        try:
            if finished:
                self.collection.finish_run(run_id)
                if window is not None and window[0] == run_id:
                    self._collection_window = None
            elif window is None or window[0] != run_id:
                if window is not None:
                    self.collection.finish_run(window[0])
                self.collection.start_run(run_id)
                self._collection_window = (run_id, now)
            elif now - window[1] >= 15:
                self.collection.checkpoint_run(run_id)
                self._collection_window = (run_id, now)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.emit("collection_error", stage="run_window", reason=type(error).__name__)

    def keep_collection_card(self, task, frame, zone, index, name, positions, *, source,
                             evidence, stars=None, price=None, proof_images=None):
        from .feature_bank_demo import reference_boxes

        run_id = self.collection_run(task)
        if not run_id:
            return None
        slots = reference_boxes(zone, positions)
        if not 0 <= index < len(slots):
            return None
        bounds = {kind: _scaled_bounds(frame, box) for kind, box in slots[index].items()}
        proof = {"proof_images": proof_images} if proof_images is not None else {}
        details = dict(evidence, boxes=bounds, context=self.comparison_context(task),
                       preparation_id=getattr(task, "_preparation_id", None))
        results = {}
        try:
            for kind, eligible in (
                ("portrait", self.collection.eligible(name, zone, run_id)),
                ("star", stars is not None and self.collection.eligible_star(name, zone, stars, run_id)),
            ):
                if not eligible:
                    continue
                box = bounds[kind]
                options = {"star_only": True} if kind == "star" else {}
                results[kind] = self.collection.record_candidate(name, zone, frame.crop(box),
                    run_id=run_id, source=source, slot=index, source_box=box, frame_image=frame,
                    positions=positions if zone == "off_field" else None, stars=stars, price=price,
                    evidence=details, **proof, **options)
        except (ThreadStoppedError, InterruptedError):
            raise
        except (OSError, ValueError, sqlite3.Error) as error:
            self.emit("collection_error", zone=zone, slot=index, reason=type(error).__name__)
            return None
        for kind, result in results.items():
            if result == "pending":
                self.emit("collection_candidate", zone=zone, slot=index, name=name, source=source,
                          kind=kind, stars=stars, price=price, run_id=run_id)
        return results.get("portrait")

    def foreground(self, task, frame, *, shop):
        """检测棋盘或商店槽位前，先用常规前景分类器判断当前页面。"""
        if frame is None:
            return "frame_unavailable"
        if shop and shop_character_detail_present(frame):
            return "character_detail_foreground"
        pending = getattr(task, "_selection_event_pending", None)
        if getattr(task, "_feature_demo_hack_active", False) or (pending and pending[0] == "头号玩家"):
            return "silver_wolf_hack_pending"
        phase, fold = task._observe_page_frame(frame, full_navigation=False)
        if phase == "selection_event" and fold == "头号玩家":
            return "silver_wolf_hack_foreground"
        if phase != "preparation" or (fold is not None) != shop:
            return "page_" + phase
        # 标题被拆行或识别不完整时，商店折叠按钮仍可能可见。此处只阻止操作商店，事件输入交回原有处理器。
        if shop and self.hack_prompt(task, frame):
            return "silver_wolf_hack_prompt"
        return ""

    @staticmethod
    def hack_prompt(task, frame):
        return any("请选择一个骇入效果" in _label(box.source) for box in
                   task._season_boxes(frame, (.26, .10, .83, .42)))

    def _sample(self, frame, zone, positions, position, box, reference, *, unknown=False):
        sample_key = None if unknown else (zone, reference["name"], reference["stars"])
        if (not self._record_evidence or self._write_failed
                or len(self._samples) >= MAX_SAMPLES or sample_key in self._sample_names
                or (unknown and self._unknown_samples >= MAX_UNKNOWN_SAMPLES)
                or box is None):
            return None
        from .feature_bank_demo import reference_boxes

        boxes = reference_boxes(zone, positions)
        fields = boxes[position] if 0 <= position < len(boxes) else {}
        bounds = fields.values()
        if unknown and not bounds:
            return None
        left, top, right, bottom = (
            (round(min(b[0] for b in bounds) * frame.width / 1920),
             round(min(b[1] for b in bounds) * frame.height / 1080),
             round(max(b[2] for b in bounds) * frame.width / 1920),
             round(max(b[3] for b in bounds) * frame.height / 1080)) if bounds else box)
        if not (0 <= left < right <= frame.width and 0 <= top < bottom <= frame.height):
            return None
        try:
            image = frame.crop((left, top, right, bottom)).convert("RGB")
            digest = sha256(image.tobytes()).hexdigest()[:16]
            if digest in self._samples:
                return None
            footer_key = None
            if unknown and zone == "shop":
                footer_y = min(fields["name"][1], fields["price"][1])
                offset = round(footer_y * frame.height / 1080) - top
                footer = image.crop((0, offset, image.width, image.height))
                footer_key = (position, footer.size, sha256(footer.tobytes()).digest())
                if footer_key in self._unknown_shop_footers:
                    return None
            name = f"{zone}-{position}-{digest}.png"
            samples = self.directory / "samples" / self.session
            samples.mkdir(parents=True, exist_ok=True)
            image.save(samples / name)
            self._samples.add(digest)
            if unknown:
                self._unknown_samples += 1
                if footer_key is not None:
                    self._unknown_shop_footers.add(footer_key)
            else:
                self._sample_names.add(sample_key)
            return f"samples/{self.session}/{name}"
        except (OSError, ValueError) as error:
            self.emit("sample_error", zone=zone, slot=position, reason=type(error).__name__)
            return None

    def capture_identity_miss(self, task, frame, zone, positions, slot, *, stage):
        sample = self._sample(frame, zone, positions, slot.position, slot.box, None, unknown=True)
        if sample is not None:
            startup = getattr(task, "_startup_recovery_context", None)
            self.emit("slot", zone=zone, slot=slot.position, sample=sample,
                      scope="fullscreen_identity_miss", capture_stage=stage,
                      phase="startup" if startup and startup.get("active") else "preparation",
                      frame_size=list(frame.size), context=self.comparison_context(task),
                      feature=dict(name=slot.name, reason=slot.reason, box=slot.box,
                                   score=slot.score, margin=slot.margin,
                                   identity_evidence=slot.identity_evidence))

    def capture_shop_ocr_gap(self, task, frame, positions, index, *, planning):
        from .feature_bank_demo import reference_boxes

        if frame.height < 450 or abs(frame.width / frame.height - 16 / 9) > .025:
            return
        box = _scaled_bounds(frame, reference_boxes("shop")[index]["portrait"])
        sample = self._sample(frame, "shop", positions, index, box, None, unknown=True)
        if sample is not None:
            self.emit("slot", zone="shop", slot=index, sample=sample, planning=planning,
                      scope="fullscreen_ocr_identity_gap", capture_stage="shop_ocr",
                      frame_size=list(frame.size), portrait_box=box, context=self.comparison_context(task))

    def _aha_has_marker(self, frame, zone, positions, slot):
        if (slot.name != Characters.Aeon_Aha.name or getattr(slot, "identity_evidence", None) != "portrait"
                or not isinstance(positions, (list, tuple)) or not 0 <= slot.position < len(positions)
                or slot.box is None):
            return False
        point = positions[slot.position]
        size = getattr(frame, "size", None)
        if (not isinstance(point, (tuple, list)) or len(point) != 2
                or any(type(value) not in (int, float) for value in point)
                or not isinstance(size, tuple) or len(size) != 2):
            return False
        x, y = point[0] * size[0], point[1] * size[1]
        left, top, right, bottom = slot.box
        if not (left <= x < right and top <= y < bottom):
            return False
        try:
            return has_aha_phantasmoon_marker(frame, point)
        except InterruptedError:
            raise
        except Exception as error:
            self.emit("matcher_error", zone=zone, reason=type(error).__name__)
            return False

    def compare(self, task, frame, zone, positions, references, elapsed, context, scope):
        prediction = self._predict(task, frame, zone, positions)
        if prediction is None:
            return
        self.emit("zone", zone=zone, scope=scope, context=context, ocr_ms=round(elapsed * 1000, 2),
                  feature_ms=prediction.elapsed_ms, available=prediction.available, reason=prediction.reason,
                  slots=sorted(references))
        if not prediction.available:
            for index, reference in sorted(references.items()):
                self.emit("slot", zone=zone, scope=scope, context=context, slot=index, reference=reference,
                          feature=None, name_agreement="feature_unavailable", star_agreement="feature_unavailable",
                          price_agreement="feature_unavailable", sample=None)
            return prediction
        for slot in prediction.slots:
            reference = references.get(slot.position)
            if reference is None:
                continue
            name = reference["name"]
            if reference["state"] == "unknown":
                agreement = "reference_unknown"
            elif name is None:
                agreement = "feature_on_non_character" if slot.name else "non_character"
            elif slot.name is None:
                agreement = "feature_abstained"
            else:
                agreement = "match" if slot.name == name else "mismatch"
            stars = reference["stars"]
            feature_stars = slot.stars
            base_star = (self.mode == "shadow" and zone in ("in_hand", "on_field") and feature_stars is None
                         and self._aha_has_marker(frame, zone, positions, slot))
            if base_star:
                feature_stars = 1
            star_agreement = ("reference_unknown" if stars is None else "identity_unconfirmed"
                              if agreement != "match" else "feature_abstained" if feature_stars is None
                              else "match" if feature_stars == stars else "mismatch")
            price = reference.get("price")
            feature_price = getattr(slot, "price", None)
            price_agreement = ("reference_unknown" if price is None else "feature_abstained"
                               if feature_price is None else "match" if price == feature_price else "mismatch")
            sample = None
            if agreement == "reference_unknown" and self.mode == "shadow":
                if reference.get("evidence") not in NON_VISUAL_REFERENCES:
                    sample = self._sample(frame, zone, positions, slot.position, slot.box, reference, unknown=True)
            elif name is not None and (agreement != "match" or star_agreement in {"mismatch", "feature_abstained"}
                                       or price_agreement in {"mismatch", "feature_abstained"}):
                sample = self._sample(frame, zone, positions, slot.position, slot.box, reference)
            feature = dict(name=slot.name, stars=feature_stars, price=feature_price, score=slot.score,
                           reason=slot.reason, margin=slot.margin, star_score=slot.star_score,
                           price_score=getattr(slot, "price_score", None), box=slot.box,
                           glyph_score=getattr(slot, "glyph_score", None),
                           glyph_margin=getattr(slot, "glyph_margin", None),
                           portrait_candidate=getattr(slot, "portrait_candidate", None),
                           identity_evidence=getattr(slot, "identity_evidence", None))
            if base_star:
                feature["star_evidence"] = "aha_phantasmoon_marker_base_1"
            self.emit("slot", zone=zone, scope=scope, context=context, slot=slot.position, reference=reference,
                      feature=feature,
                      name_agreement=agreement, star_agreement=star_agreement,
                      price_agreement=price_agreement, sample=sample)
        return prediction

    def compare_shop(self, task, frame, offer, elapsed, empty=()):
        cards = {c.slot_index: c for c in offer.cards}
        references = {}
        for index in range(len(task.store_area)):
            card = cards.get(index)
            references[index] = dict(state="known" if card is not None else "empty" if index in empty else "unknown",
                name=card.character.name if card is not None else None, stars=None,
                price=card.price if card is not None else None,
                price_evidence=card.price_evidence if card is not None else None,
                raw=card.raw_text if card is not None else None, evidence=offer.reason)
        return self.compare(task, frame, "shop", tuple(task.store_area), references, elapsed,
                            self.comparison_context(task), "same_store_frame")

    @staticmethod
    def slot_reference(observation):
        character = observation.character
        state = ("unknown" if observation.evidence in NON_VISUAL_REFERENCES
                 else observation.state)
        return dict(state=_value(state), name=getattr(character, "name", None),
                    stars=observation.stars, evidence=observation.evidence)

    @contextmanager
    def detail_batch(self, task, zone, positions):
        previous = self.active_zone
        batch = dict(zone=zone, positions=positions, first=None, last=None, refs={}, ocr_seconds=0.0)
        self.active_zone = batch
        try:
            yield
        finally:
            self.active_zone = previous
        if not batch["refs"] or batch["context"] != self.comparison_context(task):
            return
        reason = self.foreground(task, batch["last"], shop=False)
        if reason:
            self.emit("skip", zone=zone, reason=reason, context=batch["context"])
            return
        self.compare(task, batch["first"], zone, positions, batch["refs"], batch["ocr_seconds"],
                     batch["context"], "board_snapshot_linked_by_slot")

    def begin_detail(self, task, zone, index):
        batch = self.active_zone
        if batch is None or batch["zone"] != zone:
            return {}
        frame = task._capture_page_frame()
        context = self.comparison_context(task)
        if frame is None:
            return {}
        if batch["first"] is None:
            reason = self.foreground(task, frame, shop=False)
            if reason:
                self.emit("skip", zone=zone, slot=index, context=context, reason=reason)
                return {}
            batch.update(first=frame, context=context)
        if context != batch["context"]:
            return {}
        return dict(before=frame, started=monotonic())

    def compare_detail(self, task, before, zone, index, observation, started):
        elapsed = monotonic() - started
        batch = self.active_zone
        if batch is None or batch["zone"] != zone or batch["context"] != self.comparison_context(task):
            return
        after = task._capture_page_frame()
        if after is None or before is after:
            return
        point = batch["positions"][index]
        # 如果从批次截图到常规详情读取都保持同一头像，详情结果才可与该批次截图关联。
        if (not self._same_portrait(batch["first"], before, point)
                or not self._same_portrait(before, after, point)):
            self.emit("skip", zone=zone, slot=index, reason="portrait_changed_during_detail",
                      context=batch["context"])
            return
        reference = self.slot_reference(observation)
        if reference["stars"] is not None:
            from .feature_bank_demo import reference_boxes

            boxes = reference_boxes(zone, batch["positions"])
            star_box = boxes[index].get("star") if index < len(boxes) else None
            if (star_box is None
                    or not self._stable_star_band(batch["first"], before, after, star_box)):
                reference.update(stars=None, star_evidence="star_strip_changed_or_unavailable")
        batch["refs"][index] = reference
        batch["last"] = after
        batch["ocr_seconds"] += elapsed

    @staticmethod
    def _same_portrait(before, after, point):
        from PIL import ImageChops, ImageStat

        if before.size != after.size:
            return False
        w, h = before.size
        x, y = point
        bounds = (round((x - .027) * w), round((y - .042) * h),
                  round((x + .027) * w), round((y + .042) * h))
        if not (0 <= bounds[0] < bounds[2] <= w and 0 <= bounds[1] < bounds[3] <= h):
            return False
        a, b = (frame.crop(bounds).convert("RGB").resize((24, 24)) for frame in (before, after))
        return max(ImageStat.Stat(ImageChops.difference(a, b)).mean) <= 8.0

    @staticmethod
    def _stable_star_band(first, before, after, bounds):
        from PIL import ImageChops, ImageStat

        if first.size != before.size or before.size != after.size:
            return False
        a, b, c = (_crop(frame, bounds).convert("RGB") for frame in (first, before, after))
        return all(max(ImageStat.Stat(ImageChops.difference(left, right)).mean) <= 3.0
                   for left, right in ((a, b), (b, c)))

    def purchase_target(self, task, offer, unmet, roles, excluded, coins, reserve):
        """身份未知的牌不能排在已确认的攻略目标之前。"""
        def rank(character):
            return (not (character.name == task.main_c and not task.main_c_first_fielded_confirmed),
                    character.name not in roles, -(character.priority or 0))

        if (not (self.verified or self.fullscreen) or offer.state != ShopState.READY or not offer.unresolved_slots
                or getattr(task, "_purchase_pending_names", None) or getattr(task, "_form_change_pending", None)
                or getattr(task, "_pending_move", None) or getattr(task, "_placement_pending", False)
                or getattr(task, "_runtime_node_pending", None) is not None
                or getattr(task, "_bench_dirty", True) or getattr(task, "_dirty_slots", None)
                or not getattr(task, "_layout_valid", False) or getattr(task, "_bench_full", False)):
            return None, "transaction_or_inventory_pending"
        if not reliable_balance(task._last_coin_observation, coins):
            return None, "balance_unverified"
        demanding = []
        for name in unmet:
            character = task._lookup_known_character(name)
            if character is None:
                return None, "higher_priority_unresolved"
            if not (character.is_locked or character.is_npc or getattr(character, "is_hidden", False)):
                demanding.append(character)
        if not demanding:
            return None, "no_strategy_demand"
        highest = min(rank(character) for character in demanding)
        leaders = {character.name for character in demanding if rank(character) == highest}
        if len(leaders) != 1:
            return None, "priority_tie_with_unknown_slot"
        name = next(iter(leaders))
        slots = sorted((c for c in offer.cards if c.character.name == name and c.slot_index not in excluded
                        and _trusted_price(c) and coins - c.price >= reserve), key=lambda c: c.slot_index)
        if not slots:
            return None, "highest_priority_slot_or_price_unverified"
        return slots[0], "highest_priority_slot"

    def _sale_frame(self, task, context, previous=None):
        task._check_stop()
        frame = task._capture_page_frame()
        if frame is None or frame is previous or context != task._partial_store_context():
            return None
        if getattr(task, "_coin_shop_open", None) is not True or self.foreground(task, frame, shop=True):
            return None
        return frame

    @staticmethod
    def _live_slot_rows(task, frame, slot, whole_rows=()):
        width, height = frame.size
        x0, y0, x1, y1 = STORE_ROI
        whole = frame.crop((round(x0 * width), round(y0 * height), round(x1 * width), round(y1 * height)))
        for _, left, right in store_slot_review_bounds(whole_rows, task.store_area, width, {slot}):
            roi = whole.crop((left - round(x0 * width), 0, right - round(x0 * width), whole.height))
            results = task._vision._engine_ocr(roi.convert("RGB"))
            task._check_stop()
            return results, left, right, roi.height
        return None

    def _live_card(self, task, frame, slot):
        live = self._live_slot_rows(task, frame, slot)
        if live is None:
            return None
        rows, left, right, height = live
        return scan_store_slot(rows, task._lookup_known_character, task.store_area, frame.width,
                               slot, left, right, height)

    def _feature_card(self, task, frame, slot, whole_rows=()):
        if getattr(slot, "identity_evidence", None) != "portrait_and_glyph" or slot.name is None:
            return None
        character = task._lookup_known_character(slot.name)
        if character is None or character.is_locked or character.is_npc or getattr(character, "is_hidden", False):
            return None
        live = self._live_slot_rows(task, frame, slot.position, whole_rows)
        if live is None:
            return None
        rows, left, right, height = live
        origin = round(STORE_ROI[0] * frame.width)
        lookup = task._lookup_known_character
        if (not permits_store_feature_name(whole_rows, lookup, slot.name, left - origin, right - origin,
                                           height, cropped=False)
                or not permits_store_feature_name(rows, lookup, slot.name, 0, right - left,
                                                   height, cropped=True)):
            return None
        from .feature_bank_demo import reference_boxes

        price_box = reference_boxes("shop")[slot.position]["price"]
        roi = _crop(frame, price_box).convert("RGB")
        digits = task._vision._engine_ocr(roi, minimum_confidence=.85)
        task._check_stop()
        price = read_independent_store_digit(digits, roi.width, roi.height)
        if price is None or (slot.price is not None and slot.price != price):
            return None
        localized = scan_store_slot(rows, lookup, task.store_area, frame.width, slot.position, left, right, height)
        if localized is not None and localized.price is not None and localized.price != price:
            return None
        return ShopCard(slot.position, character, task.store_area[slot.position], slot.name,
                        price, FEATURE_PRICE_PROOF)

    def shop_recovery_candidates(self, task, frame, prediction, raw, indices):
        if prediction is None or not prediction.available:
            return ()
        cards = []
        for slot in prediction.slots:
            if slot.position not in indices:
                continue
            card = self._feature_card(task, frame, slot, raw)
            if card is not None:
                cards.append(card)
                self.purchase_log(task, "candidate", "portrait_and_glyph_independent_price", card)
        return tuple(cards)

    def recheck_card(self, task, offer, card):
        context = task._partial_store_context()
        if getattr(offer, "context", None) != context or not _trusted_price(card):
            return None
        frame = None
        fingerprint = None
        for _ in range(2):
            frame = self._sale_frame(task, context, frame)
            if frame is None:
                return None
            if card.price_evidence == FEATURE_PRICE_PROOF:
                prediction = self._predict(task, frame, "shop", tuple(task.store_area), (card.slot_index,))
                slot = (next((s for s in prediction.slots if s.position == card.slot_index), None)
                        if prediction is not None and prediction.available else None)
                current = self._feature_card(task, frame, slot) if slot is not None else None
            else:
                current = self._live_card(task, frame, card.slot_index)
            if current is None or not _trusted_price(current) or _card_identity(current) != _card_identity(card):
                return None
            if card.character.name == "银狼LV.999":
                other_cards = self._other_card_fingerprint(task, frame, card.slot_index)
                if not other_cards or (fingerprint is not None and fingerprint != other_cards):
                    return None
                fingerprint = other_cards
        return (context, fingerprint) if context == task._partial_store_context() else None

    @staticmethod
    def _other_card_fingerprint(task, frame, slot):
        width, height = frame.size
        indices = set(range(len(task.store_area))) - {slot}
        bands = tuple((i, sha256(frame.crop((left, round(.07 * height), right, round(.31 * height)))
                            .convert("RGB").tobytes()).hexdigest())
                      for i, left, right in store_slot_review_bounds((), task.store_area, width, indices))
        return bands if len(bands) == len(indices) else ()

    def confirm_silver_event_slot(self, task, card, evidence, epoch):
        old_context, fingerprint = evidence
        context = task._partial_store_context()
        # 奖励处理前后应保持布局、窗口几何和物理商店槽位一致。商店显隐及奖励轮次标识允许变化。
        if not fingerprint or context[:4] != old_context[:4]:
            return False
        first = self._sale_frame(task, context)
        second = self._sale_frame(task, context, first) if first is not None else None
        if second is None or any(self._other_card_fingerprint(task, frame, card.slot_index) != fingerprint
                                 for frame in (first, second)):
            return False
        empty = task._vision.read_empty_slots("store", {card.slot_index: card.target},
                                              frame_source=(first, second).__getitem__)
        if empty.get(card.slot_index) is not True:
            replacements = tuple(self._live_card(task, frame, card.slot_index) for frame in (first, second))
            if any(other is None or not _trusted_price(other) or other.character.name == card.character.name
                   for other in replacements) or _card_identity(replacements[0]) != _card_identity(replacements[1]):
                return False
        return context == task._partial_store_context() and epoch == getattr(task, "_reward_transaction_epoch", 0)

    def confirm_target_empty(self, task, card, epoch):
        context = task._partial_store_context()
        if epoch != getattr(task, "_reward_transaction_epoch", 0):
            return False
        first = self._sale_frame(task, context)
        empty = self.empty_store_slots(task, first, {card.slot_index}, context) if first is not None else set()
        return card.slot_index in empty

    def empty_store_slots(self, task, first, indices, context):
        second = self._sale_frame(task, context, first)
        if second is None:
            return set()
        answers = task._vision.read_empty_slots("store", {i: task.store_area[i] for i in indices},
                                                frame_source=(first, second).__getitem__)
        if context != task._partial_store_context():
            return set()
        return {index for index in indices if answers.get(index) is True}

    def purchase_log(self, task, stage, reason, card=None, **values):
        self.emit("purchase_guard", stage=stage, reason=reason, card=_card_identity(card) if card else None,
                  context=self.comparison_context(task), **values)
