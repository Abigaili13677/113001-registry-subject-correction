"""服务的内部记录类型。

这些对象只在 :class:`training_ledger.ledger.Ledger` 内部使用；对外一律返回普通字典，
避免调用方改到共享状态。时间均为同一业务时钟的相对分钟。
"""

from dataclasses import dataclass, field


COMPLETE_RESULT = 'complete'

# 证明（出示）状态
REQUESTED = 'requested'      # 已提出、尚未出具
ISSUED = 'issued'            # 已出具给接收方、尚未签收
RECEIVED = 'received'        # 接收方已签收
CANCELLED = 'cancelled'      # 学员撤回
VOID = 'void'                # 归属被确认属于他人，原申请作废

# 更正状态
FILED = 'filed'              # 已受理，等待核验确认
CONFIRMED = 'confirmed'
REJECTED = 'rejected'


@dataclass
class Registration:
    """某站某本地号下的一次课程注册。"""

    id: str
    site: str
    alias: str
    course: str
    result: str
    confirmed: str | None = None
    owner: str | None = None

    @property
    def completed(self):
        return self.result == COMPLETE_RESULT


@dataclass
class Correction:
    """一次身份关系更正。``from_person`` 是受理时该注册的归属。"""

    id: str
    site: str
    alias: str
    registration: str
    from_person: str
    to_person: str
    status: str
    filed_at: float
    note: str | None = None
    origin: str = 'filed'
    decided_at: float | None = None
    reason: str | None = None


@dataclass
class Statement:
    """向某接收方的一次出示；``requested_at`` 之后才可能出具。

    ``snapshot`` 记录出具当时的课程与成绩，之后任何更正都不改写这份范围。
    """

    id: str
    audience: str
    release_by: str
    registration: str
    requested_at: float | None = None
    issued_at: float | None = None
    received_at: float | None = None
    status: str = REQUESTED
    snapshot: dict | None = None
    valid_until: float | None = None
    corrects: list[str] = field(default_factory=list)
    superseded_by: str | None = None
    needs_correction: bool = False
    correction_id: str | None = None
    voided_at: float | None = None

    @property
    def held(self):
        """是否已经出具给接收方（接收方可以凭此核对）。"""

        return self.status in (ISSUED, RECEIVED)


def statement_snapshot(registration):
    """出具证明时固定下来的可见项目。接收方不需要站点本地号或人员编号。"""

    return {'course': registration.course, 'result': registration.result}
