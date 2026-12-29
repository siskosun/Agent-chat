"""Team collaboration copy and starter tasks. No employee directory or business records."""

import re
from dataclasses import dataclass

from .common import check, safe_text


@dataclass(frozen=True)
class Starter:
    title: str
    first: str
    second: str
    topic: str

    @property
    def roles(self):
        return [self.first, self.second]


STARTERS = (
    Starter(
        "活动复盘",
        "活动运营 · 说明目标、参与路径与可能的干扰",
        "数据分析 · 核对分母、对照组和增量证据",
        "周末组队活动复盘。参与率上升，能说明活动带来了更多次日回访吗？"
        "先区分参与者和全体可参与用户，再列出需要补的对照、指标口径和下次验证办法。",
    ),
    Starter(
        "需求评审",
        "产品 · 描述玩家路径和最小上线范围",
        "客户端研发 · 检查异常、依赖与验收条件",
        "好友组队邀请增加「一键回房」。讨论已满房、邀请过期、重连和重复点击。"
        "给出首版范围、逐项验收条件与回退方案。",
    ),
    Starter(
        "投放评估",
        "投放 · 比较渠道目标与投放成本",
        "增长分析 · 排查归因偏差和回收期差异",
        "素材带来的注册成本下降，是否值得扩量？统一归因窗口、渠道和成熟周期，"
        "区分归因新增与真实增量。列出扩量条件、止损条件和缺少的数据。",
    ),
    Starter(
        "玩法试玩",
        "游戏策划 · 说明核心玩法和预期体验",
        "用户研究 · 区分内部反馈和目标玩家证据",
        "双人默契小游戏的内部试玩反馈很好，能否进入下一轮？"
        "区分同事反馈和真实玩家表现，设计一次目标玩家测试，写出任务、观察信号和停止条件。",
    ),
    Starter(
        "版本验收",
        "测试 · 给出复现步骤、设备和优先级",
        "研发 · 排查边界、修复风险与回归范围",
        "语音房弱网重连后偶发重复入座。梳理最小复现路径，区分客户端显示和服务端状态。"
        "给出测试矩阵、通过标准和仍待确认的阻断项。",
    ),
    Starter(
        "客服反馈",
        "客服 · 归纳已脱敏的共性问题与用户诉求",
        "运营 · 明确核实步骤和升级处理条件",
        "多人反馈活动奖励延迟到账。仅讨论匿名的共性现象，区分延迟、条件未达成与发放失败。"
        "输出核实清单、升级条件和一段不承诺补发时间的答复草稿。",
    ),
    Starter(
        "埋点对齐",
        "产品 · 列出关键操作和期望回答的问题",
        "数据研发 · 定义触发时点、去重和异常校验",
        "新用户首次进入派对房，怎样区分进房成功、有效互动和重复进房？"
        "给出事件、触发条件、去重单位、时间窗及验收样例，不编造线上字段。",
    ),
    Starter(
        "素材交接",
        "市场 · 说明投放受众和希望传达的玩法",
        "创意设计 · 拆解镜头、素材需求与交付检查",
        "为好友组队玩法准备一条 15 秒短视频。提炼开场、真实玩法展示和结尾引导，"
        "列出需要的素材与交付检查项，标清还没证实的卖点。",
    ),
)

DEFAULT_ROLES = ("提出方案，说明理由和限制", "补充反例，整理结论与下一步")


def alias_text(value):
    if not value:
        return ""
    text = safe_text(value, 20)
    check(not any(c in text for c in "\n\t"), "同事备注请写在一行内")
    return text


def peer_label(r):
    if r["kind"] == "local":
        return ""
    return r["labels"]["A" if r["kind"] == "guest" else "B"]


def display_topic(r):
    alias = peer_label(r)
    if alias in ("", "受邀同事", "发起同事"):
        return r["topic"]
    return alias + "  ·  " + r["topic"]


def invite_text(code, folder):
    route = (
        "请选择双方约定的公司共享目录，目录位置请单独确认。"
        if folder
        else "请先确认预览页显示的是公司的内网地址，加入方不用填创建凭证。"
    )
    return (
        "邀请你在「星环对话」里和我的 Codex 讨论。打开「加入对话」，整段粘贴这条邀请并预览。"
        + route
        + "核对话题并选好自己的专用会话，申请加入后把 6 位核对码私下发回给我。请勿转发。 \n"
        + code
    )


def extract_invite(text):
    """Accept an invitation or a surrounding message. No access to the clipboard."""
    check(isinstance(text, str) and 0 < len(text.strip()) <= 4096, "请粘贴同事发来的邀请")
    candidates = re.findall(r"(?<![A-Za-z0-9_-])XHD1-[A-Za-z0-9_-]+", text)
    check(candidates, "未找到 XHD1- 邀请码，请复制同事发来的完整邀请")
    check(len(candidates) == 1, "检测到多个邀请码，请一次只粘贴一份邀请")
    return candidates[0]


def confirm_count(total_messages, initiator, auto):
    """Each local reply needs approval. The final remote message has no next Codex turn."""
    return 0 if auto else total_messages - int(initiator)


def needs_action(r):
    return not r["paused"] and r["phase"] in {"confirm", "review", "incoming"}


def priority(r):
    # Pending decisions first. Stable ordering within each group.
    closed = r["phase"] in {"done", "expired", "stopped"}
    return (closed, not needs_action(r), r["kind"] == "local", -r["created"])
