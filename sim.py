# 模拟层：编码游戏机制；实现蒙特卡洛模拟与时间约束规划

import itertools
import random
import statistics

TALENTS = {
    1: "攻击力+20%",
    2: "防御力+15",
    3: "暴击率+30%",
    4: "生命值+20%",
    5: "暴击伤害+100%",
    6: "越战越勇",
    7: "狂战血脉",
    8: "不屈意志",
    9: "傲慢之心",
    10: "魔龙之心",
}

EXP_PER_XIU = 5
EVENT_SECONDS = 10
CYCLE_OVERHEAD = 15.0
TALENT_SAMPLE = 500
TALENT_REFINE = 2000


def talent_names(talents):
    return "/".join(TALENTS[t] for t in talents) if talents else "无"


class Sim:
    def __init__(self, level, seed=None):
        self.level = level
        self.rng = random.Random(seed)
        self.sample_cache = {}
        self.stats_cache = {}
        self.profile_cache = {}
        self.talent_cache = {}
        self.win_talent_cache = {}

    # ---------- 机制 ----------

    def own_stats(self, talents=()):
        key = tuple(sorted(talents))
        if key in self.stats_cache:
            return self.stats_cache[key]
        max_hp = 80 + 20 * self.level
        atk = 8 + 2 * self.level
        defense = 5
        crit = 0.05
        crit_mult = 1.5
        if 4 in talents:
            max_hp = round(max_hp * 1.2)
        if 1 in talents:
            atk = atk * 1.2
        if 2 in talents:
            defense += 15
        if 3 in talents:
            crit += 0.30
        if 5 in talents:
            crit_mult += 1.0
        stats = {"max_hp": max_hp, "atk": atk, "def": defense, "crit": crit, "crit_mult": crit_mult}
        self.stats_cache[key] = stats
        return stats

    @staticmethod
    def enemy_stats(floor):
        level = 2 * floor - 1
        return {"level": level, "max_hp": 10 * level + 40, "atk": level + 4}

    def battle(self, floor, talents=()):
        me = self.own_stats(talents)
        foe = self.enemy_stats(floor)
        has1 = 1 in talents
        has6 = 6 in talents
        has7 = 7 in talents
        has8 = 8 in talents
        has9 = 9 in talents
        has10 = 10 in talents
        max_hp = me["max_hp"]
        crit = me["crit"]
        crit_mult = me["crit_mult"]
        base_atk = 8 + 2 * self.level
        foe_atk = foe["atk"]
        base_def = me["def"]
        rand = self.rng.random
        hp, ehp = max_hp, foe["max_hp"]
        attacks = 0
        stacks = 0
        while hp > 0 and ehp > 0:
            bonus = 0.20 if has1 else 0.0
            if has7:
                missing = 1 - hp / max_hp
                bonus += 0.10 * min(8, int(missing * 10 + 1e-9))
            if has9 and hp > 0.9 * max_hp:
                bonus += 1.0
            if has6:
                bonus += min(0.5, 0.05 * (stacks + 1))
            damage = round(base_atk * (1 + bonus) * (0.85 + (1.15 - 0.85) * rand()))
            if rand() < crit:
                damage = round(damage * crit_mult)
            ehp -= damage
            attacks += 1
            if has6:
                stacks += 1
            if has10:
                hp = min(max_hp, hp + round(0.02 * max_hp))
            if ehp <= 0:
                break
            defense = base_def + (35 if (has8 and hp < 0.5 * max_hp) else 0)
            hp -= round(foe_atk * (0.85 + (1.15 - 0.85) * rand()) * (1 - defense / 100))
            attacks += 1
        return ehp <= 0, attacks

    def battle_sample(self, floor, talents, n):
        key = (floor, tuple(sorted(talents)))
        entry = self.sample_cache.get(key)
        if entry is None:
            entry = ([0], [0])
            self.sample_cache[key] = entry
        win_prefix, attack_prefix = entry
        while len(win_prefix) - 1 < n:
            win, attacks = self.battle(floor, talents)
            win_prefix.append(win_prefix[-1] + (1 if win else 0))
            attack_prefix.append(attack_prefix[-1] + attacks)
        return win_prefix[n], attack_prefix[n]

    def win_rate(self, floor, talents=(), n=1200):
        return self.battle_sample(floor, talents, n)[0] / n

    def average_attacks(self, floor, talents=(), n=400):
        return self.battle_sample(floor, talents, n)[1] / n

    def floor_profile(self, floor, win_mode=False):
        key = (floor, win_mode)
        if key in self.profile_cache:
            return self.profile_cache[key]
        if win_mode:
            talents, _ = self.best_win_talents(floor)
        else:
            talents, _ = self.best_talents(floor)
        profile = (
            self.win_rate(floor, talents, 200),
            self.win_rate(floor, (), 120),
            self.cycle_seconds(self.average_attacks(floor, talents, 100)),
            self.cycle_seconds(self.average_attacks(floor, (), 100)),
        )
        self.profile_cache[key] = profile
        return profile

    @staticmethod
    def cycle_seconds(attacks, events=0):
        return round(1.055 * (attacks - 1) + 2.6) + 10 * events + CYCLE_OVERHEAD

    # ---------- 天赋 ----------

    def best_talents(self, floor, sample=TALENT_SAMPLE, refine=TALENT_REFINE):
        key = (floor, sample, refine)
        if key in self.talent_cache:
            return self.talent_cache[key]
        slots = min(len(TALENTS), self.level // 10)
        rates = {}
        for comb in itertools.combinations(sorted(TALENTS), slots):
            rates[comb] = self.win_rate(floor, comb, sample)
        best_rate = max(rates.values())
        if refine and sample >= 200 and best_rate < 0.999:
            top = sorted(rates, key=rates.get, reverse=True)[:8]
            refined = {comb: self.win_rate(floor, comb, refine) for comb in top}
            best_rate = max(refined.values())
            pool = [comb for comb, rate in refined.items() if rate >= best_rate - 1e-9]
        else:
            pool = [comb for comb, rate in rates.items() if rate >= best_rate - 1e-9]
        best, best_attacks = (), 1e9
        for comb in pool:
            attacks = self.average_attacks(floor, comb, 150)
            if attacks < best_attacks:
                best, best_attacks = comb, attacks
        self.talent_cache[key] = (best, best_rate)
        return best, best_rate

    def best_win_talents(self, floor):
        if floor in self.win_talent_cache:
            return self.win_talent_cache[floor]
        slots = min(len(TALENTS), self.level // 10)
        no_p = self.win_rate(floor, (), 120)
        loss_tries = 1 / max(1e-6, 1 - no_p)
        best, best_rate, best_score = (), -1.0, -1.0
        for comb in itertools.combinations(sorted(TALENTS), slots):
            rate = self.win_rate(floor, comb, TALENT_SAMPLE)
            if rate <= 0:
                continue
            attacks = self.average_attacks(floor, comb, 100)
            e9 = 9.0 if rate >= 0.999 else (1 - rate**9) / ((1 - rate) * rate**9)
            score = 9 * 3600 / ((e9 + loss_tries) * self.cycle_seconds(attacks))
            if score > best_score + 1e-9:
                best, best_rate, best_score = comb, rate, score
        self.win_talent_cache[floor] = (best, best_rate)
        return best, best_rate

    # ---------- 时间约束规划 ----------

    def push_cost(self, floor):
        talents, rate = self.best_talents(floor)
        e10 = 10.0 if rate >= 0.999 else (1 - rate**10) / ((1 - rate) * rate**10)
        minutes = (e10 * self.cycle_seconds(self.average_attacks(floor, talents, 300)) + EVENT_SECONDS) / 60
        return talents, rate, e10, minutes

    def expected_max(self, start_floor, time_limit):
        floor = start_floor
        total = 0.0
        while floor < 120:
            _, rate, _, minutes = self.push_cost(floor)
            if rate <= 0 or total + minutes * 60 > time_limit:
                break
            total += minutes * 60
            floor += 1
        return floor

    def xp_session(self, start_floor, target_floor, time_limit, runs, start_streak=0, start_loss=0):
        floors = range(1, max(start_floor, target_floor) + 4)
        win_p = {}
        no_p = {}
        cycle = {}
        no_cycle = {}
        for floor in floors:
            win_p[floor], no_p[floor], cycle[floor], no_cycle[floor] = self.floor_profile(floor)
        times, exps, drops, success = [], [], [], 0
        for _ in range(runs):
            floor, streak, loss, xiu, exp, elapsed, dropped = start_floor, start_streak, start_loss, 0, 0, 0.0, 0
            while elapsed < time_limit and xiu < 20:
                if floor >= target_floor and streak == 9:
                    ok = self.rng.random() < no_p[floor]
                    elapsed += no_cycle[floor]
                elif floor > target_floor:
                    ok = self.rng.random() < no_p[floor]
                    elapsed += no_cycle[floor]
                else:
                    ok = self.rng.random() < win_p[floor]
                    elapsed += cycle[floor]
                if ok:
                    streak += 1
                    loss = 0
                    if streak % 3 == 0:
                        xiu += 1
                        exp += EXP_PER_XIU * floor
                        elapsed += EVENT_SECONDS
                    if streak == 10:
                        floor += 1
                        streak = 0
                        elapsed += EVENT_SECONDS
                else:
                    loss += 1
                    streak = 0
                    if loss == 3:
                        floor = max(1, floor - 1)
                        loss = 0
                        dropped += 1
                        elapsed += EVENT_SECONDS
            times.append(elapsed)
            exps.append(exp)
            drops.append(dropped)
            if xiu >= 20:
                success += 1
        return {
            "ok": success / runs,
            "median_time": statistics.median(times),
            "p90_time": statistics.quantiles(times, n=10)[8],
            "median_exp": statistics.median(exps),
            "drops": statistics.mean(drops),
        }

    def plan_xp(self, start_floor, time_limit, max_floor, confidence, runs, start_streak=0, start_loss=0):
        candidates = []
        for floor in range(1, max_floor + 1):
            if self.win_rate(floor, (), 120) > 0.03:
                continue
            talents, rate = self.best_talents(floor)
            if rate**3 < 0.25:
                continue
            candidates.append((floor, talents))
        if not candidates:
            return None, (), {}
        ranked = []
        for floor, talents in candidates:
            stats = self.xp_session(start_floor, floor, time_limit, runs, start_streak, start_loss)
            if stats["ok"] >= confidence:
                ranked.append((stats["median_exp"], -stats["median_time"], floor, talents, stats))
        if not ranked:
            return None, (), {}
        ranked.sort(reverse=True)
        _, _, floor, talents, stats = ranked[0]
        return floor, talents, stats

    def win_session(self, start_floor, target_floor, time_limit, runs, start_streak=0, start_loss=0):
        floors = range(1, max(start_floor, target_floor) + 4)
        win_p, no_p, cycle, no_cycle = {}, {}, {}, {}
        for floor in floors:
            win_p[floor], no_p[floor], cycle[floor], no_cycle[floor] = self.floor_profile(
                floor, floor >= target_floor
            )
        wins_list, drops = [], []
        for _ in range(runs):
            floor, streak, loss, wins, elapsed, dropped = start_floor, start_streak, start_loss, 0, 0.0, 0
            while elapsed < time_limit:
                if floor >= target_floor and streak == 9:
                    ok = self.rng.random() < no_p[floor]
                    elapsed += no_cycle[floor]
                elif floor > target_floor:
                    ok = self.rng.random() < no_p[floor]
                    elapsed += no_cycle[floor]
                else:
                    ok = self.rng.random() < win_p[floor]
                    elapsed += cycle[floor]
                if ok:
                    wins += 1
                    streak += 1
                    loss = 0
                    if streak == 10:
                        floor += 1
                        streak = 0
                        elapsed += EVENT_SECONDS
                else:
                    streak = 0
                    loss += 1
                    if loss == 3:
                        floor = max(1, floor - 1)
                        loss = 0
                        dropped += 1
                        elapsed += EVENT_SECONDS
            wins_list.append(wins)
            drops.append(dropped)
        mean_wins = statistics.mean(wins_list)
        return {
            "mean_wins": mean_wins,
            "median_wins": statistics.median(wins_list),
            "wins_per_hour": mean_wins / max(time_limit / 3600, 1e-6),
            "drops": statistics.mean(drops),
        }

    def plan_win(self, start_floor, max_floor, time_limit, max_drop, runs, start_streak=0, start_loss=0):
        if max_drop is None:
            lower = 1
        else:
            lower = max(1, min(max_floor, self.expected_max(start_floor, time_limit) - max_drop))
        candidates = []
        for floor in range(lower, max_floor + 1):
            if self.win_rate(floor, (), 200) > 0.02:
                continue
            talents, rate = self.best_win_talents(floor)
            if rate < 0.5:
                continue
            candidates.append((floor, talents, rate))
        if not candidates:
            return None, -1.0, None, 0.0, {}
        best = None
        for floor, talents, rate in candidates:
            stats = self.win_session(start_floor, floor, time_limit, runs, start_streak, start_loss)
            if best is None or stats["mean_wins"] > best[0]:
                best = (stats["mean_wins"], floor, talents, rate, stats)
        return best[1], best[4]["wins_per_hour"], best[2], best[3], best[4]
