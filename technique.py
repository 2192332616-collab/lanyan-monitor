# -*- coding: utf-8 -*-
"""
游泳实时监测系统 —— 单人技术动作分析模型
==========================================
面向单个运动员的精细技术诊断，输出：

  六项技术参数：泳姿发力、划臂角度、夹肘幅度、收腿范围、蹬夹轨迹、手腿时序
  六类问题诊断：抱水与夹肘力量欠缺、腿部力量不足、蹬夹无力、换气身体下沉、
                手腿时序紊乱、划臂幅度不足

数据来源
--------
真实部署时，本模块输入为 4~6 个 IMU 惯性节点（双腕、双踝、骶骨）
+ 池边视频姿态估计。当前以「相位驱动 + 个体技术特征」生成同结构信号，
对外字段与真机一致，替换 `_step()` 的取值来源即可接入。

信号规格：20 Hz 采样，保留最近 5 秒（100 点），8 个通道。

建模约定
--------
每名运动员持有 8 个技术特征值 traits（0~100），再线性映射为物理量
（关节角、力量、相位偏差），由物理量与参考区间比较得出评分与诊断。
这样波形、数值、结论三者始终自洽。
"""

from __future__ import annotations

import math
import random
import threading
import time
from collections import deque
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import config as C

# --------------------------------------------------------------------------
# 采样参数
# --------------------------------------------------------------------------
SAMPLE_HZ = 20
WINDOW_S = 5.0
WINDOW_N = int(SAMPLE_HZ * WINDOW_S)      # 100 点

CHANNELS = ["arm_l", "arm_r", "leg_l", "leg_r", "pitch", "shoulder", "elbow", "knee"]

CHANNEL_META = {
    "arm_l":    {"cn": "左臂加速度", "unit": "m/s²", "color": "#38bdf8"},
    "arm_r":    {"cn": "右臂加速度", "unit": "m/s²", "color": "#22d3ee"},
    "leg_l":    {"cn": "左腿加速度", "unit": "m/s²", "color": "#34d399"},
    "leg_r":    {"cn": "右腿加速度", "unit": "m/s²", "color": "#a78bfa"},
    "pitch":    {"cn": "躯干俯仰",   "unit": "°",    "color": "#fb923c"},
    "shoulder": {"cn": "肩关节角",   "unit": "°",    "color": "#38bdf8"},
    "elbow":    {"cn": "肘关节角",   "unit": "°",    "color": "#f472b6"},
    "knee":     {"cn": "膝关节角",   "unit": "°",    "color": "#34d399"},
}

# 六项技术参数的元信息
METRIC_META = {
    "stroke_power":  {"name": "泳姿发力", "unit": "分",  "desc": "单划周期内手臂加速度峰值折算的推进功率指数"},
    "arm_angle":     {"name": "划臂角度", "unit": "°",   "desc": "肩关节在一个划水周期内的活动范围（入水至推水末端）"},
    "elbow_adduct":  {"name": "夹肘幅度", "unit": "°",   "desc": "抱水/内划阶段肘关节最小夹角，越小说明夹肘越紧、对水面越实"},
    "leg_range":     {"name": "收腿范围", "unit": "°",   "desc": "收腿末端膝关节最大屈曲角度，反映收腿是否充分"},
    "kick_track":    {"name": "蹬夹轨迹", "unit": "分",  "desc": "脚踝轨迹与标准「外翻—后蹬—内合」路线的贴合度"},
    "timing":        {"name": "手腿时序", "unit": "°",   "desc": "手臂发力峰值与腿部发力峰值的相位偏差，越小说明配合越紧凑"},
}

METRIC_ORDER = ["stroke_power", "arm_angle", "elbow_adduct", "leg_range", "kick_track", "timing"]


# --------------------------------------------------------------------------
# 泳姿技术模板
#   shoulder/elbow/knee：一个划水周期内的角度关键点 (相位, 角度)
#   spec：个体特征 -> 物理量的映射端点 (差, 好)
#   target：物理量的合格参考区间
# --------------------------------------------------------------------------
PROFILES: Dict[str, dict] = {
    "freestyle": {
        "cn": "自由泳", "cycle_s": 1.32,
        "shoulder": [(0.00, 168), (0.20, 150), (0.35, 110), (0.50, 50), (0.62, 32), (0.80, 100), (1.00, 168)],
        "elbow":    [(0.00, 165), (0.20, 132), (0.35, 78),  (0.50, 150), (0.62, 118), (0.80, 92), (1.00, 165)],
        "knee":     [(0.00, 12),  (0.25, 32),  (0.50, 16),  (0.75, 30),  (1.00, 12)],
        "arm_peak": 0.45, "leg_peak": 0.75, "alternate_arm": True, "alternate_leg": True,
        "spec": {"elbow": (104, 68), "arm": (90, 136), "leg": (14, 42)},
        "target": {
            "stroke_power": (72, 100), "arm_angle": (120, 138), "elbow_adduct": (66, 82),
            "leg_range": (27, 40), "kick_track": (72, 100), "timing": (0, 14),
        },
    },
    "backstroke": {
        "cn": "仰泳", "cycle_s": 1.38,
        "shoulder": [(0.00, 172), (0.18, 155), (0.34, 118), (0.50, 62), (0.64, 45), (0.82, 120), (1.00, 172)],
        "elbow":    [(0.00, 168), (0.18, 138), (0.34, 88),  (0.50, 155), (0.64, 125), (0.82, 100), (1.00, 168)],
        "knee":     [(0.00, 14),  (0.26, 36),  (0.50, 18),  (0.76, 34),  (1.00, 14)],
        "arm_peak": 0.46, "leg_peak": 0.76, "alternate_arm": True, "alternate_leg": True,
        "spec": {"elbow": (110, 78), "arm": (88, 132), "leg": (16, 44)},
        "target": {
            "stroke_power": (70, 100), "arm_angle": (116, 134), "elbow_adduct": (76, 92),
            "leg_range": (28, 42), "kick_track": (70, 100), "timing": (0, 15),
        },
    },
    "butterfly": {
        "cn": "蝶泳", "cycle_s": 1.18,
        "shoulder": [(0.00, 155), (0.15, 138), (0.30, 95), (0.45, 30), (0.60, 46), (0.78, 112), (1.00, 155)],
        "elbow":    [(0.00, 150), (0.15, 118), (0.30, 76), (0.45, 146), (0.60, 132), (0.78, 102), (1.00, 150)],
        "knee":     [(0.00, 20), (0.12, 56), (0.26, 24), (0.50, 20), (0.62, 56), (0.76, 24), (1.00, 18)],
        "arm_peak": 0.42, "leg_peak": 0.62, "alternate_arm": False, "alternate_leg": False,
        "spec": {"elbow": (102, 66), "arm": (92, 140), "leg": (26, 58)},
        "target": {
            "stroke_power": (74, 100), "arm_angle": (120, 140), "elbow_adduct": (66, 80),
            "leg_range": (34, 52), "kick_track": (72, 100), "timing": (0, 12),
        },
    },
    "breaststroke": {
        "cn": "蛙泳", "cycle_s": 1.72,
        "shoulder": [(0.00, 176), (0.16, 160), (0.31, 106), (0.45, 56), (0.60, 92), (0.76, 152), (1.00, 176)],
        "elbow":    [(0.00, 172), (0.16, 156), (0.31, 96), (0.45, 54), (0.60, 132), (0.76, 162), (1.00, 172)],
        "knee":     [(0.00, 8), (0.24, 16), (0.46, 116), (0.56, 132), (0.70, 58), (0.86, 14), (1.00, 8)],
        "arm_peak": 0.42, "leg_peak": 0.70, "alternate_arm": False, "alternate_leg": False,
        "spec": {"elbow": (94, 54), "arm": (90, 134), "leg": (76, 128)},
        "target": {
            "stroke_power": (70, 100), "arm_angle": (118, 136), "elbow_adduct": (54, 70),
            "leg_range": (104, 126), "kick_track": (75, 100), "timing": (0, 16),
        },
    },
}


# --------------------------------------------------------------------------
# 数值工具
# --------------------------------------------------------------------------
def _curve_at(curve: List[Tuple[float, float]], p: float) -> float:
    """在关键点上做 smoothstep 插值。"""
    p = p % 1.0
    for i in range(len(curve) - 1):
        p0, v0 = curve[i]
        p1, v1 = curve[i + 1]
        if p0 <= p <= p1:
            if p1 - p0 < 1e-9:
                return v0
            t = (p - p0) / (p1 - p0)
            t = t * t * (3.0 - 2.0 * t)
            return v0 + (v1 - v0) * t
    return curve[-1][1]


def _pulse(p: float, center: float, width: float) -> float:
    """循环高斯脉冲，模拟发力包络。"""
    d = (p - center + 0.5) % 1.0 - 0.5
    return math.exp(-(d / width) ** 2)


def _lerp(bad: float, good: float, trait: float) -> float:
    """把 0~100 的技术特征线性映射到物理量（trait 越高越接近 good）。"""
    return bad + (good - bad) * (max(0.0, min(100.0, trait)) / 100.0)


def _score(value: float, lo: float, hi: float, soft: float = 1.2) -> float:
    """区间型打分：落在 [lo, hi] 内 100 分，偏离后按 soft 倍区间宽度线性衰减。"""
    if lo <= value <= hi:
        return 100.0
    d = (lo - value) if value < lo else (value - hi)
    span = max(hi - lo, 1e-6)
    return max(0.0, 100.0 - d / (span * soft) * 100.0)


# --------------------------------------------------------------------------
# 单人技术模型
# --------------------------------------------------------------------------
class TechniqueModel:
    # 腿部力量指数的合格区间，陆上场景（动作幅度小）可由子类放宽
    LEG_IDX_RANGE = (80.0, 100.0)

    def __init__(self, cfg: C.AthleteConfig, rng: random.Random):
        self.cfg = cfg
        self.rng = rng
        self.stroke = cfg.specialty

        # ---- 个体技术特征 0~100 ----
        base = min(78.0, 46.0 + (100.0 / cfg.base_pace_100) * 14.0)
        self.traits = {
            "catch_power":  self._clamp(base + rng.uniform(-16, 12)),
            "elbow_adduct": self._clamp(base + rng.uniform(-14, 12)),
            "leg_power":    self._clamp(base + rng.uniform(-20, 8)),
            "kick_power":   self._clamp(base + rng.uniform(-18, 10)),
            "kick_range":   self._clamp(base + rng.uniform(-16, 12)),
            "timing":       self._clamp(base + rng.uniform(-16, 12)),
            "bodyline":     self._clamp(base + rng.uniform(-18, 10)),
            "arm_swing":    self._clamp(base + rng.uniform(-14, 12)),
        }
        # 每名运动员保留 1 个明显短板 + 1 个轻微短板，使诊断有指向性
        keys = list(self.traits.keys())
        main_weak = rng.choice(keys)
        self.traits[main_weak] = self._clamp(self.traits[main_weak] - rng.uniform(32, 46))
        minor = rng.choice([k for k in keys if k != main_weak])
        self.traits[minor] = self._clamp(self.traits[minor] - rng.uniform(12, 20))
        self.weak_point = main_weak

        # ---- 时序 ----
        self.t = 0.0
        self.phase = 0.0
        self.cycle_count = 0

        # ---- 环形缓冲与周期容器（必须在预填充前就绪）----
        self.buf: Dict[str, deque] = {ch: deque(maxlen=WINDOW_N) for ch in CHANNELS}
        self.cycle_feat: Dict[str, float] = {}
        self.trajectory: List[Tuple[float, float]] = []
        self._cycle_samples: Dict[str, List[float]] = {ch: [] for ch in CHANNELS}

        for _ in range(WINDOW_N):          # 预填充一个窗口，开局即有曲线
            self._step(1.0 / SAMPLE_HZ)

    @staticmethod
    def _clamp(v: float) -> float:
        return float(max(15.0, min(98.0, v)))

    @property
    def profile(self) -> dict:
        return PROFILES[self.stroke]

    def set_stroke(self, stroke: str) -> None:
        if stroke in PROFILES and stroke != self.stroke:
            self.stroke = stroke
            self._cycle_samples = {ch: [] for ch in CHANNELS}

    # ------------------------------------------------------------------
    def advance(self, dt: float) -> None:
        n = max(1, int(round(dt * SAMPLE_HZ)))
        for _ in range(n):
            self._step(1.0 / SAMPLE_HZ)

    def _step(self, h: float) -> None:
        prof = self.profile
        self.t += h
        prev_phase = self.phase
        self.phase = (self.t / prof["cycle_s"]) % 1.0
        p = self.phase
        tr = self.traits
        spec = prof["spec"]

        # ---------- 关节角 ----------
        el_tpl = prof["elbow"]
        elbow_min = _lerp(*spec["elbow"], tr["elbow_adduct"])       # 抱水段最小肘角
        elbow = _curve_at(el_tpl, p) + (elbow_min - min(v for _, v in el_tpl))

        sh_tpl = prof["shoulder"]
        sh_min = min(v for _, v in sh_tpl)
        sh_tpl_range = max(v for _, v in sh_tpl) - sh_min
        arm_range = _lerp(*spec["arm"], tr["arm_swing"])            # 肩角活动范围
        sh_gain = arm_range / sh_tpl_range if sh_tpl_range > 0 else 1.0
        shoulder = sh_min + (_curve_at(sh_tpl, p) - sh_min) * sh_gain

        kn_tpl = prof["knee"]
        kn_peak = max(v for _, v in kn_tpl)
        leg_range = _lerp(*spec["leg"], tr["kick_range"])           # 收腿末端膝角
        kn_gain = leg_range / kn_peak if kn_peak > 0 else 1.0
        knee = _curve_at(kn_tpl, p) * kn_gain

        # ---------- 发力包络 ----------
        power_gain = _lerp(0.30, 1.05, tr["catch_power"])
        leg_mix = tr["kick_power"] * 0.6 + tr["leg_power"] * 0.4
        leg_gain = _lerp(0.28, 1.05, leg_mix)
        arm_env = _pulse(p, prof["arm_peak"], 0.11) * 11.0 * power_gain
        leg_env = _pulse(p, prof["leg_peak"], 0.10) * 9.5 * leg_gain
        jitter = lambda: self.rng.uniform(-0.32, 0.32)              # noqa: E731

        if prof["alternate_arm"]:
            arm_l = arm_env + jitter()
            arm_r = _pulse(p, (prof["arm_peak"] + 0.5) % 1.0, 0.11) * 11.0 * power_gain + jitter()
        else:
            arm_l = arm_env + jitter()
            arm_r = arm_env + jitter()

        if prof["alternate_leg"]:
            leg_l = leg_env + jitter()
            leg_r = _pulse(p, (prof["leg_peak"] + 0.5) % 1.0, 0.10) * 9.5 * leg_gain
        else:
            leg_l = leg_env + jitter()
            leg_r = leg_env

        # ---------- 躯干俯仰（换气下沉）----------
        sink = _lerp(7.6, 1.8, tr["bodyline"])                      # 峰谷差目标
        breath = _pulse(p, 0.60, 0.13) * sink * 0.82 - _pulse(p, 0.30, 0.18) * sink * 0.18
        pitch = math.sin(p * 2 * math.pi) * 0.9 + breath + self.rng.uniform(-0.15, 0.15)

        # ---------- 写入通道 ----------
        vals = {"arm_l": arm_l, "arm_r": arm_r, "leg_l": leg_l, "leg_r": leg_r,
                "pitch": pitch, "shoulder": shoulder, "elbow": elbow, "knee": knee}
        for ch, v in vals.items():
            self.buf[ch].append(round(v, 2))
            self._cycle_samples[ch].append(v)

        # ---------- 周期结算 ----------
        if p < prev_phase:                 # 相位回绕 = 完成一个划水周期
            self._close_cycle()

    # ------------------------------------------------------------------
    def _close_cycle(self) -> None:
        """从本周期采样中提取技术特征，形成指标与诊断依据。"""
        s = self._cycle_samples
        if len(s["elbow"]) < 8:
            return
        tr = self.traits

        stroke_power = (max(s["arm_l"]) / 11.55) * 100.0
        arm_angle = max(s["shoulder"]) - min(s["shoulder"])
        elbow_adduct = min(s["elbow"])
        leg_range = max(s["knee"])
        kick_force = max(max(s["leg_l"]), max(s["leg_r"]))
        body_sink = max(s["pitch"]) - min(s["pitch"])
        kick_mix = tr["kick_power"] * 0.55 + tr["kick_range"] * 0.45
        kick_track = _lerp(38.0, 96.0, kick_mix) + self.rng.uniform(-3.0, 3.0)
        timing_dev = _lerp(30.0, 3.0, tr["timing"])

        self.cycle_feat = {
            "stroke_power": round(min(100.0, max(0.0, stroke_power)), 1),
            "arm_angle": round(arm_angle, 1),
            "elbow_adduct": round(elbow_adduct, 1),
            "leg_range": round(leg_range, 1),
            "kick_track": round(min(100.0, max(0.0, kick_track)), 1),
            "timing": round(timing_dev, 1),
            "kick_force": round(kick_force, 2),
            "body_sink": round(body_sink, 2),
        }
        self.trajectory = self._build_trajectory()
        self._cycle_samples = {ch: [] for ch in CHANNELS}
        self.cycle_count += 1

    def _build_trajectory(self) -> List[Tuple[float, float]]:
        """蹬夹轨迹：脚踝「收腿—外翻—后蹬—内合」的侧视路径（归一化坐标）。"""
        n = 12
        spread = _lerp(0.055, 0.16, self.traits["kick_range"])
        push = _lerp(0.34, 0.62, self.traits["kick_power"])
        pts = []
        for i in range(n):
            u = i / (n - 1)
            x = 0.30 + u * push + math.sin(u * math.pi) * spread
            y = 0.80 - math.sin(u * math.pi * 0.94) * (0.46 + spread)
            if u > 0.66:                       # 蹬夹末段向内合拢
                k = (u - 0.66) / 0.34
                x -= k * 0.30
                y += k * 0.16
            pts.append((round(min(0.97, max(0.03, x)), 3),
                        round(min(0.97, max(0.03, y)), 3)))
        return pts

    # ------------------------------------------------------------------
    # 指标与诊断
    # ------------------------------------------------------------------
    def _metric_rows(self) -> List[dict]:
        tgt = self.profile["target"]
        feat = self.cycle_feat or {}
        rows = []

        for key in METRIC_ORDER:
            meta = METRIC_META[key]
            value = feat.get(key, 0.0)
            lo, hi = tgt[key]
            sc = _score(value, lo, hi)
            rows.append({
                "key": key, "name": meta["name"], "unit": meta["unit"], "desc": meta["desc"],
                "value": round(value, 1),
                "display": ("{:.0f}".format(value) if meta["unit"] == "分" else "{:.1f}".format(value)),
                "target": [lo, hi],
                "score": round(sc, 0),
                "level": "good" if sc >= 82 else ("warn" if sc >= 58 else "bad"),
            })
        return rows

    def _diagnoses(self) -> List[dict]:
        feat = self.cycle_feat or {}
        tgt = self.profile["target"]
        tr = self.traits
        out = []

        def add(key, name, score, evidence, advice):
            status = "ok" if score >= 82 else ("warn" if score >= 58 else "bad")
            out.append({"key": key, "name": name, "score": round(score, 0),
                        "status": status, "evidence": evidence, "advice": advice})

        g = lambda k: feat.get(k, 0.0)                              # noqa: E731

        # 1) 抱水与夹肘力量欠缺 —— 取推进功率与夹肘角两项中较差者
        s1 = min(_score(g("stroke_power"), *tgt["stroke_power"]),
                 _score(g("elbow_adduct"), *tgt["elbow_adduct"]))
        add("catch_weak", "抱水与夹肘力量欠缺", s1,
            f"抱水段肘关节最小夹角 {g('elbow_adduct'):.0f}°、推进功率指数 {g('stroke_power'):.0f}；"
            f"参考区间 {tgt['elbow_adduct'][0]:.0f}–{tgt['elbow_adduct'][1]:.0f}° / "
            f"{tgt['stroke_power'][0]:.0f} 分以上",
            "强化高肘抱水：陆上用弹力带做「划船—内收」抗阻，水中用划手掌做 25m 抓水专项，"
            "重点体会掌心压水、肘高于手，避免「拖肘」。")

        # 2) 腿部力量不足
        leg_idx = min(100.0, g("kick_force") / 9.5 * 100.0)
        s2 = _score(leg_idx, *self.LEG_IDX_RANGE)
        add("leg_weak", "腿部力量不足", s2,
            f"打腿/蹬腿加速度峰值 {g('kick_force'):.2f} m/s²，折算力量指数 {leg_idx:.0f}（参考 80 以上）；"
            f"其中蹬夹爆发贡献 {tr['kick_power']:.0f}、基础力量贡献 {tr['leg_power']:.0f}",
            "增加陆上深蹲、腿举与水中扶板打腿量；每周 2 次 8×25m 全力打腿，"
            "组间充分休息以保证每趟质量。")

        # 3) 蹬夹无力
        s3 = min(_score(g("kick_track"), *tgt["kick_track"]),
                 _score(g("leg_range"), *tgt["leg_range"]))
        add("kick_weak", "蹬夹无力", s3,
            f"蹬夹轨迹贴合度 {g('kick_track'):.0f} 分，收腿末端膝角 {g('leg_range'):.0f}°"
            f"（参考 {tgt['leg_range'][0]:.0f}–{tgt['leg_range'][1]:.0f}°）",
            "先解决收腿不足：做「收—翻—蹬—夹」分解练习，脚掌外翻对准水，"
            "蹬夹末端双腿并拢滑行 2 秒，体会向内合拢的推进感。")

        # 4) 换气身体下沉
        s4 = _score(g("body_sink"), 0.0, 3.5)
        add("breath_sink", "换气身体下沉", s4,
            f"换气阶段躯干俯仰波动 {g('body_sink'):.1f}°，波动越大说明换气时抬头抬身越明显",
            "加强核心与流线：戴呼吸管做不换气划水建立身体位置；换气时保持一侧肩髋同面，"
            "只转头不抬身，减少「抬头换气」带来的下沉。")

        # 5) 手腿时序紊乱
        s5 = _score(g("timing"), *tgt["timing"])
        add("timing_off", "手腿时序紊乱", s5,
            f"手臂与腿部发力峰值相位偏差 {g('timing'):.0f}°（参考 ≤ {tgt['timing'][1]:.0f}°）",
            "用节拍器做配合节奏训练：蛙泳按「划手—收手—收腿—蹬夹—滑行」分解，"
            "避免手腿同时发力互相抵消推进力。")

        # 6) 划臂幅度不足
        s6 = _score(g("arm_angle"), *tgt["arm_angle"])
        add("arm_narrow", "划臂幅度不足", s6,
            f"肩关节活动范围 {g('arm_angle'):.0f}°"
            f"（参考 {tgt['arm_angle'][0]:.0f}–{tgt['arm_angle'][1]:.0f}°）",
            "改善肩部柔韧与推进路线：做前伸—推水全程划臂，推水末端贴紧大腿，"
            "避免「半程划水」损失推进力。")

        return out

    # ------------------------------------------------------------------
    def frame(self) -> dict:
        metrics = self._metric_rows()
        diags = self._diagnoses()
        prof = self.profile
        return {
            "type": "technique",
            "ts": datetime.now().strftime("%H:%M:%S"),
            "athlete": {"id": self.cfg.athlete_id, "name": self.cfg.name, "team": self.cfg.team,
                        "lane": self.cfg.lane, "stroke": self.stroke, "stroke_cn": prof["cn"]},
            "window": {"hz": SAMPLE_HZ, "n": WINDOW_N, "seconds": WINDOW_S},
            "channels": {ch: list(self.buf[ch]) for ch in CHANNELS},
            "channel_meta": CHANNEL_META,
            "metrics": metrics,
            "diagnoses": diags,
            "radar": [{"key": m["key"], "name": m["name"], "score": m["score"]} for m in metrics],
            "cycle": {"cycle_s": prof["cycle_s"], "phase": round(self.phase, 3),
                      "count": self.cycle_count},
            "trajectory": self.trajectory,
            "summary": {
                "score": round(sum(m["score"] for m in metrics) / max(len(metrics), 1)),
                "bad": sum(1 for d in diags if d["status"] == "bad"),
                "warn": sum(1 for d in diags if d["status"] == "warn"),
            },
        }


# --------------------------------------------------------------------------
# 调度器
# --------------------------------------------------------------------------
class TechniqueHub:
    """以 20Hz 推进全部运动员的技术模型，并与主引擎同步当前泳姿。"""

    def __init__(self) -> None:
        self.rng = random.Random(20261224)
        self.models: Dict[str, TechniqueModel] = {
            a.athlete_id: TechniqueModel(a, random.Random(self.rng.random() * 1e9))
            for a in C.ATHLETES
        }
        self._engine = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def attach_engine(self, engine) -> None:
        self._engine = engine

    def get(self, athlete_id: str) -> Optional[TechniqueModel]:
        return self.models.get(athlete_id)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="technique", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        next_t = time.monotonic()
        last_sync = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now - last_sync > 1.0:
                self._sync_stroke()
                last_sync = now
            for m in self.models.values():
                m.advance(0.05)
            next_t += 0.05
            gap = next_t - time.monotonic()
            if gap > 0:
                time.sleep(gap)
            else:
                next_t = time.monotonic()

    def _sync_stroke(self) -> None:
        if not self._engine:
            return
        try:
            for a in self._engine.snapshot().get("athletes", []):
                m = self.models.get(a["id"])
                if m:
                    m.set_stroke(a["stroke"])
        except Exception:
            pass
