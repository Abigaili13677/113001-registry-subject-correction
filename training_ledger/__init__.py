"""技术培训登记的分站身份号更正、出示与成果认领服务。

服务把 ``records/`` 中的合成资料读入内存，并按角色提供受限视图：

- :class:`~training_ledger.ledger.VerifierView`：人员核验经办，可核对来源、受理和确认更正；
- :class:`~training_ledger.ledger.StationView`：站点，只能凭本方站点编号办理；
- :class:`~training_ledger.ledger.PersonView`：学员本人，可向指定接收方出示指定课程；
- :class:`~training_ledger.ledger.RecipientView`：接收方，只能凭持有的证明核对其中项目及当前有效性。

所有时间均为相对分钟。结束时刻不计入有效时段。
"""

from .errors import (
    Conflict,
    Disputed,
    InvalidState,
    LedgerError,
    NotFound,
    OwnershipReassigned,
    ValidationError,
)
from .ledger import (
    Ledger,
    PersonView,
    RecipientView,
    StationView,
    VerifierView,
)

__all__ = [
    'Conflict',
    'Disputed',
    'InvalidState',
    'Ledger',
    'LedgerError',
    'NotFound',
    'OwnershipReassigned',
    'PersonView',
    'RecipientView',
    'StationView',
    'ValidationError',
    'VerifierView',
]
