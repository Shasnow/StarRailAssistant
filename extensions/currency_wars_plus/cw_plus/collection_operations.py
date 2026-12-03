# Yukki/ssyb：仅采集目标且预算允许时才发出额外采购或移动，常规整备优先。
"""全屏采集对局中可选的采购和符合槽位规则的棋盘移动。"""

from dataclasses import dataclass, field, replace
from time import monotonic

from loguru import logger

from .characters import Characters, Positioning
from .feature_demo_runtime import FEATURE_PRICE_PROOF, PRICE_PROOF
from .formation import formation_change_allowed
from .logic import ShopState, SlotState
from .preparation import observation_identity
from .shop_stall_recovery import reliable_balance


FIELD_POSITIONS = {"on_field": Positioning.OnField, "off_field": Positioning.OffField}


def priority_role_rank(policy, name):
    """已列出的角色按配置顺序优先，未列出的角色沿用既有排序规则。"""
    roles = policy.get("priority_roles", ())
    try:
        return roles.index(name)
    except ValueError:
        return len(roles)


def collection_plan(task):
    demo = getattr(task, "_feature_demo", None)
    return getattr(demo, "collection", None) if getattr(demo, "mode", None) == "fullscreen" else None


def collection_preparation(task):
    plan = collection_plan(task)
    if plan is None:
        return None
    current = getattr(task, "_collection_preparation", None)
    if current is None or current.preparation_id != task._preparation_id or current.plan is not plan:
        current = CollectionPreparation(plan, task._preparation_id)
        task._collection_preparation = current
    return current


def _is_public(character):
    return (character is not None and character.purchasable and not character.is_hidden
            and not character.is_locked and not character.is_npc and character.cost > 0)


def _public_observation(observation):
    return (observation.state == SlotState.KNOWN and observation_identity(observation) is not None
            and _is_public(observation.character) and type(observation.stars) is int
            and 1 <= observation.stars <= 3)


def _permits(character, area):
    return character.positioning in (FIELD_POSITIONS[area], Positioning.OnOffField)


@dataclass
class CollectionPreparation:
    plan: object
    preparation_id: str | None
    purchase_attempts: set[str] = field(default_factory=set)
    purchases: set[str] = field(default_factory=set)
    move_attempts: set[tuple[str, str]] = field(default_factory=set)
    sample_reads: set[tuple[str, int, str]] = field(default_factory=set)
    refresh_attempts: int = 0
    refresh_page_pending: bool = False
    unproductive_refresh: bool = False

    def _limit(self, key, default):
        return self.plan.policy.get(key, default)

    @property
    def purchase_limit(self):
        return self._limit("max_collection_purchases_per_preparation", 2)

    @property
    def move_limit(self):
        return self._limit("max_collection_moves_per_preparation", 3)

    @property
    def protected_roles(self):
        return set(self.plan.policy.get("protected_roles", ()))

    def _protected_names(self, task):
        names = self.protected_roles | task.strategy_characters.keys() | {task.main_c}
        config = task.formation_config
        if config is not None:
            names.update(config.purchase_targets)
            names.update(config.protect_until_fielded)
            names.update(config.protect_until_fielded.values())
            names.update(provider.name for providers in config.roles.values() for provider in providers)
        return names

    def _board_ready(self, task):
        return (not task._bench_dirty and not task._dirty_slots
                and not task._season_event_receipt and not task._supply_unknown_pending
                and not task._bench_full_failure_pending and not getattr(task, "_fullscreen_detail_pending", False)
                and not task._formation_plan_incomplete and not task._formation_successor_prefix_pending
                and task._preparation_hard_blocker() is None
                and all(observation_identity(o) is not None
                        for slots in task._observations.values() for o in slots)
                and task._population_conflict() is None)

    def _frontline(self, observations):
        return sum(_public_observation(o) for o in observations["on_field"])

    def _battle_margin(self, task, protected):
        if task._last_battle_outcome == "failure":
            return False
        health = task._last_health_read
        if health is not None and health.current is not None and health.maximum is not None:
            if health.maximum > 0 and health.current * 3 <= health.maximum:
                return False
        return (self._frontline(task._observations) >= self._limit("min_confirmed_frontline", 1)
                and sum(_public_observation(o) and o.character.name in protected
                        for area in FIELD_POSITIONS for o in task._observations[area])
                    >= self._limit("min_protected_fielded", 2)
                and all(role.state == "satisfied" for role in task._role_evaluations().values()))

    def _destinations(self, task, character, protected, *, source_area="in_hand", source=None):
        observations = task._observations
        occupied = sum(o.state == SlotState.KNOWN for area in FIELD_POSITIONS for o in observations[area])
        excluded = task._excluded_moves()
        rotation = self._limit("allow_collection_rotation", True)
        missing = self.plan.remaining(character.name)
        for area in FIELD_POSITIONS:
            if (area == source_area or area not in missing or not _permits(character, area)
                    or (character.name, area) in self.move_attempts):
                continue
            for target in observations[area]:
                if area == "off_field" and target.slot_index not in task._backend_ordinary_slots:
                    continue
                if source is not None and (source_area, source.slot_index, area, target.slot_index) in excluded:
                    continue
                if target.state == SlotState.EMPTY:
                    if source_area in FIELD_POSITIONS or occupied < task.max_team_size:
                        yield area, target
                    continue
                if (not rotation or character.name in protected or not _public_observation(target)
                        or target.stars != 1 or target.character.name in protected or target.character.name == character.name
                        or area in self.plan.remaining(target.character.name)
                        or (source_area in FIELD_POSITIONS and not _permits(target.character, source_area))):
                    continue
                yield area, target

    def _can_gather_inventory(self, task, coins, reserve):
        if (len(self.purchase_attempts) >= self.purchase_limit
                or task._bench_full or task._preparation_budget_spent() or not self._board_ready(task)
                or not task._has_confirmed_bench_space() or not reliable_balance(task._last_coin_observation, coins)
                or coins <= max(reserve, self._limit("purchase_reserve_gold", 20))):
            return None
        protected = self._protected_names(task)
        if not self._battle_margin(task, protected):
            return None
        return protected, {o.character.name for slots in task._observations.values()
                           for o in slots if o.character is not None}

    def _inventory_gaps(self, task, character, protected, held):
        if (not _is_public(character) or character.name in held or character.name in self.purchase_attempts):
            return set()
        missing = self.plan.remaining(character.name) & {"in_hand"}
        if len(self.move_attempts) < self.move_limit:
            missing.update(area for area, _ in self._destinations(task, character, protected))
        return missing

    def shop_targets(self, task, offer, coins, reserve, skipped_cards, failed_cards):
        if offer.state != ShopState.READY or offer.unresolved_slots or offer.reason.startswith("partial"):
            return []
        roster = self._can_gather_inventory(task, coins, reserve)
        if roster is None:
            return []
        keep = max(reserve, self._limit("purchase_reserve_gold", 20))
        newly_seen = getattr(task._feature_demo, "collection_shop_new_names", ())
        candidates = []
        for card in offer.cards:
            name = card.character.name
            if ((card.slot_index, name) in skipped_cards
                    or (card.slot_index, name, card.price) in failed_cards
                    or card.price_evidence not in (PRICE_PROOF, FEATURE_PRICE_PROOF)
                    or type(card.price) is not int or not 0 < card.price <= coins - keep):
                continue
            attainable = self._inventory_gaps(task, card.character, *roster)
            if not attainable:
                continue
            missing = self.plan.remaining(name) | ({"shop"} if name in newly_seen else set())
            legal = {"shop", "in_hand"} | {area for area in FIELD_POSITIONS if _permits(card.character, area)}
            key = (priority_role_rank(self.plan.policy, name), missing != legal, -len(attainable),
                   card.price, self.plan.rank(name), card.slot_index)
            candidates.append((key, card))
        return [card for _, card in sorted(candidates, key=lambda candidate: candidate[0])]

    def refresh_useful(self, task, coins, reserve, roll_cost, *, level):
        if (self.unproductive_refresh or self.refresh_page_pending
                or self.refresh_attempts >= self._limit("max_collection_refreshes_per_preparation", 2)
                or type(roll_cost) is not int or not 0 <= roll_cost <= coins - max(
                    reserve, self._limit("purchase_reserve_gold", 20))):
            return False
        minimum = self._limit("min_collection_refresh_level", 0)
        if roll_cost > 0 and minimum and (type(level) is not int or level < minimum):
            return False
        roster = self._can_gather_inventory(task, coins, reserve)
        if roster is None:
            return False
        return any(self._inventory_gaps(task, character, *roster)
                   for character in Characters.catalogue.values())

    def begin_refresh(self):
        self.refresh_attempts += 1
        self.refresh_page_pending = True

    def observe_refreshed_page(self, task, targets):
        if self.refresh_page_pending:
            self.unproductive_refresh = not targets and not getattr(task._feature_demo, "collection_shop_new_names", ())
            self.refresh_page_pending = False

    def retain_bench(self, task):
        if not self._board_ready(task):
            return self.purchases
        protected = self._protected_names(task)
        if not self._battle_margin(task, protected):
            return self.purchases
        useful = {obs.character.name for obs in task._observations["in_hand"] if _public_observation(obs)
                  and (("in_hand" in self.plan.remaining(obs.character.name)
                        and ("in_hand", obs.slot_index, obs.character.name) not in self.sample_reads)
                       or (len(self.move_attempts) < self.move_limit and obs.slot_index not in task._timed_deployment_slots
                           and any(self._destinations(task, obs.character, protected, source=obs))))}
        return set(sorted(useful, key=lambda name: (
            priority_role_rank(self.plan.policy, name), self.plan.rank(name)))[:self.purchase_limit])

    def _sample_slot(self, task, area, slot, name):
        key = area, slot, name
        if key in self.sample_reads or area not in self.plan.remaining(name):
            return True
        self.sample_reads.add(key)
        current = task._observe_slot(area, slot, count_stars=True, use_backup_ocr=area == "off_field")
        task._set_observation(area, current)
        valid = _public_observation(current) and current.character.name == name
        if not valid:
            task._dirty_slots.add((area, slot))
            if area == "in_hand":
                task._bench_dirty = True
        return valid

    def sample_held(self, task):
        if task._coin_shop_open is not False or not self._board_ready(task):
            return True
        pending = [(area, obs) for area, slots in task._observations.items() for obs in slots
                   if _public_observation(obs) and area in self.plan.remaining(obs.character.name)
                   and (area, obs.slot_index, obs.character.name) not in self.sample_reads]
        pending.sort(key=lambda pair: (priority_role_rank(self.plan.policy, pair[1].character.name),
                                       pair[1].character.name not in self.purchases,
                                       self.plan.rank(pair[1].character.name)))
        budget = max(0, self.move_limit + self.purchase_limit - len(self.sample_reads))
        for area, obs in pending[:budget]:
            if task._preparation_budget_spent() or not self._sample_slot(task, area, obs.slot_index, obs.character.name):
                return False
        return True

    def _next_move(self, task, protected):
        stage = task._formation_stage()
        choices = []
        fielded = {o.character.name for area in FIELD_POSITIONS for o in task._observations[area]
                   if o.state == SlotState.KNOWN}
        for source_area, slots in task._observations.items():
            for source in slots:
                if not _public_observation(source):
                    continue
                name = source.character.name
                if (source_area in self.plan.remaining(name)
                        or source_area == "in_hand" and (source.slot_index in task._timed_deployment_slots
                                                         or name in fielded or name in protected)
                        or source_area == "off_field" and source.slot_index not in task._backend_ordinary_slots):
                    continue
                temporary = source_area in FIELD_POSITIONS and name in protected
                if temporary and (len(self.move_attempts) + 2 > self.move_limit
                                  or task._preparation_attempts + 2 > task.preparation_budget["actions"]
                                  or task._formation_deadline - monotonic() <= 8):
                    continue
                for target_area, target in self._destinations(task, source.character, protected,
                                                               source_area=source_area, source=source):
                    if temporary and target.state != SlotState.EMPTY:
                        continue
                    predicted = {area: list(items) for area, items in task._observations.items()}
                    predicted[source_area][source.slot_index] = replace(target, slot_index=source.slot_index)
                    predicted[target_area][target.slot_index] = replace(source, slot_index=target.slot_index)
                    if (self._frontline(predicted) < self._limit("min_confirmed_frontline", 1)
                            or not formation_change_allowed(task.formation_config, task._observations,
                                                            predicted, stage=stage).allowed):
                        continue
                    key = (priority_role_rank(self.plan.policy, name), name not in self.purchases,
                           temporary, self.plan.rank(name),
                           target.state != SlotState.EMPTY, target_area, target.slot_index)
                    choices.append((key, name, source_area, source, target_area, target, temporary))
        return min(choices, key=lambda choice: choice[0])[1:] if choices else None

    def place(self, task):
        if (task._coin_shop_open is not False or task._preparation_budget_spent() or not self._board_ready(task)
                or not self.sample_held(task)):
            return False
        protected = self._protected_names(task)
        if not self._battle_margin(task, protected):
            return False
        placed = False
        while (len(self.move_attempts) < self.move_limit and task._preparation_attempts < task.preparation_budget["actions"]
               and not task._preparation_budget_spent() and self._board_ready(task)):
            task._check_stop()
            move = self._next_move(task, protected)
            if move is None:
                break
            name, source_area, source, target_area, target, temporary = move
            self.move_attempts.add((name, target_area))
            logger.info(f"[补拍布阵] {name} {source_area}[{source.slot_index}]->{target_area}[{target.slot_index}]")
            changed = task.swap_character_between_areas(source_area, source.slot_index, target_area, target.slot_index)
            if not changed:
                continue
            placed = True
            if (observation_identity(task._observations[target_area][target.slot_index]) != ("known", name)
                    or observation_identity(task._observations[source_area][source.slot_index]) != observation_identity(target)
                    or not self._sample_slot(task, target_area, target.slot_index, name)):
                break
            if temporary:
                self.move_attempts.add((name, source_area))
                if not task.swap_character_between_areas(target_area, target.slot_index, source_area, source.slot_index):
                    break  # 未确认的移动交给普通布阵流程恢复。
        return placed
