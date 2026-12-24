# -*- coding: utf-8 -*-
"""
游泳实时监测系统 —— 全局配置
================================
所有可调参数集中在此文件，修改后重启服务即可生效。
"""

from dataclasses import dataclass
from typing import Dict, List

# --------------------------------------------------------------------------
# 一、场馆与采集参数
# --------------------------------------------------------------------------
POOL_NAME = "国家游泳训练中心 · 主池"
SESSION_NAME = "周三下午 · 专项耐力课"
COACH_NAME = "陈教练"

POOL_LENGTH_M = 50          # 单程池长（米），支持 25 / 50
LANE_COUNT = 8              # 泳道数量
TICK_SECONDS = 1.0          # 采集与推送周期（秒）
TREND_POINTS = 60           # 趋势曲线保留点数（帧）

# --------------------------------------------------------------------------
# 二、告警阈值
# --------------------------------------------------------------------------
HR_WARN_RATIO = 0.90        # 心率达到最大心率的该比例 → 预警
HR_CRIT_RATIO = 0.96        # → 严重告警
UNDERWATER_DANGER_S = 12    # 水下停留超过该秒数 → 疑似溺水风险
UNDERWATER_NOTICE_S = 6     # 水下停留超过该秒数 → 提示
STROKE_STALL_S = 8          # 划频归零超过该秒数 → 划水停滞
PACE_SLOW_RATIO = 1.16      # 实时配速慢于本课目标配速该倍数 → 状态下滑
ALERT_COOLDOWN_S = 15       # 同一运动员同类告警的最小间隔（去重）

# --------------------------------------------------------------------------
# 三、数据持久化
# --------------------------------------------------------------------------
DB_PATH = "data/swim_monitor.db"
SNAPSHOT_INTERVAL_S = 5     # 每隔多少秒落库一次快照
DATA_RETENTION_ROWS = 20000  # 快照表最大保留行数（超出自动清理最旧）

# --------------------------------------------------------------------------
# 四、演示模式（自动注入随机事件，让大屏一直有内容可看）
# --------------------------------------------------------------------------
AUTO_EVENT_ENABLED = True
AUTO_EVENT_MIN_GAP_S = 45
AUTO_EVENT_MAX_GAP_S = 100

# --------------------------------------------------------------------------
# 五、泳姿字典
# --------------------------------------------------------------------------
STROKES: Dict[str, dict] = {
    "freestyle":    {"cn": "自由泳", "en": "Free",  "color": "#38bdf8", "dps": 1.95},
    "breaststroke": {"cn": "蛙泳",   "en": "Breast", "color": "#34d399", "dps": 1.55},
    "backstroke":   {"cn": "仰泳",   "en": "Back",  "color": "#a78bfa", "dps": 1.75},
    "butterfly":    {"cn": "蝶泳",   "en": "Fly",   "color": "#fb923c", "dps": 2.05},
}

STROKE_ORDER = ["freestyle", "breaststroke", "backstroke", "butterfly"]

# 告警类型 -> 中文名 / 等级
ALERT_TYPES = {
    "underwater":   {"cn": "疑似溺水（水下停留超时）", "level": "critical"},
    "hr_critical":  {"cn": "心率过载",                 "level": "critical"},
    "hr_warning":   {"cn": "心率进入极限区",           "level": "warning"},
    "stall":        {"cn": "划水停滞",                 "level": "warning"},
    "pace_drop":    {"cn": "配速异常下滑",             "level": "info"},
    "underwater_notice": {"cn": "水下停留偏长",        "level": "warning"},
}


# --------------------------------------------------------------------------
# 六、运动员档案
# --------------------------------------------------------------------------
@dataclass
class AthleteConfig:
    """单个运动员的静态配置。"""
    athlete_id: str
    name: str
    team: str
    lane: int
    specialty: str          # 主项泳姿 key
    rest_hr: int            # 静息心率
    max_hr: int             # 最大心率
    base_pace_100: float    # 基准配速（秒 / 100米，个人最好水平）
    effort: float           # 本课训练强度系数：实际配速 = 基准配速 / effort
    avatar_hue: int         # 头像色相（用于前端区分身份）

    def to_dict(self) -> dict:
        return {
            "id": self.athlete_id,
            "name": self.name,
            "team": self.team,
            "lane": self.lane,
            "specialty": self.specialty,
            "specialty_cn": STROKES[self.specialty]["cn"],
            "rest_hr": self.rest_hr,
            "max_hr": self.max_hr,
            "base_pace_100": self.base_pace_100,
            "effort": self.effort,
            "avatar_hue": self.avatar_hue,
        }


ATHLETES: List[AthleteConfig] = [
    AthleteConfig("A01", "林 涛",   "一队·短距离组", 1, "freestyle",    56, 198, 62.0, 0.885, 195),
    AthleteConfig("A02", "周雨桐", "一队·蝶泳组",   2, "butterfly",    58, 196, 66.5, 0.860, 32),
    AthleteConfig("A03", "陈子昂", "一队·混合组",   3, "breaststroke", 60, 192, 70.0, 0.840, 145),
    AthleteConfig("A04", "李思远", "二队·中长距离", 4, "freestyle",    54, 200, 64.5, 0.875, 260),
    AthleteConfig("A05", "王嘉禾", "一队·仰泳组",   5, "backstroke",   57, 194, 68.0, 0.855, 285),
    AthleteConfig("A06", "张予宁", "二队·混合组",   6, "breaststroke", 59, 190, 73.0, 0.830, 100),
    AthleteConfig("A07", "赵沐白", "一队·短距离组", 7, "freestyle",    55, 202, 61.0, 0.895, 15),
    AthleteConfig("A08", "孙嘉懿", "二队·蝶泳组",   8, "butterfly",    61, 188, 70.5, 0.845, 320),
]


# --------------------------------------------------------------------------
# 七、对外暴露的配置（前端启动时拉取一次）
# --------------------------------------------------------------------------
def public_config() -> dict:
    return {
        "pool": {
            "name": POOL_NAME,
            "session": SESSION_NAME,
            "coach": COACH_NAME,
            "length_m": POOL_LENGTH_M,
            "lane_count": LANE_COUNT,
            "tick_s": TICK_SECONDS,
            "trend_points": TREND_POINTS,
        },
        "thresholds": {
            "hr_warn_ratio": HR_WARN_RATIO,
            "hr_crit_ratio": HR_CRIT_RATIO,
            "underwater_danger_s": UNDERWATER_DANGER_S,
            "underwater_notice_s": UNDERWATER_NOTICE_S,
            "stroke_stall_s": STROKE_STALL_S,
            "pace_slow_ratio": PACE_SLOW_RATIO,
        },
        "strokes": STROKES,
        "stroke_order": STROKE_ORDER,
        "alert_types": ALERT_TYPES,
        "athletes": [a.to_dict() for a in ATHLETES],
    }
