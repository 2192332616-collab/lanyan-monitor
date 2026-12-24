# -*- coding: utf-8 -*-
"""
游泳实时监测系统 —— 实时数据模拟引擎
=====================================
真实部署时，本模块的输入来自可穿戴设备（心率带 / 泳姿传感器 / 手环）与
池边摄像头；当前以生理模型驱动的模拟器替代，对外接口保持一致：

    Engine.register_subscriber() -> queue.Queue   # 订阅实时帧
    Engine.snapshot()            -> dict           # 当前完整状态
    Engine.inject(athlete_id, kind)                # 注入演示事件
    Engine.reset()                                 # 重置本场训练

模拟模型要点：
  1. 疲劳累积 -> 速度衰减 -> 心率上升（经典耐力衰减曲线）
  2. 心率一阶滞后跟随目标心率，叠加生理噪声
  3. 划频 = 速度 / 单划前进距离（DPS），由泳姿决定
  4. 往返转身由泳道位置自动映射（0~1 往返）
  5. 水下停留 / 心率过载 / 划水停滞三类异常事件可触发告警
"""

from __future__ import annotations

import math
import random
import threading
import time
from collections import deque
from datetime import datetime
from typing import Dict, List, Optional

import config as C


# --------------------------------------------------------------------------
# 单个运动员的运行时状态
# --------------------------------------------------------------------------
class AthleteRuntime:
    """维护一名运动员的全部实时量。"""

    def __init__(self, cfg: C.AthleteConfig, rng: random.Random):
        self.cfg = cfg
        self.rng = rng

        # ---- 运动学 ----
        self.distance = 0.0                                        # 本场累计游距（米）
        self.speed = 100.0 / cfg.base_pace_100 * cfg.effort        # 当前速度（米/秒）
        self.stroke = cfg.specialty                                # 当前泳姿
        self.fatigue = rng.uniform(0.02, 0.09)                     # 疲劳度 0~1

        # ---- 生理（开局即处于训练态，避免心率从静息缓慢爬升）----
        self.hr = float(cfg.rest_hr) + (cfg.max_hr - cfg.rest_hr) * 0.78

        # ---- 计时 / 分段 ----
        self.t = 0.0                 # 本场已进行的秒数
        self.lap_start_t = 0.0
        self.lap_index = 0
        self.laps: List[dict] = []   # 已完成分段

        # ---- 统计 ----
        self.stroke_seconds = {k: 0.0 for k in C.STROKE_ORDER}

        # ---- 异常事件 ----
        self.force_underwater = 0.0  # 强制水下剩余秒数
        self.underwater_s = 0.0      # 当前水下停留累计秒数
        self.hr_spike = 0.0          # 心率额外偏置，随时间衰减
        self.stall_left = 0.0        # 强制停滞剩余秒数
        self.status = "swimming"

        # ---- 趋势缓存（供前端直接绘制，断线重连后可恢复） ----
        self.hr_trend = deque(maxlen=C.TREND_POINTS)
        self.pace_trend = deque(maxlen=C.TREND_POINTS)
        self.sr_trend = deque(maxlen=C.TREND_POINTS)

        # ---- 内部 ----
        self._phase = rng.uniform(0, 6.28)
        self._stroke_switch_in = rng.uniform(60, 150)

        # ---- 预置热身段历史：大屏一打开就有完整数据 ----
        self._seed_history(rng.randint(4, 11))

    # ------------------------------------------------------------------
    def _seed_history(self, laps: int) -> None:
        """生成开课前已完成的分段记录，使系统呈现"训练进行中"的状态。"""
        base_speed = 100.0 / self.cfg.base_pace_100 * self.cfg.effort
        now = time.time()

        splits = []
        for _ in range(laps):
            jitter = 1.0 + self.rng.uniform(-0.035, 0.055)
            splits.append(C.POOL_LENGTH_M / (base_speed * jitter))

        dps = C.STROKES[self.stroke]["dps"]
        t_cursor = now - sum(splits)
        for split in splits:
            self.lap_index += 1
            self.laps.append({
                "index": self.lap_index,
                "distance": self.lap_index * C.POOL_LENGTH_M,
                "split": round(split, 2),
                "pace_100": round(split * (100.0 / C.POOL_LENGTH_M), 2),
                "stroke": self.stroke,
                "stroke_cn": C.STROKES[self.stroke]["cn"],
                "swolf": round(split + C.POOL_LENGTH_M / dps, 1),
                "ts": datetime.fromtimestamp(t_cursor).strftime("%H:%M:%S"),
            })
            t_cursor += split

        # 泳姿时长分布：主项约占 80%，其余为辅助练习
        total = sum(splits) or 1.0
        self.stroke_seconds[self.stroke] += total * 0.8
        others = [k for k in C.STROKE_ORDER if k != self.stroke]
        for k in others:
            self.stroke_seconds[k] += (total * 0.2 / len(others)) * self.rng.uniform(0.5, 1.5)

        # 让运动员处在第 laps 趟的途中
        partial = self.rng.uniform(0.15, 0.85) * C.POOL_LENGTH_M
        self.distance = laps * C.POOL_LENGTH_M + partial
        self.lap_start_t = -partial / max(self.speed, 0.1)

    # ------------------------------------------------------------------
    # 主循环：推进 dt 秒
    # ------------------------------------------------------------------
    def tick(self, dt: float) -> None:
        cfg = self.cfg
        self.t += dt
        base_speed = 100.0 / cfg.base_pace_100       # 个人最好水平对应的速度
        train_speed = base_speed * cfg.effort        # 本课目标训练速度

        # ---------------- 疲劳累积 ----------------
        # 前期快速上升、后期趋于饱和，约 20 分钟达到 0.5 上限
        self.fatigue = min(0.55, self.fatigue + 0.00042 * dt)

        # ---------------- 目标速度 ----------------
        target = train_speed * (1.0 - 0.24 * self.fatigue)
        target *= 1.0 + 0.035 * math.sin(self.t / 41.0 + self._phase)   # 划水周期起伏
        target *= 1.0 + self.rng.uniform(-0.018, 0.018)                 # 技术抖动

        # ---------------- 异常事件覆盖 ----------------
        if self.force_underwater > 0:
            self.force_underwater -= dt
            self.underwater_s += dt
            target = 0.10                                   # 近乎静止
        else:
            # 运动员恢复划水后，水下停留计时快速清零（约 2 秒），避免告警残留
            if self.underwater_s > 0:
                self.underwater_s = max(0.0, self.underwater_s - dt * 8.0)

        if self.stall_left > 0:
            self.stall_left -= dt
            target *= 0.12

        # ---------------- 速度一阶平滑 ----------------
        prev_distance = self.distance
        self.speed += (max(target, 0.0) - self.speed) * min(1.0, 0.65 * dt)
        self.speed = max(self.speed, 0.0)
        self.distance += self.speed * dt

        # ---------------- 泳姿切换 ----------------
        self._stroke_switch_in -= dt
        if self._stroke_switch_in <= 0:
            self._pick_stroke()
            self._stroke_switch_in = self.rng.uniform(70, 170)
        self.stroke_seconds[self.stroke] += dt

        # ---------------- 分段（每 50 米） ----------------
        # 按匀速插值求出精确的触壁时刻，避免分段成绩被 1 秒的采集粒度量化
        prev_mark = int(prev_distance // C.POOL_LENGTH_M)
        mark = int(self.distance // C.POOL_LENGTH_M)
        if mark > prev_mark:
            travel = self.distance - prev_distance
            for m in range(prev_mark + 1, mark + 1):
                boundary = m * C.POOL_LENGTH_M
                frac = 1.0 if travel <= 1e-9 else (boundary - prev_distance) / travel
                cross_t = self.t - dt + max(0.0, min(1.0, frac)) * dt
                self._record_lap(m, cross_t)

        # ---------------- 心率模型 ----------------
        ratio = min(1.0, self.speed / max(base_speed, 0.1))
        # 基础强度映射 + 心率漂移（疲劳会抬高同配速下的心率，即 cardiac drift）
        intensity = 0.40 + 0.45 * ratio + 0.10 * self.fatigue
        if self.force_underwater > 0:
            # 失能状态：心率不升反降
            intensity = max(0.16, intensity - 0.5)
        target_hr = cfg.rest_hr + (cfg.max_hr - cfg.rest_hr) * intensity
        target_hr += self.hr_spike
        self.hr += (target_hr - self.hr) * min(1.0, 0.11 * dt)
        self.hr += self.rng.uniform(-0.7, 0.7)
        self.hr = max(cfg.rest_hr * 0.9, min(self.hr, cfg.max_hr * 1.02))
        self.hr_spike *= math.pow(0.94, dt)      # 偏置自然衰减

        # ---------------- 状态判定 ----------------
        # 水下停留计时未清零前，状态不立即恢复，避免告警与泳道显示不同步
        if self.force_underwater > 0 or self.underwater_s >= C.UNDERWATER_DANGER_S:
            self.status = "danger" if self.underwater_s >= C.UNDERWATER_NOTICE_S else "underwater"
        elif self.stall_left > 0:
            self.status = "stall"
        else:
            self.status = "swimming"

        # ---------------- 趋势缓存 ----------------
        self.hr_trend.append(int(round(self.hr)))
        self.pace_trend.append(self.pace_100())
        self.sr_trend.append(self.stroke_rate())

    # ------------------------------------------------------------------
    def _pick_stroke(self) -> None:
        """80% 概率保持主项，其余时间切换为辅助练习泳姿。"""
        if self.rng.random() < 0.8:
            self.stroke = self.cfg.specialty
        else:
            self.stroke = self.rng.choice(C.STROKE_ORDER)

    def _record_lap(self, mark: int, cross_t: float) -> None:
        """记录一次单程完成（cross_t 为精确触壁时刻）。"""
        split = cross_t - self.lap_start_t
        self.lap_start_t = cross_t
        self.lap_index += 1
        dps = C.STROKES[self.stroke]["dps"]
        strokes = C.POOL_LENGTH_M / dps
        self.laps.append({
            "index": self.lap_index,
            "distance": mark * C.POOL_LENGTH_M,
            "split": round(split, 2),
            "pace_100": round(split * (100.0 / C.POOL_LENGTH_M), 2),
            "stroke": self.stroke,
            "stroke_cn": C.STROKES[self.stroke]["cn"],
            "swolf": round(split + strokes, 1),
            "ts": datetime.now().strftime("%H:%M:%S"),
        })
        if len(self.laps) > 200:
            self.laps = self.laps[-200:]

    # ------------------------------------------------------------------
    # 派生量
    # ------------------------------------------------------------------
    def pace_100(self) -> Optional[float]:
        """当前配速（秒 / 100米），静止时返回 None。"""
        if self.speed < 0.15:
            return None
        return round(100.0 / self.speed, 1)

    def stroke_rate(self) -> float:
        """当前划频（次 / 分钟）。"""
        dps = C.STROKES[self.stroke]["dps"]
        return round(self.speed * 60.0 / dps, 1)

    def lane_pos(self) -> tuple:
        """泳道内的归一化位置 (0~1) 与朝向 (-1 出发 / 1 回程)。"""
        L = C.POOL_LENGTH_M
        pos = self.distance % (2 * L)
        if pos <= L:
            return round(pos / L, 4), 1
        return round((2 * L - pos) / L, 4), -1

    def stroke_distribution(self) -> Dict[str, float]:
        total = sum(self.stroke_seconds.values()) or 1.0
        return {k: round(v / total * 100.0, 1) for k, v in self.stroke_seconds.items()}

    def snapshot(self) -> dict:
        pos, direction = self.lane_pos()
        hr_pct = round(self.hr / self.cfg.max_hr, 3)
        dps = C.STROKES[self.stroke]["dps"]
        return {
            "id": self.cfg.athlete_id,
            "name": self.cfg.name,
            "team": self.cfg.team,
            "lane": self.cfg.lane,
            "avatar_hue": self.cfg.avatar_hue,
            "stroke": self.stroke,
            "stroke_cn": C.STROKES[self.stroke]["cn"],
            "stroke_color": C.STROKES[self.stroke]["color"],
            "speed": round(self.speed, 2),
            "pace_100": self.pace_100(),
            "stroke_rate": self.stroke_rate(),
            "swolf": round((C.POOL_LENGTH_M / max(self.speed, 0.1)) + (C.POOL_LENGTH_M / dps), 1),
            "hr": int(round(self.hr)),
            "hr_pct": hr_pct,
            "hr_max": self.cfg.max_hr,
            "distance": int(self.distance),
            "laps": self.lap_index,
            "lane_pos": pos,
            "direction": direction,
            "status": self.status,
            "fatigue": round(self.fatigue, 3),
            "underwater_s": round(self.underwater_s, 1),
            "base_pace_100": self.cfg.base_pace_100,
            "trend": {
                "hr": list(self.hr_trend),
                "pace": list(self.pace_trend),
                "stroke_rate": list(self.sr_trend),
            },
            "stroke_dist": self.stroke_distribution(),
        }


# --------------------------------------------------------------------------
# 引擎
# --------------------------------------------------------------------------
class Engine:
    """单例式实时引擎：后台线程按 TICK_SECONDS 推进并广播。"""

    def __init__(self) -> None:
        self.rng = random.Random(20261223)
        self._lock = threading.RLock()
        self._subs: List["queue.Queue"] = []
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._alert_seq = 0
        self._last_alert: Dict[tuple, float] = {}
        self._next_auto_event = time.time() + self.rng.uniform(
            C.AUTO_EVENT_MIN_GAP_S, C.AUTO_EVENT_MAX_GAP_S
        )
        self.reset()

    # ------------------------------------------------------------------
    def reset(self) -> None:
        with self._lock:
            self.athletes: Dict[str, AthleteRuntime] = {
                a.athlete_id: AthleteRuntime(a, random.Random(self.rng.random() * 1e9))
                for a in C.ATHLETES
            }
            self.alerts: deque = deque(maxlen=120)
            self.t0 = time.time()
            self.seq = 0
            self.elapsed = 0.0
            self._alert_seq = 0
            self._last_alert.clear()

    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="swim-engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        next_at = time.monotonic()
        while not self._stop.is_set():
            dt = C.TICK_SECONDS
            with self._lock:
                for a in self.athletes.values():
                    a.tick(dt)
                self._scan_alerts()
                if C.AUTO_EVENT_ENABLED:
                    self._maybe_auto_event()
                self.elapsed = time.time() - self.t0
                self.seq += 1
                frame = self._build_frame()
            self._broadcast(frame)
            next_at += dt
            sleep = max(0.0, next_at - time.monotonic())
            if sleep > 0:
                time.sleep(sleep)
            else:
                next_at = time.monotonic()   # 落后太多则重新对时，避免追赶爆帧

    # ------------------------------------------------------------------
    # 订阅 / 广播
    # ------------------------------------------------------------------
    def register_subscriber(self):
        import queue
        q: "queue.Queue" = queue.Queue(maxsize=8)
        with self._lock:
            self._subs.append(q)
        return q

    def unregister_subscriber(self, q) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def _broadcast(self, frame: dict) -> None:
        import queue as _q
        with self._lock:
            subs = list(self._subs)
        dead = []
        for q in subs:
            try:
                q.put_nowait(frame)
            except _q.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(frame)
                except Exception:
                    dead.append(q)
            except Exception:
                dead.append(q)
        for q in dead:
            self.unregister_subscriber(q)

    # ------------------------------------------------------------------
    # 告警扫描
    # ------------------------------------------------------------------
    def _scan_alerts(self) -> None:
        now = time.time()
        for a in self.athletes.values():
            hr = a.hr
            checks = []

            if a.underwater_s >= C.UNDERWATER_DANGER_S:
                checks.append(("underwater", "critical",
                               f"水下停留 {a.underwater_s:.0f}s，超过 {C.UNDERWATER_DANGER_S}s 阈值，请立即确认",
                               round(a.underwater_s, 1), "s"))
            elif a.underwater_s >= C.UNDERWATER_NOTICE_S:
                checks.append(("underwater_notice", "warning",
                               f"水下停留 {a.underwater_s:.0f}s，注意观察",
                               round(a.underwater_s, 1), "s"))

            if hr >= a.cfg.max_hr * C.HR_CRIT_RATIO:
                checks.append(("hr_critical", "critical",
                               f"心率 {hr:.0f}bpm，达最大心率 {hr / a.cfg.max_hr * 100:.0f}%，需降强度",
                               int(hr), "bpm"))
            elif hr >= a.cfg.max_hr * C.HR_WARN_RATIO:
                checks.append(("hr_warning", "warning",
                               f"心率 {hr:.0f}bpm，进入极限强度区",
                               int(hr), "bpm"))

            if a.status == "stall":
                checks.append(("stall", "warning",
                               f"划频降至 {a.stroke_rate():.0f} 次/分，疑似技术动作中断",
                               a.stroke_rate(), "spm"))

            pace = a.pace_100()
            target_pace = a.cfg.base_pace_100 / max(a.cfg.effort, 0.1)   # 本课目标配速
            # 仅在正常训练状态下评估配速，避免水下/停滞时重复告警
            if a.status == "swimming" and pace and pace > target_pace * C.PACE_SLOW_RATIO:
                checks.append(("pace_drop", "info",
                               f"配速 {pace:.1f}s/100m，慢于本课目标 {(pace / target_pace - 1) * 100:.0f}%",
                               pace, "s/100m"))

            for atype, level, msg, value, unit in checks:
                key = (a.cfg.athlete_id, atype)
                last = self._last_alert.get(key, 0.0)
                if now - last < C.ALERT_COOLDOWN_S:
                    continue
                self._last_alert[key] = now
                self._alert_seq += 1
                self.alerts.appendleft({
                    "id": self._alert_seq,
                    "epoch": now,
                    "ts": datetime.now().strftime("%H:%M:%S"),
                    "athlete_id": a.cfg.athlete_id,
                    "name": a.cfg.name,
                    "lane": a.cfg.lane,
                    "level": level,
                    "type": atype,
                    "type_cn": C.ALERT_TYPES.get(atype, {}).get("cn", atype),
                    "message": msg,
                    "value": value,
                    "unit": unit,
                })

    # ------------------------------------------------------------------
    # 自动演示事件
    # ------------------------------------------------------------------
    def _maybe_auto_event(self) -> None:
        if time.time() < self._next_auto_event:
            return
        self._next_auto_event = time.time() + self.rng.uniform(
            C.AUTO_EVENT_MIN_GAP_S, C.AUTO_EVENT_MAX_GAP_S
        )
        pool = list(self.athletes.values())
        if not pool:
            return
        target = self.rng.choice(pool)
        kind = self.rng.choices(
            ["hr_spike", "underwater", "stall", "fatigue"],
            weights=[0.34, 0.22, 0.24, 0.20],
        )[0]
        self._apply_event(target, kind)

    def _apply_event(self, a: AthleteRuntime, kind: str) -> None:
        if kind == "hr_spike":
            a.hr_spike = 18.0
        elif kind == "underwater":
            a.force_underwater = 16.0
            a.underwater_s = max(a.underwater_s, 0.1)
        elif kind == "stall":
            a.stall_left = 12.0
        elif kind == "fatigue":
            a.fatigue = min(0.62, a.fatigue + 0.18)
        elif kind == "recover":
            a.force_underwater = 0.0
            a.stall_left = 0.0
            a.hr_spike = 0.0
            a.underwater_s = 0.0
            a.fatigue = max(0.0, a.fatigue - 0.2)

    def inject(self, athlete_id: str, kind: str) -> bool:
        with self._lock:
            a = self.athletes.get(athlete_id)
            if not a:
                return False
            self._apply_event(a, kind)
            if kind != "recover":
                key = (athlete_id, {"hr_spike": "hr_warning",
                                    "underwater": "underwater",
                                    "stall": "stall",
                                    "fatigue": "pace_drop"}.get(kind, kind))
                self._last_alert.pop(key, None)   # 允许事件立即触发告警
            return True

    # ------------------------------------------------------------------
    # 帧构建
    # ------------------------------------------------------------------
    def _build_frame(self) -> dict:
        snaps = sorted((a.snapshot() for a in self.athletes.values()), key=lambda s: s["lane"])
        swimming = [s for s in snaps if s["status"] == "swimming"]
        hrs = [s["hr"] for s in snaps] or [0]
        total_dist = sum(s["distance"] for s in snaps)
        # 最近 30 秒内的严重告警视为"仍在生效"
        now = time.time()
        active_critical = [
            a for a in self.alerts
            if a["level"] == "critical" and (now - a.get("epoch", 0)) <= 30
        ]
        return {
            "type": "frame",
            "seq": self.seq,
            "ts": datetime.now().strftime("%H:%M:%S"),
            "elapsed_s": int(self.elapsed),
            "summary": {
                "total": len(snaps),
                "swimming": len(swimming),
                "avg_hr": int(round(sum(hrs) / len(hrs))),
                "max_hr_now": max(hrs),
                "total_distance": total_dist,
                "alerts": len(self.alerts),
                "critical": len(active_critical),
            },
            "athletes": snaps,
            "alerts": list(self.alerts)[:40],
        }

    def snapshot(self) -> dict:
        with self._lock:
            return self._build_frame()

    def athlete_laps(self, athlete_id: str) -> List[dict]:
        with self._lock:
            a = self.athletes.get(athlete_id)
            return list(reversed(a.laps[-30:])) if a else []
