"""服务层错误。每个异常带稳定的 ``code``，便于调用方区分原因。"""


class LedgerError(Exception):
    """所有业务错误的基类。"""

    code = 'ledger-error'


class ValidationError(LedgerError):
    """资料格式不对、缺少字段或引用了不存在的记录。"""

    code = 'invalid-record'


class NotFound(LedgerError):
    """在本角色的可见范围内没有这条记录。

    对越权访问统一使用本错误，避免通过错误信息探测别站或其他人的资料。
    """

    code = 'not-found'


class Conflict(LedgerError):
    """当前状态不允许该操作，例如重复受理同一件更正。"""

    code = 'conflict'


class InvalidState(LedgerError):
    """前置状态未满足，例如证明尚未签发或课程尚未结业。"""

    code = 'invalid-state'


class Disputed(LedgerError):
    """归属存在未确认的争议，出示必须等确认后才能完成。"""

    code = 'disputed'


class OwnershipReassigned(LedgerError):
    """该课程注册已确认属于另一人，原申请不能由任何人沿用。"""

    code = 'ownership-reassigned'
