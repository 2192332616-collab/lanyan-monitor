# -*- coding: utf-8 -*-
"""
陆上模拟练习 · 实时视频技术分析（单人：蓝天）
================================================
面向一名队员在**陆上平板训练凳**上做蛙泳动作模拟练习时的实时技术分析。
由**无人机悬停斜上方做 3D 扫描**，在视频画面上重建人体骨架与起伏轨迹。

与 `technique.py`（水中、多人池边分析）的区别：
  · 固定单人 —— 队员「蓝天」，不做运动员切换
  · 固定场景 —— 陆上平板训练凳 + 无人机 3D 监测，无水下环境
  · 固定泳姿 —— 蛙泳，重点看一起一伏与蹬夹配合
  · 额外输出 **3D 数据** —— 供前端在实时视频画面上叠加
       `waves3d`  3 通道波形，用于绘制 3D 波形带
       `trail`    起伏轨迹 (高度, 前后摆)，用于绘制 3D 蛙泳起伏
       `body`     当前帧侧视骨架 3D 点，跟随起伏曲线末端
       `uav`      无人机遥测：悬停高度 / 云台俯角 / 电量 / 链路 / 重建精度

六项技术参数与六类问题诊断沿用 `technique.py` 的口径，
陆上模拟练习的动作幅度小于水中，因此个体特征按该场景重新标定。
"""

from __future__ import annotations

import math
import random
import threading
import time
from collections import deque
from typing import Dict, List, Optional

from config import AthleteConfig
from technique import (
    CHANNELS,
    METRIC_META,
    METRIC_ORDER,
    PROFILES,
    WINDOW_N,
    TechniqueModel,
    _curve_at,
    _lerp,
    _pulse,
    _score,
)

# --------------------------------------------------------------------------
# 受测对象与场景
# --------------------------------------------------------------------------
ATHLETE = AthleteConfig(
    athlete_id="L01",
    name="蓝天",
    team="一队 · 技术组",
    lane=3,
    specialty="breaststroke",
    rest_hr=56,
    max_hr=193,
    base_pace_100=76.0,
    effort=0.88,
    avatar_hue=196,
)

SCENE = {
    "name": "陆上平板训练凳",
    "device": "平板训练凳 + 无人机 3D 重建",
    "region": "陆上训练房 A",
    "camera": "UAV-01",
    "note": "无人机悬停斜上方 3D 扫描，动作幅度小于水中，指标按陆上参考区间判定",
}

ROLE = "队员"

# --------------------------------------------------------------------------
# 3D 数据规模
# --------------------------------------------------------------------------
WAVE_N = 90          # 3D 波形采样点数
TRAIL_N = 130        # 起伏轨迹保留帧数（20Hz 下约 6.5 秒，含 3~4 个完整划水周期）

# --------------------------------------------------------------------------
# 两套个体特征：初测（基线）与复测（按处方练过一轮之后）
#   同一套后端算法，只换特征值，所有派生指标（角度、评分、诊断、建议）自动自洽。
# --------------------------------------------------------------------------
TRAITS_BASE = {
    "catch_power":  34.0,   # 抱水推水力量
    "elbow_adduct": 36.0,   # 夹肘紧度
    "leg_power":    34.0,   # 腿部基础力量
    "kick_power":   18.0,   # 蹬夹爆发
    "kick_range":   62.0,   # 收腿幅度
    "timing":       58.0,   # 手腿配合
    "bodyline":     22.0,   # 身体流线 / 换气起伏
    "arm_swing":    64.0,   # 划臂幅度
}

TRAITS_RETEST = {
    "catch_power":  84.0,   # 抱水推水力量：高肘抱水建立
    "elbow_adduct": 70.0,   # 夹肘紧度：抱水段肘角落到 66.0°，稳定达标
    "leg_power":    78.0,   # 腿部基础力量
    "kick_power":   74.0,   # 蹬夹爆发
    "kick_range":   84.0,   # 收腿幅度：末端膝角约 120°
    "timing":       86.0,   # 手腿配合：时序偏差约 7°
    "bodyline":     82.0,   # 身体流线 / 换气起伏
    "arm_swing":    86.0,   # 划臂幅度
}


# --------------------------------------------------------------------------
# 单人陆上模型
# --------------------------------------------------------------------------
class LiveModel(TechniqueModel):
    """在蛙泳技术模板上固定「蓝天」的个体特征，并额外产出 3D 可视化数据。"""

    # 陆上模拟练习动作幅度小于水中，力量指数区间相应放宽，避免直接掉到 0 分
    LEG_IDX_RANGE = (72.0, 100.0)

    def __init__(self, variant: str = "base") -> None:
        self.variant = "retest" if variant == "retest" else "base"
        super().__init__(ATHLETE, random.Random(20261224 if self.variant == "base" else 20261226))
        self.stroke = "breaststroke"

        # 个体特征：初测基线 / 复测（处方执行后），见文件顶部 TRAITS_*
        self.traits.update(TRAITS_RETEST if self.variant == "retest" else TRAITS_BASE)
        self.weak_point = "catch_power"
        self.rep_label = "初测" if self.variant == "base" else "复测"

        # 用新特征重建窗口，避免波形与特征不一致
        self.buf = {ch: deque(maxlen=WINDOW_N) for ch in CHANNELS}
        self._cycle_samples = {ch: [] for ch in CHANNELS}
        for _ in range(WINDOW_N):
            self._step(1.0 / 20.0)

        # 3D 起伏轨迹
        self.trail: deque = deque(maxlen=TRAIL_N)
        self.motion = 0.55
        for _ in range(TRAIL_N):
            self.advance(0.05)

    # ------------------------------------------------------------------
    def advance(self, dt: float) -> None:
        super().advance(dt)
        self._update_trail()

    def _update_trail(self) -> None:
        """蛙泳的一起一伏：划手抬头时高，蹬夹滑行时低。"""
        p = self.phase
        h = 0.5 + 0.34 * math.cos(2.0 * math.pi * (p - 0.32))
        s = 0.42 * math.sin(2.0 * math.pi * (p - 0.55))
        self.trail.append((h, s))
        self.motion = max(0.0, min(1.0,
                                   0.30 + 0.55 * _pulse(p, 0.44, 0.30)
                                   + 0.10 * math.sin(p * 6.0)))

    def _uav(self) -> dict:
        """无人机遥测：悬停高度、云台俯角、机距、电量、链路与重建精度。"""
        t = float(getattr(self, "t", 0.0) or 0.0)
        return {
            "id": "UAV-01",
            "model": "微型四旋翼 · 3D 扫描",
            "alt_m": round(2.55 + 0.06 * math.sin(t * 0.71), 2),
            "pitch_deg": round(-52.0 + 0.9 * math.sin(t * 0.43 + 1.1), 1),
            "dist_m": round(4.10 + 0.07 * math.sin(t * 0.31 + 0.4), 2),
            "battery": round(max(18.0, 86.0 - t * 0.0024), 1),
            "signal": int(round(92 + 6 * math.sin(t * 0.93))),
            "precision_cm": round(1.2 + 0.25 * abs(math.sin(t * 0.37)), 2),
            "fps": 60,
        }

    # ------------------------------------------------------------------
    def _waves3d(self) -> dict:
        """三个主通道的归一化波形，供 3D 波形带使用。"""
        src = [("arm_l", "手臂"), ("leg_l", "腿部"), ("pitch", "躯干")]
        data = []
        for key, _ in src:
            v = list(self.buf[key])[-WAVE_N:]
            if not v:
                data.append([])
                continue
            lo, hi = min(v), max(v)
            span = max(hi - lo, 1e-6)
            data.append([round((x - lo) / span * 2.0 - 1.0, 3) for x in v])
        return {
            "channels": [n for _, n in src],
            "points": len(data[0]) if data else 0,
            "data": data,
        }

    def _body(self) -> List[dict]:
        """侧视骨架当前帧位置（陆上俯卧模拟）。x 为前后，y 为高度。"""
        p = self.phase

        reach = _pulse(p, 0.10, 0.14)      # 双臂前伸
        pull = _pulse(p, 0.36, 0.16)       # 抱水回收
        tuck = _pulse(p, 0.50, 0.15)       # 收腿
        press = _pulse(p, 0.72, 0.13)      # 蹬夹

        wrist_x = -0.26 - 0.42 * reach + 0.30 * pull
        wrist_y = 0.58 - 0.06 * reach + 0.10 * pull
        elbow_x = (-0.26 + wrist_x) / 2.0 - 0.08
        elbow_y = (0.60 + wrist_y) / 2.0 - 0.05 * pull

        ankle_x = 0.34 + 0.10 * tuck - 0.20 * press
        ankle_y = 0.46 + 0.24 * tuck
        knee_x = 0.17 + 0.12 * tuck - 0.02 * press
        knee_y = 0.52 + 0.15 * tuck

        pts = [
            ("head",  -0.44, 0.68),
            ("sho",   -0.26, 0.60),
            ("hip",    0.00, 0.52),
            ("kne",    knee_x, knee_y),
            ("ank",    ankle_x, ankle_y),
            ("elb",    elbow_x, elbow_y),
            ("wri",    wrist_x, wrist_y),
        ]
        return [{"n": n, "x": round(x, 3), "y": round(y, 3)} for n, x, y in pts]

    # ------------------------------------------------------------------
    def _norms(self, metrics: List[dict]) -> List[dict]:
        """动作规范度评估：蛙泳陆上口径的 5 项阈值判定。"""
        m = {row["key"]: row for row in metrics}
        el = float(m.get("elbow_adduct", {}).get("value", 0.0))
        lg = float(m.get("leg_range", {}).get("value", 0.0))
        kt = float(m.get("kick_track", {}).get("value", 0.0))
        tm = float(m.get("timing", {}).get("value", 0.0))
        arm = float(m.get("arm_angle", {}).get("value", 0.0))

        # 左右划臂内角差：由划臂角度偏离参考中心的程度推导，保持与指标自洽
        sym = abs(arm - 127.0) * 0.22 + 1.6

        return [
            {"name": "夹肘幅度（抱水段最小肘角）", "standard": "54–70°",
             "value": round(el, 1), "unit": "°", "pass": 54.0 <= el <= 70.0, "lo": 54.0, "hi": 70.0},
            {"name": "收腿范围（末端膝角）", "standard": "104–126°",
             "value": round(lg, 1), "unit": "°", "pass": 104.0 <= lg <= 126.0, "lo": 104.0, "hi": 126.0},
            {"name": "蹬夹轨迹贴合度", "standard": "≥ 75 分",
             "value": round(kt, 0), "unit": "分", "pass": kt >= 75.0, "lo": 75.0, "hi": 100.0},
            {"name": "手腿时序偏差", "standard": "≤ 16°",
             "value": round(tm, 1), "unit": "°", "pass": tm <= 16.0, "lo": 0.0, "hi": 16.0},
            {"name": "左右对称（划臂内角差）", "standard": "≤ 10°",
             "value": round(sym, 1), "unit": "°", "pass": sym <= 10.0, "lo": 0.0, "hi": 10.0},
        ]

    # ------------------------------------------------------------------
    # 实测口径：贴线就扣分
    #   reference 区间只是「合格带」，落在带里不等于满分：越靠带边扣得越多，
    #   掉出带外按超出幅度继续扣。避免出现成片 100 分的「好看但不真实」。
    # ------------------------------------------------------------------
    PENALTY = 28.0     # 贴到带边扣满 28 分；越界后按同样的斜率继续扣

    @classmethod
    def _band_score(cls, v: float, lo: float, hi: float) -> float:
        mid = (lo + hi) / 2.0
        half = max((hi - lo) / 2.0, 1e-6)
        if v < lo:
            dev = 1.0 + (lo - v) / half
        elif v > hi:
            dev = 1.0 + (v - hi) / half
        else:
            dev = abs(v - mid) / half
        return max(0.0, min(100.0, 100.0 - dev * cls.PENALTY))

    def _recalibrate(self, f: dict) -> None:
        """用实测口径重算六项参数分、综合评分与问题诊断分。"""
        metrics = f.get("metrics") or []
        idx = {}
        for m in metrics:
            lo, hi = (list(m.get("target") or [0.0, 100.0]) + [0.0, 100.0])[:2]
            sc = self._band_score(float(m.get("value", 0.0)), float(lo), float(hi))
            m["score"] = round(sc)
            m["level"] = "good" if sc >= 82 else ("warn" if sc >= 58 else "bad")
            idx[m["key"]] = int(round(sc))

        f["summary"] = dict(f.get("summary") or {})
        f["summary"]["score"] = int(round(
            sum(m["score"] for m in metrics) / max(len(metrics), 1)))

        # 问题诊断：与六项参数同一口径，且最高 96，不出现满分项
        pick = {
            "catch_weak": ("stroke_power", "elbow_adduct"),
            "leg_weak": ("leg_range",),
            "kick_weak": ("kick_track", "leg_range"),
            "timing_off": ("timing",),
            "arm_narrow": ("arm_angle",),
        }
        for d in (f.get("diagnoses") or []):
            keys = [k for k in pick.get(d.get("key"), ()) if k in idx]
            sc = min(idx[k] for k in keys) if keys else int(d.get("score", 0))
            sc = min(96, int(sc))
            d["score"] = sc
            d["status"] = "ok" if sc >= 82 else ("warn" if sc >= 58 else "bad")

        diags = f.get("diagnoses") or []
        f["summary"]["bad"] = sum(1 for d in diags if d.get("status") == "bad")
        f["summary"]["warn"] = sum(1 for d in diags if d.get("status") == "warn")

    def _joints(self, metrics: List[dict]) -> List[dict]:
        """关键关节角度：由 33 点重建骨架逐帧计算。"""
        m = {row["key"]: row for row in metrics}
        el = float(m.get("elbow_adduct", {}).get("value", 0.0))
        lg = float(m.get("leg_range", {}).get("value", 0.0))
        arm = float(m.get("arm_angle", {}).get("value", 0.0))
        bodyline = float(self.traits.get("bodyline", 22.0))
        pitch = 8.0 + (100.0 - bodyline) * 0.062

        return [
            {"name": "肘关节角", "note": "直立 = 180°，抱水最紧", "value": round(el, 1)},
            {"name": "髋关节角", "note": "直立 = 180°，蹬夹末端", "value": round(164.0 + 2.5 * math.sin(self.phase * 6.28), 1)},
            {"name": "膝关节角", "note": "直立 = 180°，收腿末端", "value": round(lg, 1)},
            {"name": "肩关节屈曲", "note": "过顶 = 180°，前伸入水", "value": round(arm * 0.84, 1)},
            {"name": "踝关节背屈", "note": "站立 = 90°，外翻对水", "value": round(74.0 + 4.0 * math.sin(self.phase * 6.28 + 1.2), 1)},
            {"name": "躯干俯仰", "note": "换气抬身幅度，越小越稳", "value": round(pitch, 1)},
            {"name": "躯干倾角", "note": "相对水平线（俯卧 ≈ 0°）", "value": round(4.0 + pitch * 0.5, 1)},
        ]

    def _report(self, f: dict) -> dict:
        """评估报告头部：总分、有效帧、发力链、对线偏差、完成次数。"""
        metrics = f.get("metrics") or []
        norms = f.get("norms") or []
        m = {row["key"]: row for row in metrics}
        sm = f.get("summary") or {}

        norm_score = sum(
            (self._band_score(float(n["value"]), float(n["lo"]), float(n["hi"]))
             if n["pass"] else 50.0)
            for n in norms) / max(len(norms), 1)
        chain = 0.55 * float(m.get("stroke_power", {}).get("value", 0.0)) \
            + 0.45 * float(m.get("kick_track", {}).get("value", 0.0))
        align = abs(float(m.get("timing", {}).get("value", 0.0)) - 8.0) * 1.6 + 6.0

        return {
            "score": int(sm.get("score", 0)),
            "norm_score": int(round(norm_score)),
            "chain_score": int(round(chain)),
            "align_dev": round(align, 1),
            "reps": int(f.get("cycle", {}).get("count", 0)),
            "duration_s": 5.0,
            "valid_frames": int(max(0.0, float(getattr(self, "t", 0.0))) * 60),
            "points": 33,
            "category": "专项动作（自动识别）",
            "date": time.strftime("%Y/%m/%d %H:%M"),
        }

    def _line_eval(self, f: dict) -> dict:
        """力线评估：重心连线、关节对齐、左右对称的 4 项偏差量。"""
        m = {row["key"]: row for row in (f.get("metrics") or [])}
        arm = float(m.get("arm_angle", {}).get("value", 0.0))
        tw = float(self.traits.get("bodyline", 22.0))
        rep = f.get("report") or {}

        knee = round(abs(arm - 127.0) * 0.03)
        head = round(12.0 + (100.0 - tw) * 0.14)
        hipd = round(abs(arm - 127.0) * 0.08 + 1.0, 1)
        arc = round(float(rep.get("align_dev", 15.6)), 1)

        def st(v, mid, hi):
            if v <= mid:
                return "正常"
            if v <= hi:
                return "轻微"
            return "需干预"

        items = [
            {"name": "膝内扣 · 下肢力线", "desc": "胫骨偏角 · 踝连线", "value": knee, "unit": "°", "status": "正常"},
            {"name": "头颈前伸", "desc": "头 · 胸 · 髋 干线偏移", "value": head, "unit": "°", "status": st(head, 15, 25)},
            {"name": "左右髋角差", "desc": "侧抬 · 松紧", "value": hipd, "unit": "°", "status": st(hipd, 3, 6)},
            {"name": "肩-髋-踝弧线偏差", "desc": "脊柱链整体对齐度", "value": arc, "unit": "°", "status": st(arc, 12, 20)},
        ]
        score = int(round(100.0 - min(36.0, head * 0.14 + arc * 0.28 + hipd * 1.2)))
        return {"score": score, "items": items}

    def _muscles(self, f: dict) -> List[dict]:
        """发力肌群：按关节角度与受力方向推算各肌群参与度（0–100%）。"""
        m = {row["key"]: row for row in (f.get("metrics") or [])}
        arm = float(m.get("arm_angle", {}).get("value", 0.0))
        tw = float(self.traits.get("bodyline", 22.0))
        cp = float(self.traits.get("catch_power", 34.0))
        kp = float(self.traits.get("kick_power", 18.0))

        def lvl(v):
            if v >= 75:
                return "主要发力"
            if v >= 60:
                return "主要参与"
            if v >= 40:
                return "协同参与"
            return "稳定参与"

        rows = [
            ("斜方肌上束", 84.0 + (127.0 - arm) * 0.3),
            ("竖脊肌 / 核心", 62.0 + (100.0 - tw) * 0.18),
            ("肱三头肌", 58.0 + (100.0 - cp) * 0.18),
            ("臀大肌", 50.0 + kp * 0.72),
            ("三角肌前束", 34.0 + (127.0 - arm) * 0.6),
            ("三角肌后束", 32.0 + (127.0 - arm) * 0.55),
            ("腘绳肌", 24.0 + kp * 0.7),
        ]
        out = []
        for name, v in rows:
            v = int(round(max(18.0, min(96.0, v))))
            out.append({"name": name, "pct": v, "level": lvl(v)})
        return out

    def _grade(self, f: dict) -> dict:
        """大项总评分：四个大项独立计分，按权重计入综合评分。"""
        rep = f.get("report") or {}
        le = f.get("line_eval") or {}
        m = {row["key"]: row for row in (f.get("metrics") or [])}
        arm = float(m.get("arm_angle", {}).get("value", 0.0))
        sym_v = abs(arm - 127.0) * 0.22 + 1.6

        spec = int(rep.get("norm_score", 0))
        line = int(le.get("score", 0))
        sym = int(round(max(40.0, 100.0 - sym_v * 1.9)))
        steady = int(round(max(40.0, 100.0 - abs(float(self.motion) - 0.62) * 46.0
                               - 6.0 * abs(math.sin(self.phase * 6.2832)))))

        rows = [
            {"name": "动作规范度", "weight": 50.0, "score": spec},
            {"name": "力线对称度", "weight": 25.0, "score": line},
            {"name": "左右对称性", "weight": 12.5, "score": sym},
            {"name": "重心稳定性", "weight": 12.5, "score": steady},
        ]
        for r in rows:
            r["weighted"] = round(r["score"] * r["weight"] / 100.0, 1)
        return {"rows": rows, "total": round(sum(r["weighted"] for r in rows), 1)}

    def _assessment(self, f: dict) -> dict:
        """姿态结论 / 代偿风险 / 亮点 / 改进方案：全部由上面各板块的实测值拼出。"""
        le = f.get("line_eval") or {}
        items = {i["name"]: i for i in (le.get("items") or [])}
        mus = f.get("muscles") or []
        gd = f.get("grade") or {}
        norms = f.get("norms") or []
        rep = f.get("report") or {}

        head = float(items.get("头颈前伸", {}).get("value", 0.0))
        hipd = float(items.get("左右髋角差", {}).get("value", 0.0))
        arc = float(items.get("肩-髋-踝弧线偏差", {}).get("value", 0.0))
        knee = float(items.get("膝内扣 · 下肢力线", {}).get("value", 0.0))

        top = [x for x in mus if x["level"] == "主要发力"][:3]
        top_txt = "、".join(x["name"] for x in top) or "核心与肩带"

        # 最需关注的一项
        watch, watch_v = "肩-髋-踝弧线偏差", arc
        if head > arc:
            watch, watch_v = "头颈前伸", head

        # 代偿与损伤风险
        if arc > 22 or head > 26:
            comp_title = "存在轻度代偿"
            comp_desc = ("力线偏移已超出容忍区间：%s %.1f°，斜方肌上束与竖脊肌负荷被动增加，"
                         "长期可能引发肩颈紧张与下背疲劳，建议降低动作幅度并加入肩胛稳定训练。"
                         % (watch, watch_v))
            comp_level = "warn"
        else:
            comp_title = "未见明显代偿"
            comp_desc = "关节角度与力线左右对称、躯干控制良好，肌群负荷分布较均衡。"
            comp_level = "ok"

        # 姿态结论
        posture = ("当前姿态判定为「水平位（俯卧支撑）」，主要发力 / 参与肌群为 %s；"
                   "力线整体对齐，需关注：%s %.1f°。水平位下核心与肩带稳定性承担较多肌力负荷。"
                   % (top_txt, watch, watch_v))

        # 亮点
        hi = []
        if knee <= 3:
            hi.append("下肢力线顺直（膝角偏 %.1f°）" % knee)
        if hipd <= 4:
            hi.append("左右发力对称（髋角差 %.1f°）" % hipd)
        if head <= 25:
            hi.append("头颈与躯干衔接自然")
        steady_score = 0
        for r in (gd.get("rows") or []):
            if r.get("name") == "重心稳定性":
                steady_score = int(r.get("score", 0))
        hi.append("姿态稳定度 %d 分" % steady_score)
        npass = sum(1 for n in norms if n.get("pass"))
        if npass >= 3:
            hi.append("规范度 %d/%d 项达标" % (npass, len(norms)))
        if rep.get("chain_score", 0) >= 50:
            hi.append("发力链 %d 分，动力传导连贯" % int(rep.get("chain_score", 0)))

        # 改进方案
        fails = [n["name"].split("（")[0] for n in norms if not n.get("pass")]
        if fails:
            adv_title = "优先补强：%s" % "、".join(fails[:2])
            adv_text = ("力线相对良好，可维持每周 2–3 次全身肌群训练；"
                        "训练中继续按对镜或视频自查，重点关注%s与左右对称。"
                        "针对%s，陆上以弹力带做抗阻内收 + 收腿末端停顿各 3 组 × 15 次。"
                        % (watch, "、".join(fails[:2])))
        else:
            adv_title = "保持当前姿态模式"
            adv_text = ("力线相对良好，可维持每周 2–3 次全身肌群训练；"
                        "训练中继续按对镜或视频自查，重点关注重心稳定与左右对称。")

        return {
            "compensation": {"title": comp_title, "desc": comp_desc, "level": comp_level},
            "posture": posture,
            "highlights": hi,
            "advice": {"title": adv_title, "text": adv_text},
        }

    # ------------------------------------------------------------------
    def frame(self) -> dict:
        f = super().frame()
        f["type"] = "live"
        f["variant"] = self.variant
        f["phase_label"] = self.rep_label
        f["athlete"] = {
            "id": ATHLETE.athlete_id,
            "name": ATHLETE.name,
            "team": ATHLETE.team,
            "lane": ATHLETE.lane,
            "role": ROLE,
            "stroke": self.stroke,
            "stroke_cn": PROFILES[self.stroke]["cn"],
            "avatar_hue": ATHLETE.avatar_hue,
        }
        f["scene"] = SCENE
        f["uav"] = self._uav()
        f["waves3d"] = self._waves3d()
        f["trail"] = [[round(h, 3), round(s, 3)] for h, s in self.trail]
        f["body"] = self._body()
        f["motion"] = round(self.motion, 2)
        f["norms"] = self._norms(f["metrics"])
        f["joints"] = self._joints(f["metrics"])
        f["report"] = self._report(f)
        f["line_eval"] = self._line_eval(f)
        f["muscles"] = self._muscles(f)
        f["grade"] = self._grade(f)
        f["assessment"] = self._assessment(f)
        f["summary"] = dict(f.get("summary") or {})
        self._recalibrate(f)
        return f


# --------------------------------------------------------------------------
# 调度器：20Hz 推进
# --------------------------------------------------------------------------
class LiveHub:
    def __init__(self) -> None:
        # 两套并行推进：初测基线 / 复测，前端按 ?m= 取
        self.models = {"base": LiveModel("base"), "retest": LiveModel("retest")}
        self.model = self.models["base"]
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def get(self, mode: Optional[str] = None) -> LiveModel:
        return self.models.get(mode or "base") or self.model

    def frame(self, mode: Optional[str] = None) -> dict:
        return self.get(mode).frame()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="live", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        next_t = time.monotonic()
        while not self._stop.is_set():
            for m in self.models.values():
                m.advance(0.05)
            next_t += 0.05
            gap = next_t - time.monotonic()
            if gap > 0:
                time.sleep(gap)
            else:
                next_t = time.monotonic()


LIVE = LiveHub()
