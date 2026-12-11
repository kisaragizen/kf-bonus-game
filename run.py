# 行为层：定义三种模式的行为；实现项目 CLI 入口

import argparse
import json
import time

import net
import sim


def number(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class Runner:
    def __init__(self, config):
        self.config = config
        self.client = net.Client(config)
        self.state = net.fetch_state(self.client)
        self.sim = sim.Sim(self.state["level"])
        self.runs_execute = config["runs_execute"]
        self.battles = 0
        self.last_battle = None

    def refresh(self):
        self.state = net.fetch_state(self.client)
        if self.state["level"] != self.sim.level:
            self.sim = sim.Sim(self.state["level"])
        return self.state

    def brief(self, state=None):
        state = state or self.state
        return (
            f"{state['level']}级 {state['floor']}层 "
            f"最高{state['max_floor']} 连胜{state['streak']} "
            f"exp {state['exp']}/{state['exp_next']} "
            f"{state['wins']}胜{state['losses']}负"
        )

    def feedback(self, tag, target=None, kind=None, state=None):
        state = state or self.refresh()
        battle = self.last_battle
        result = "胜" if battle and battle.get("winner") == "self" else "负"
        streak = state["streak"]
        if target is None:
            if kind in ("xp", "win"):
                action = "重规划"
            else:
                action = "冲第10胜" if streak == 9 else "冲层"
        elif streak == 9 and state["floor"] >= target:
            action = "强制失败"
        elif state["floor"] > target:
            action = "降层"
        elif state["floor"] < target:
            action = "爬楼"
        else:
            action = "刷修炼" if kind == "xp" else "刷胜场"
        target_text = f" | 目标{target}" if target is not None else ""
        print(
            f"[{tag}] #{self.battles} {result} | {state['floor']}层 连{streak}"
            f" 最高{state['max_floor']} | exp{state['exp']}{target_text} | 下步{action}",
            flush=True,
        )

    def battle_step(self, deadline=None):
        def nap(seconds):
            if deadline is not None:
                seconds = min(seconds, max(0.0, deadline - time.time()))
            time.sleep(max(0.0, seconds))

        while True:
            data = net.trigger(self.client)
            if isinstance(data.get("battle"), dict):
                nap(max(1.0, min(number(data["battle"].get("gap"), 20) + 1.5, 3600)))
                self.last_battle = data["battle"]
                self.battles += 1
                return data
            if data.get("stop"):
                return data
            if data.get("rest"):
                nap(max(1.0, min(number(data.get("sec"), 12) + 1.0, 3600)))
                if deadline is not None and time.time() >= deadline:
                    return {"stop": "time up"}
                continue
            if data.get("wait") is not None:
                nap(max(1.0, min(number(data["wait"], 5) + 1.0, 3600)))
                if deadline is not None and time.time() >= deadline:
                    return {"stop": "time up"}
                continue
            return {"stop": "unknown response"}

    def sync(self, state, talents):
        if sorted(state["talents"]) == sorted(talents):
            return True
        for _ in range(2):
            try:
                net.set_talents(self.client, talents)
                time.sleep(0.6)
                state = net.fetch_state(self.client)
            except Exception:
                continue
            if sorted(state["talents"]) == sorted(talents):
                return True
        return False

    def force_loss(self, tag=None, target=None, kind=None):
        before = net.fetch_state(self.client)
        if not self.sync(before, ()):
            return False, "talent change failed"
        for _ in range(3):
            data = self.battle_step()
            if data.get("stop"):
                return False, data["stop"]
            state = net.fetch_state(self.client)
            if tag is not None:
                self.feedback(tag, target, kind, state)
            if state["floor"] == before["floor"] and state["streak"] == 0 and state["loss_streak"] >= 1:
                return True, None
            before = state
        return False, None

    def step_toward(self, state, target):
        if state["floor"] > target:
            if not self.sync(state, ()):
                return "talent change failed"
        elif state["floor"] < target:
            talents, _ = self.sim.best_talents(state["floor"], sample=sim.TALENT_SAMPLE, refine=sim.TALENT_REFINE)
            if not self.sync(state, talents):
                return "talent change failed"
        data = self.battle_step()
        return data.get("stop")

    def finish(self, tag, reason, target=None, talents=(), force=True):
        state = self.refresh()
        if force and state["streak"] == 9:
            self.force_loss(tag, target, tag)
            state = self.refresh()
        wanted, _ = self.sim.best_talents(state["floor"])
        if wanted:
            self.sync(state, wanted)
        print(f"[{tag}] {self.brief()} | {self.battles} 场", flush=True)
        print(f"[{tag}] 停止: {reason}", flush=True)

    def farm(self, kind, minutes, max_drop=None):
        deadline = time.time() + minutes * 60
        state = self.refresh()
        level, max_floor = state["level"], state["max_floor"]
        target = talents = None
        last_key = (state["level"], state["exp"])
        gains = zero = 0
        print(f"[{kind}] {self.brief()} | {minutes:g} 分钟", flush=True)
        while time.time() < deadline:
            state = self.refresh()
            remaining = max(60.0, deadline - time.time())
            if target is None or state["level"] != level or state["max_floor"] != max_floor:
                level, max_floor = state["level"], state["max_floor"]
                print(f"[{kind}] 规划 {remaining/60:.0f} 分钟...", flush=True)
                if kind == "xp":
                    target, talents, stats = self.sim.plan_xp(
                        state["floor"], remaining, max_floor, 0.95, self.runs_execute,
                        state["streak"], state["loss_streak"],
                    )
                else:
                    target, per_hour, talents, rate, stats = self.sim.plan_win(
                        state["floor"], max_floor, remaining, max_drop, self.runs_execute,
                        state["streak"], state["loss_streak"],
                    )
                if target is None:
                    self.finish(kind, "no feasible floor")
                    return
                print(
                    f"[{kind}] 目标 {target} 层 | 天赋 {sim.talent_names(talents)}"
                    f" | {'预计 %.0f 胜/小时' % per_hour if kind == 'win' else '预计 %.0f 分钟' % (stats['median_time']/60)}",
                    flush=True,
                )
            if kind == "xp" and state["streak"] > 0 and state["streak"] % 3 == 0:
                key = (state["level"], state["exp"])
                if key != last_key:
                    gains += 1
                    zero = 0
                else:
                    zero += 1
                last_key = key
                if gains >= 20 or zero >= 2:
                    reason = "20_xiulian" if gains >= 20 else "daily_cap"
                    self.finish(kind, reason, target, talents)
                    return
            if state["streak"] == 9 and state["floor"] >= target:
                ok, stop = self.force_loss(kind, target, kind)
                if stop:
                    self.finish(kind, stop, target, talents)
                    return
                if not ok:
                    target = None
                continue
            if state["floor"] != target:
                stop = self.step_toward(state, target)
                if stop:
                    self.finish(kind, stop, target, talents)
                    return
                self.feedback(kind, target, kind)
                continue
            if not self.sync(state, talents):
                self.finish(kind, "talent change failed", target, talents)
                return
            data = self.battle_step(deadline)
            if data.get("stop"):
                self.finish(kind, data["stop"], target, talents)
                return
            self.feedback(kind, target, kind)
        self.finish(kind, "时间到", target, talents)

    def push(self, minutes):
        deadline = time.time() + minutes * 60
        state = self.refresh()
        print(f"[push] {self.brief()} | {minutes:g} 分钟", flush=True)
        print(f"[push] 估算期望最高层...", flush=True)
        top = self.sim.expected_max(state["floor"], minutes * 60)
        print(f"[push] 期望最高 {top} 层", flush=True)
        while time.time() < deadline:
            state = self.refresh()
            talents, _ = self.sim.best_talents(state["floor"])
            if not self.sync(state, talents):
                self.finish("push", "talent change failed", force=False)
                return
            data = self.battle_step(deadline)
            if data.get("stop"):
                self.finish("push", data["stop"], force=False)
                return
            self.feedback("push")
        self.finish("push", "时间到", force=False)


def print_mode(mode, floor, talents, rows, time_limit):
    if mode == "xp":
        print(f"经验优先：{floor} 层 | 天赋 {sim.talent_names(talents)} | {time_limit/60:g} 分钟")
        print("  楼层  天赋                 p(%)        p3(%)       经验/分    中位分钟   完成率(%)   掉层")
        for floor, tal, rate, stats in rows:
            print(
                f"  {floor:>3}  {sim.talent_names(tal):<20} {rate*100:>10.5f}% {rate**3*100:>10.5f}%"
                f" {stats['median_exp']/max(stats['median_time']/60,1e-6):>9.5f}"
                f" {stats['median_time']/60:>10.5f} {stats['ok']*100:>10.5f}% {stats['drops']:>7.5f}"
            )
    elif mode == "win":
        print(f"胜场优先：{floor} 层 | 天赋 {sim.talent_names(talents)} | {time_limit/60:g} 分钟")
        print("  楼层  天赋                 p(%)        p9(%)       胜/小时    掉层")
        for floor, tal, rate, stats in rows:
            print(
                f"  {floor:>3}  {sim.talent_names(tal):<20} {rate*100:>10.5f}% {rate**9*100:>10.5f}%"
                f" {stats['wins_per_hour']:>9.5f} {stats['drops']:>8.5f}"
            )
    else:
        print(f"冲层优先：期望最高 {floor} 层 | 天赋 {sim.talent_names(talents)} | {time_limit/60:g} 分钟")
        print("  楼层  天赋                 p(%)        p10(%)      下一层场次  下一层分钟  累计分钟")
        for floor, tal, rate, e10, minutes, total in rows:
            if e10 == float("inf"):
                e = m = "—"
            else:
                e = f"{e10:.5e}" if e10 >= 1e6 else f"{e10:.5f}"
                m = f"{minutes:.5e}" if minutes >= 1e6 else f"{minutes:.5f}"
            print(
                f"  {floor:>3}  {sim.talent_names(tal):<20} {rate*100:>10.5f}% {rate**10*100:>10.5f}%"
                f" {e:>11} {m:>11} {total:>11.5f}"
            )


def overview(config, level=None, floor=None, max_floor=None, mode=None, max_drop=None, minutes=None, runs=None):
    client = net.Client(config)
    state = net.fetch_state(client)
    level = level or state["level"]
    floor = max(1, state["floor"] if floor is None else floor)
    max_floor = max(state["max_floor"], floor) if max_floor is None else max(max_floor, floor)
    streak = state["streak"] if floor == state["floor"] else 0
    loss = state["loss_streak"] if floor == state["floor"] else 0
    sim_obj = sim.Sim(level)
    limits = dict(config["time_limits"])
    if minutes is not None:
        limits = {key: minutes for key in limits}
    runs = config["runs_overview"] if runs is None else runs
    modes = [mode] if mode else ["xp", "win", "push"]
    print(f"状态：{level}级 {floor}层 最高{max_floor}", flush=True)
    for item in modes:
        print(f"计算 {item}（{limits[item]} 分钟）...", flush=True)
        if item == "xp":
            target, talents, _ = sim_obj.plan_xp(
                floor, limits["xp"] * 60, max_floor, 0.95, runs, streak, loss
            )
            if target is None:
                print("经验优先：无可行楼层（置信度不足）")
                continue
            rows = []
            for target_floor in range(max(1, target - 2), target + 3):
                tal, rate = sim_obj.best_talents(target_floor)
                rows.append((
                    target_floor, tal, rate,
                    sim_obj.xp_session(floor, target_floor, limits["xp"] * 60, runs, streak, loss),
                ))
            print_mode("xp", target, talents, rows, limits["xp"] * 60)
        elif item == "win":
            target, _, talents, _, _ = sim_obj.plan_win(
                floor, max_floor, limits["win"] * 60, max_drop, runs, streak, loss
            )
            if target is None:
                print("胜场优先：无可行楼层")
                continue
            rows = []
            for target_floor in range(max(1, target - 2), target + 3):
                tal, rate = sim_obj.best_win_talents(target_floor)
                rows.append((
                    target_floor, tal, rate,
                    sim_obj.win_session(floor, target_floor, limits["win"] * 60, runs, streak, loss),
                ))
            print_mode("win", target, talents, rows, limits["win"] * 60)
        else:
            top = sim_obj.expected_max(floor, limits["push"] * 60)
            talents, _ = sim_obj.best_talents(top)
            rows = []
            total = 0.0
            for target_floor in range(floor, top + 3):
                tal, rate, e10, minutes_value = sim_obj.push_cost(target_floor)
                if target_floor >= top - 2:
                    rows.append((target_floor, tal, rate, e10, minutes_value, total))
                total += minutes_value
            print_mode("push", top, talents, rows, limits["push"] * 60)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["state", "overview", "xp", "win", "push"])
    parser.add_argument("minutes", nargs="?", type=float)
    parser.add_argument("--level", type=int)
    parser.add_argument("--floor", type=int)
    parser.add_argument("--max-floor", type=int)
    parser.add_argument("--mode", choices=["xp", "win", "push"])
    parser.add_argument("--max-drop", type=int)
    parser.add_argument("--runs", type=int)
    args = parser.parse_args()
    config = net.load_config()
    if args.command == "state":
        client = net.Client(config)
        print(json.dumps(net.fetch_state(client), ensure_ascii=False))
        return
    if args.command == "overview":
        overview(config, args.level, args.floor, args.max_floor, args.mode, args.max_drop, args.minutes, args.runs)
        return
    runner = Runner(config)
    if args.runs is not None:
        runner.runs_execute = args.runs
    minutes = args.minutes if args.minutes is not None else config["time_limits"][args.command]
    if args.command == "xp":
        runner.farm("xp", minutes)
    elif args.command == "win":
        runner.farm("win", minutes, args.max_drop)
    else:
        runner.push(minutes)


if __name__ == "__main__":
    main()

