"""登记台账：读入合成资料，并按角色提供受限的办理视图。

核心约定
========

* 归属按“单次课程注册”判定，而不是按站点本地号整体判定。一个本地号下可以有多条
  注册，其中某一条经确认属于另一人时，只更正这一条；同一本地号下其它已核对成绩
  仍按原归属办理。
* 有未办结的归属争议或未确认的更正时，该次注册处于 ``disputed`` 状态，出示不能
  完成。确认后，原先未完成的出示申请一律作废，不能由新确认的人沿用。
* 证明（出示）在出具时固定快照。之后即便归属被更正，接收方看到的仍是当时实际
  发出的课程和成绩；该证明被标记为待补正，直到同一接收方收到补正件。
* 接收方只能凭自己持有的证明核对其中项目与当前有效性，不能查询站点关系、人员
  归属或别处的材料。
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

from .errors import (
    Conflict,
    Disputed,
    InvalidState,
    NotFound,
    OwnershipReassigned,
    ValidationError,
)
from .model import (
    CANCELLED,
    CONFIRMED,
    Correction,
    FILED,
    ISSUED,
    REJECTED,
    RECEIVED,
    REQUESTED,
    Registration,
    Statement,
    VOID,
    statement_snapshot,
)


def _text(value, field, where):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f'{where} 的 {field} 应为非空字符串')
    return value


def _time(value, field, where):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValidationError(f'{where} 的 {field} 应为有限数字')
    if value < 0:
        raise ValidationError(f'{where} 的 {field} 不应为负数')
    return value


def _optional_time(value, field, where):
    return None if value is None else _time(value, field, where)


def _read_json(path):
    try:
        records = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise ValidationError(f'无法读取 {path.name}: {error}') from error
    if not isinstance(records, list):
        raise ValidationError(f'{path.name} 应为记录数组')
    seen = set()
    for record in records:
        if not isinstance(record, dict):
            raise ValidationError(f'{path.name} 含非对象记录')
        name = record.get('id')
        if not isinstance(name, str) or not name or name in seen:
            raise ValidationError(f'{path.name} 含无效或重复编号')
        seen.add(name)
    return records


def _covers(start, end, at):
    """``start <= at < end``。结束时刻不计入有效时段，未登记结束表示仍然有效。"""

    if at < start:
        return False
    return end is None or at < end


def _statement_status(record, where):
    issued_at = _optional_time(record.get('issued_at'), 'issued_at', where)
    received_at = _optional_time(record.get('received_at'), 'received_at', where)
    requested_at = _optional_time(record.get('requested_at'), 'requested_at', where)
    if received_at is not None:
        if issued_at is None:
            raise ValidationError(f'{where} 已签收但没有出具时间')
        if received_at < issued_at:
            raise ValidationError(f'{where} 的签收时间早于出具时间')
    if issued_at is not None and requested_at is not None and issued_at < requested_at:
        raise ValidationError(f'{where} 的出具时间早于申请时间')
    if received_at is not None:
        return RECEIVED
    if issued_at is not None:
        return ISSUED
    return REQUESTED


class Ledger:
    """内存台账。所有业务时间均为相对分钟。"""

    def __init__(self):
        self._bindings = {}
        self._registrations = {}
        self._statements = {}
        self._corrections = {}
        self._disputes = {}
        self._claims = {}
        self._counters = {'correction': 0, 'statement': 0, 'claim': 0}
        self.now = 0

    # ------------------------------------------------------------------ 读入

    @classmethod
    def from_directory(cls, directory):
        directory = Path(directory)
        if not directory.is_dir():
            raise ValidationError(f'没有资料目录 {directory}')
        return cls.from_records(
            _read_json(directory / 'subjects.json'),
            _read_json(directory / 'registrations.json'),
            _read_json(directory / 'statements.json'),
        )

    @classmethod
    def from_records(cls, subjects, registrations, statements):
        ledger = cls()
        ledger._load_subjects(subjects)
        ledger._load_registrations(registrations)
        ledger._load_statements(statements)
        ledger.now = ledger._latest_time()
        return ledger

    def _latest_time(self):
        times = [binding.at for binding in self._bindings.values()]
        times += [dispute['at'] for dispute in self._disputes.values() if dispute['at'] is not None]
        for statement in self._statements.values():
            times += [
                value
                for value in (statement.requested_at, statement.issued_at, statement.received_at)
                if value is not None
            ]
        return max(times, default=0)

    def _load_subjects(self, records):
        for index, record in enumerate(records):
            where = f'subjects[{index}]'
            if not isinstance(record, dict):
                raise ValidationError(f'{where} 应为对象')
            name = _text(record.get('id'), 'id', where)
            site = _text(record.get('site'), 'site', where)
            alias = _text(record.get('alias'), 'alias', where)
            if 'registration' in record:
                registration = _text(record.get('registration'), 'registration', where)
                suggested = _text(record.get('suggested'), 'suggested', where)
                at = _optional_time(record.get('at'), 'at', where)
                self._disputes[name] = {
                    'id': name,
                    'site': site,
                    'alias': alias,
                    'registration': registration,
                    'suggested': suggested,
                    'at': at,
                    'status': 'open',
                    'decided_at': None,
                    'reason': None,
                    'correction_id': None,
                    'end': _optional_time(
                        record.get('until', record.get('valid_until')), 'until', where
                    ),
                }
            else:
                person = _text(record.get('verified'), 'verified', where)
                at = _time(record.get('at'), 'at', where)
                if name in self._bindings:
                    raise ValidationError(f'重复的核验编号 {name}')
                self._bindings[name] = _Binding(
                    id=name,
                    site=site,
                    alias=alias,
                    person=person,
                    at=at,
                    end=_optional_time(
                        record.get('until', record.get('valid_until')), 'until', where
                    ),
                )

    def _load_registrations(self, records):
        for index, record in enumerate(records):
            where = f'registrations[{index}]'
            if not isinstance(record, dict):
                raise ValidationError(f'{where} 应为对象')
            name = _text(record.get('id'), 'id', where)
            if name in self._registrations:
                raise ValidationError(f'重复的注册编号 {name}')
            confirmed = record.get('confirmed')
            if confirmed is not None:
                confirmed = _text(confirmed, 'confirmed', where)
            self._registrations[name] = Registration(
                id=name,
                site=_text(record.get('site'), 'site', where),
                alias=_text(record.get('alias'), 'alias', where),
                course=_text(record.get('course'), 'course', where),
                result=_text(record.get('result'), 'result', where),
                confirmed=confirmed,
                owner=None,
            )

    def _load_statements(self, records):
        for index, record in enumerate(records):
            where = f'statements[{index}]'
            if not isinstance(record, dict):
                raise ValidationError(f'{where} 应为对象')
            name = _text(record.get('id'), 'id', where)
            if name in self._statements:
                raise ValidationError(f'重复的证明编号 {name}')
            registration_id = _text(record.get('registration'), 'registration', where)
            registration = self._registrations.get(registration_id)
            if registration is None:
                raise ValidationError(f'{where} 引用了不存在的注册 {registration_id}')
            audience = _text(record.get('audience'), 'audience', where)
            release_by = _text(record.get('release_by'), 'release_by', where)
            status = _statement_status(record, where)
            snapshot = record.get('snapshot')
            if snapshot is None:
                snapshot = statement_snapshot(registration)
            else:
                if not isinstance(snapshot, dict):
                    raise ValidationError(f'{where} 的 snapshot 应为对象')
                snapshot = {
                    'course': _text(snapshot.get('course'), 'snapshot.course', where),
                    'result': _text(snapshot.get('result'), 'snapshot.result', where),
                }
            valid_until = _optional_time(record.get('valid_until'), 'valid_until', where)
            issued_at = _optional_time(record.get('issued_at'), 'issued_at', where)
            if valid_until is not None and issued_at is not None and valid_until <= issued_at:
                raise ValidationError(f'{where} 的有效期结束不晚于出具时间')
            corrects = record.get('corrects') or []
            if not isinstance(corrects, list) or any(
                not isinstance(item, str) or not item for item in corrects
            ):
                raise ValidationError(f'{where} 的 corrects 应为编号数组')
            self._statements[name] = Statement(
                id=name,
                audience=audience,
                release_by=release_by,
                registration=registration_id,
                requested_at=_optional_time(record.get('requested_at'), 'requested_at', where),
                issued_at=issued_at,
                received_at=_optional_time(record.get('received_at'), 'received_at', where),
                status=status,
                snapshot=snapshot,
                valid_until=valid_until,
                corrects=list(corrects),
                superseded_by=record.get('superseded_by'),
                needs_correction=bool(record.get('needs_correction', False)),
                correction_id=record.get('correction_id'),
                voided_at=_optional_time(record.get('voided_at'), 'voided_at', where),
            )
        # 载入时的交收关系要能对上。
        for statement in self._statements.values():
            if statement.superseded_by is not None and statement.superseded_by not in self._statements:
                raise ValidationError(
                    f'{statement.id} 指向不存在的补正件 {statement.superseded_by}'
                )
            for original in statement.corrects:
                if original not in self._statements:
                    raise ValidationError(f'{statement.id} 指向不存在的原证明 {original}')

    # ------------------------------------------------------------------ 视图入口

    def verifier(self):
        """人员核验经办视图：可以核对全部来源。"""

        return VerifierView(self)

    def station(self, site):
        """某站视图：只能使用本方的站点编号和材料。"""

        _text(site, 'site', 'station')
        return StationView(self, site)

    def person(self, person):
        """学员本人视图。"""

        _text(person, 'person', 'person')
        return PersonView(self, person)

    def recipient(self, audience):
        """接收方视图：只能核对交给自己的证明。"""

        _text(audience, 'audience', 'recipient')
        return RecipientView(self, audience)

    # ------------------------------------------------------------------ 内部状态

    def _stamp(self, at):
        if at is None:
            return self.now
        at = _time(at, 'at', 'event')
        if at > self.now:
            self.now = at
        return at

    def _next_id(self, kind):
        prefix = {'correction': 'corr', 'statement': 'stmt', 'claim': 'claim'}[kind]
        while True:
            self._counters[kind] += 1
            candidate = f'{prefix}-{self._counters[kind]}'
            if (
                candidate not in self._corrections
                and candidate not in self._statements
                and candidate not in self._claims
                and candidate not in self._bindings
                and candidate not in self._disputes
            ):
                return candidate

    def _registration(self, registration_id):
        registration = self._registrations.get(registration_id)
        if registration is None:
            raise NotFound(f'没有注册 {registration_id}')
        return registration

    def _binding_for(self, site, alias):
        matches = [
            binding
            for binding in self._bindings.values()
            if binding.site == site and binding.alias == alias
        ]
        if not matches:
            return None
        return max(matches, key=lambda binding: binding.at)

    def _open_correction(self, registration_id):
        for correction in self._corrections.values():
            if correction.registration == registration_id and correction.status == FILED:
                return correction
        return None

    def _open_dispute(self, registration_id):
        for dispute in self._disputes.values():
            if dispute['registration'] == registration_id and dispute['status'] == 'open':
                return dispute
        return None

    def _suggested_owners(self, registration_id):
        return [
            dispute['suggested']
            for dispute in self._disputes.values()
            if dispute['registration'] == registration_id and dispute['status'] == 'open'
        ]

    def _provisional_owner(self, registration):
        """不考虑未决争议时，当前记录指向的归属。"""

        if registration.owner is not None:
            return registration.owner
        if registration.confirmed is not None:
            return registration.confirmed
        binding = self._binding_for(registration.site, registration.alias)
        return binding.person if binding is not None else None

    def _resolve(self, registration):
        """返回 ``(owner, disputed)``。有未决更正或争议时归属尚未确定。"""

        owner = self._provisional_owner(registration)
        if self._open_correction(registration.id) or self._open_dispute(registration.id):
            return owner, True
        return owner, False

    def _visible_to_person(self, registration, person):
        owner, disputed = self._resolve(registration)
        if owner == person:
            return True
        # 争议中，被建议为归属人的一方也可以提出出示申请，只是不能完成。
        return disputed and person in self._suggested_owners(registration.id)

    # ------------------------------------------------------------------ 生成视图字典

    def _registration_dict(self, registration, *, include_sources=False, viewer=None):
        owner, disputed = self._resolve(registration)
        binding = self._binding_for(registration.site, registration.alias)
        suggested = self._suggested_owners(registration.id)
        claims = [
            claim['id']
            for claim in self._claims.values()
            if claim['registration'] == registration.id and claim['status'] == 'active'
        ]
        if viewer is not None:
            # 本人只看得到自己的编号；别人的归属和别的被建议归属人不出现。
            if owner != viewer:
                owner = None
            suggested = [item for item in suggested if item == viewer]
            claims = [
                claim['id']
                for claim in self._claims.values()
                if claim['registration'] == registration.id
                and claim['status'] == 'active'
                and claim['person'] == viewer
            ]
        result = {
            'id': registration.id,
            'site': registration.site,
            'alias': registration.alias,
            'course': registration.course,
            'result': registration.result,
            'completed': registration.completed,
            'owner': owner,
            'disputed': disputed,
            'suggested': suggested,
            'claims': claims,
        }
        if include_sources:
            result['binding'] = binding.id if binding is not None else None
            result['recorded_confirmed'] = registration.confirmed
            result['corrections'] = [
                correction.id
                for correction in self._corrections.values()
                if correction.registration == registration.id
            ]
            result['disputes'] = [
                dispute['id']
                for dispute in self._disputes.values()
                if dispute['registration'] == registration.id
            ]
        return result

    def _statement_dict(self, statement, *, at=None):
        valid, reason = self._validity(statement, self.now if at is None else at)
        remediation = None
        if statement.needs_correction:
            remediation = 'replaced' if statement.superseded_by else 'awaiting-replacement'
        return {
            'id': statement.id,
            'audience': statement.audience,
            'release_by': statement.release_by,
            'registration': statement.registration,
            'course': statement.snapshot['course'],
            'result': statement.snapshot['result'],
            'requested_at': statement.requested_at,
            'issued_at': statement.issued_at,
            'received_at': statement.received_at,
            'valid_until': statement.valid_until,
            'status': statement.status,
            'corrects': list(statement.corrects),
            'superseded_by': statement.superseded_by,
            'needs_correction': statement.needs_correction,
            'remediation': remediation,
            'correction_id': statement.correction_id,
            'voided_at': statement.voided_at,
            'current': valid,
            'invalid_reason': reason,
        }

    def _validity(self, statement, at):
        if statement.status not in (ISSUED, RECEIVED):
            return False, 'not-issued'
        if statement.voided_at is not None:
            return False, 'void'
        if statement.needs_correction:
            return False, 'needs-correction'
        if statement.superseded_by is not None:
            return False, 'superseded'
        if statement.issued_at is not None and at < statement.issued_at:
            return False, 'not-yet-valid'
        if not _covers(statement.issued_at, statement.valid_until, at):
            return False, 'expired'
        return True, None

    def _correction_dict(self, correction):
        return {
            'id': correction.id,
            'site': correction.site,
            'alias': correction.alias,
            'registration': correction.registration,
            'from_person': correction.from_person,
            'to_person': correction.to_person,
            'status': correction.status,
            'filed_at': correction.filed_at,
            'decided_at': correction.decided_at,
            'note': correction.note,
            'reason': correction.reason,
            'origin': correction.origin,
        }

    def _claim_dict(self, claim):
        return dict(claim)

    # ------------------------------------------------------------------ 更正流程

    def _file_correction(self, registration_id, to_person, *, from_person=None,
                         note=None, at=None, site_scope=None, origin='filed'):
        registration = self._registration(registration_id)
        if site_scope is not None and registration.site != site_scope:
            # 不暴露其它站是否真有这条注册。
            raise NotFound(f'本站在自己的编号中没有注册 {registration_id}')
        _text(to_person, 'to_person', 'correction')
        if note is not None:
            _text(note, 'note', 'correction')
        if self._open_correction(registration.id):
            raise Conflict(f'注册 {registration.id} 已有未办结的更正')
        owner = self._provisional_owner(registration)
        if from_person is not None:
            _text(from_person, 'from_person', 'correction')
            if owner is not None and from_person != owner:
                raise Conflict(
                    f'注册 {registration.id} 的当前记录归属为 {owner}，与给出的原归属不一致'
                )
        if owner == to_person and not self._open_dispute(registration.id):
            raise Conflict(f'注册 {registration.id} 的记录归属已经是 {to_person}')
        when = self._stamp(at)
        correction = Correction(
            id=self._next_id('correction'),
            site=registration.site,
            alias=registration.alias,
            registration=registration.id,
            from_person=owner,
            to_person=to_person,
            status=FILED,
            filed_at=when,
            note=note,
            origin=origin,
        )
        self._corrections[correction.id] = correction
        return correction

    def _confirm_correction(self, correction_id, *, at=None):
        correction = self._corrections.get(correction_id)
        if correction is None:
            raise NotFound(f'没有更正 {correction_id}')
        if correction.status != FILED:
            raise Conflict(f'更正 {correction_id} 已办结，状态为 {correction.status}')
        registration = self._registration(correction.registration)
        when = self._stamp(at)
        if when < correction.filed_at:
            raise InvalidState('确认时间不能早于受理时间')

        correction.status = CONFIRMED
        correction.decided_at = when
        registration.owner = correction.to_person

        # 与该注册有关的争议随更正一并落定。
        for dispute in self._disputes.values():
            if dispute['registration'] == registration.id and dispute['status'] == 'open':
                dispute['status'] = (
                    'confirmed' if dispute['suggested'] == correction.to_person else 'rejected'
                )
                dispute['decided_at'] = when
                dispute['correction_id'] = correction.id
                dispute['reason'] = '随归属更正落定'

        # 归属换了人，原归属人的成果认领失效。
        for claim in self._claims.values():
            if (
                claim['registration'] == registration.id
                and claim['status'] == 'active'
                and claim['person'] != correction.to_person
            ):
                claim['status'] = 'revoked'
                claim['revoked_at'] = when

        # 未完成的出示申请：归属确实换了人时，原申请不能由新归属人沿用。
        # 若确认后仍归原人（例如争议被驳回后另行更正到同一人），申请可以继续办结。
        for statement in self._statements.values():
            if statement.registration != registration.id or statement.status != REQUESTED:
                continue
            if statement.release_by != correction.to_person:
                statement.status = VOID
                statement.voided_at = when
                statement.correction_id = correction.id

        # 已经交到接收方的证明保留当时发出的范围，只标记待补正。
        for statement in self._statements.values():
            if (
                statement.registration == registration.id
                and statement.status in (ISSUED, RECEIVED)
                and statement.release_by != correction.to_person
            ):
                statement.needs_correction = True
                statement.correction_id = correction.id
        return correction

    def _reject_correction(self, correction_id, *, reason=None, at=None):
        correction = self._corrections.get(correction_id)
        if correction is None:
            raise NotFound(f'没有更正 {correction_id}')
        if correction.status != FILED:
            raise Conflict(f'更正 {correction_id} 已办结，状态为 {correction.status}')
        when = self._stamp(at)
        if when < correction.filed_at:
            raise InvalidState('驳回时间不能早于受理时间')
        correction.status = REJECTED
        correction.decided_at = when
        correction.reason = reason
        return correction

    def _confirm_dispute(self, dispute_id, *, to_person=None, at=None):
        dispute = self._disputes.get(dispute_id)
        if dispute is None:
            raise NotFound(f'没有归属争议 {dispute_id}')
        if dispute['status'] != 'open':
            raise Conflict(f'归属争议 {dispute_id} 已办结，状态为 {dispute["status"]}')
        target = dispute['suggested'] if to_person is None else _text(
            to_person, 'to_person', 'dispute'
        )
        registration = self._registration(dispute['registration'])
        correction = self._file_correction(
            registration.id, target, note='由归属争议确认', at=at, origin='dispute'
        )
        self._confirm_correction(correction.id, at=at)
        dispute['correction_id'] = correction.id
        return correction

    def _reject_dispute(self, dispute_id, *, reason=None, at=None):
        dispute = self._disputes.get(dispute_id)
        if dispute is None:
            raise NotFound(f'没有归属争议 {dispute_id}')
        if dispute['status'] != 'open':
            raise Conflict(f'归属争议 {dispute_id} 已办结，状态为 {dispute["status"]}')
        when = self._stamp(at)
        dispute['status'] = 'rejected'
        dispute['decided_at'] = when
        dispute['reason'] = reason
        return dispute

    # ------------------------------------------------------------------ 出示流程

    def _request_statement(self, person, registration_id, audience, *, at=None,
                           valid_until=None, site_scope=None):
        registration = self._registration(registration_id)
        if site_scope is not None and registration.site != site_scope:
            raise NotFound(f'本站在自己的编号中没有注册 {registration_id}')
        _text(audience, 'audience', 'presentation')
        if not self._visible_to_person(registration, person):
            raise NotFound(f'{person} 没有注册 {registration_id}')
        if not registration.completed:
            raise InvalidState(f'注册 {registration_id} 尚未结业，不能出具有关成绩的证明')
        if valid_until is not None:
            valid_until = _time(valid_until, 'valid_until', 'presentation')
        when = self._stamp(at)
        if valid_until is not None and valid_until <= when:
            raise ValidationError('有效期的结束时刻必须晚于申请时间')
        statement = Statement(
            id=self._next_id('statement'),
            audience=audience,
            release_by=person,
            registration=registration.id,
            requested_at=when,
            status=REQUESTED,
            snapshot=statement_snapshot(registration),
            valid_until=valid_until,
        )
        self._statements[statement.id] = statement
        return statement

    def _complete_statement(self, person, statement_id, *, at=None):
        statement = self._statements.get(statement_id)
        if statement is None or statement.release_by != person:
            raise NotFound(f'{person} 没有出示申请 {statement_id}')
        if statement.status != REQUESTED:
            raise Conflict(f'出示申请 {statement_id} 当前不能完成（状态 {statement.status}）')
        registration = self._registration(statement.registration)
        owner, disputed = self._resolve(registration)
        if disputed:
            raise Disputed(
                f'注册 {registration.id} 的归属尚待确认，出示 {statement_id} 暂不能完成'
            )
        if owner != person:
            # 即使前面漏做了作废，原申请也不能被新归属人沿用。
            statement.status = VOID
            statement.voided_at = self._stamp(at)
            raise OwnershipReassigned(
                f'注册 {registration.id} 已确认不属于 {person}，原申请不能沿用'
            )
        if not registration.completed:
            raise InvalidState(f'注册 {registration.id} 尚未结业')
        when = self._stamp(at)
        if when < (statement.requested_at or 0):
            raise InvalidState('出具时间不能早于申请时间')
        if statement.valid_until is not None and when >= statement.valid_until:
            raise InvalidState('申请的有效期已经结束')
        statement.issued_at = when
        statement.status = ISSUED
        statement.snapshot = statement_snapshot(registration)
        self._link_correction_document(statement)
        return statement

    def _link_correction_document(self, statement):
        """同一接收方、同一注册上待补正的旧证明，由新证明接续为补正件。

        旧证明仍保留当时实际发出的范围，继续标为待补正，直到接收方签收补正件；
        ``superseded_by`` 只表示已经有一个接续它的补正件。
        """

        originals = []
        for old in sorted(
            self._statements.values(), key=lambda item: (item.issued_at or 0, item.id)
        ):
            if old.id == statement.id:
                continue
            if (
                old.registration == statement.registration
                and old.audience == statement.audience
                and old.status in (ISSUED, RECEIVED)
                and old.needs_correction
                and old.superseded_by is None
            ):
                old.superseded_by = statement.id
                originals.append(old.id)
        if originals:
            statement.corrects.extend(
                item for item in originals if item not in statement.corrects
            )

    def _cancel_statement(self, person, statement_id, *, at=None):
        statement = self._statements.get(statement_id)
        if statement is None or statement.release_by != person:
            raise NotFound(f'{person} 没有出示 {statement_id}')
        if statement.status != REQUESTED:
            raise Conflict(f'出示 {statement_id} 已经出具，不能由本人撤回')
        statement.status = CANCELLED
        statement.voided_at = self._stamp(at)
        return statement

    def _claim(self, person, registration_id, *, at=None):
        registration = self._registration(registration_id)
        owner, disputed = self._resolve(registration)
        if disputed:
            raise Disputed(f'注册 {registration_id} 的归属尚待确认，暂时不能认领')
        if owner != person:
            raise NotFound(f'{person} 没有注册 {registration_id}')
        if not registration.completed:
            raise InvalidState(f'注册 {registration_id} 尚未结业，没有可认领的成果')
        for claim in self._claims.values():
            if (
                claim['registration'] == registration.id
                and claim['person'] == person
                and claim['status'] == 'active'
            ):
                return claim
        when = self._stamp(at)
        claim = {
            'id': self._next_id('claim'),
            'registration': registration.id,
            'person': person,
            'at': when,
            'status': 'active',
        }
        self._claims[claim['id']] = claim
        return claim

    # ------------------------------------------------------------------ 追查

    def _trace(self, statement_id):
        statement = self._statements.get(statement_id)
        if statement is None:
            raise NotFound(f'没有证明 {statement_id}')
        root = statement
        seen = {root.id}
        while root.corrects:
            parent = self._statements.get(root.corrects[0])
            if parent is None or parent.id in seen:
                break
            seen.add(parent.id)
            root = parent
        chain = []
        queue = [root]
        visited = set()
        while queue:
            current = queue.pop(0)
            if current.id in visited:
                continue
            visited.add(current.id)
            chain.append(current)
            for candidate in sorted(
                self._statements.values(), key=lambda item: (item.issued_at or 0, item.id)
            ):
                if candidate.superseded_by == current.id or current.id in candidate.corrects:
                    if candidate.id not in visited:
                        queue.append(candidate)
        corrections = [
            self._corrections[item]
            for item in dict.fromkeys(
                [item.correction_id for item in chain if item.correction_id]
                + [item.id for item in self._corrections.values()
                   if item.registration == statement.registration]
            )
            if item in self._corrections
        ]
        disputes = [
            dispute
            for dispute in self._disputes.values()
            if dispute['registration'] == statement.registration
        ]
        claims = [
            claim
            for claim in self._claims.values()
            if claim['registration'] == statement.registration
        ]
        return root, chain, corrections, disputes, claims

    # ------------------------------------------------------------------ 序列化

    def snapshot(self):
        """完整状态副本，仅供核验经办或持久化使用。"""

        return copy.deepcopy(
            {
                'now': self.now,
                'subjects': [binding.as_dict() for binding in self._bindings.values()]
                + [dict(dispute) for dispute in self._disputes.values()],
                'registrations': [
                    {
                        'id': registration.id,
                        'site': registration.site,
                        'alias': registration.alias,
                        'course': registration.course,
                        'result': registration.result,
                        'confirmed': registration.confirmed,
                        'owner': registration.owner,
                    }
                    for registration in self._registrations.values()
                ],
                'statements': [self._statement_dict(item) for item in self._statements.values()],
                'corrections': [
                    self._correction_dict(item) for item in self._corrections.values()
                ],
                'claims': [dict(claim) for claim in self._claims.values()],
            }
        )

    def save(self, path):
        """把完整状态写入 JSON 文件，供下次继续办理。"""

        path = Path(path)
        path.write_text(
            json.dumps(self.snapshot(), ensure_ascii=False, indent=2), encoding='utf-8'
        )
        return path

    @classmethod
    def load(cls, path, directory):
        """先读入原始资料，再以保存的状态覆盖，恢复更正与出示进度。"""

        ledger = cls.from_directory(directory)
        state = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(state, dict):
            raise ValidationError('状态文件应为对象')
        # 原始来源必须与状态一致，避免把状态套到另一组资料上。
        for item in state.get('subjects', []):
            if 'registration' in item:
                known = ledger._disputes.get(item['id'])
                if known is None:
                    raise ValidationError(f'状态中的争议 {item["id"]} 不在资料中')
                known.update(item)
            else:
                known = ledger._bindings.get(item['id'])
                if known is None:
                    raise ValidationError(f'状态中的核验 {item["id"]} 不在资料中')
                known.site = item['site']
                known.alias = item['alias']
                known.person = item['person']
                known.at = item['at']
                known.end = item.get('end')
        for item in state.get('registrations', []):
            known = ledger._registrations.get(item['id'])
            if known is None:
                raise ValidationError(f'状态中的注册 {item["id"]} 不在资料中')
            known.owner = item.get('owner')
        for item in state.get('statements', []):
            existing = ledger._statements.get(item['id'])
            if existing is None:
                # 办理中新出具的证明，按已出具状态补入。
                ledger._statements[item['id']] = Statement(
                    id=item['id'],
                    audience=item['audience'],
                    release_by=item['release_by'],
                    registration=item['registration'],
                    requested_at=item.get('requested_at'),
                    issued_at=item.get('issued_at'),
                    received_at=item.get('received_at'),
                    status=item.get('status', REQUESTED),
                    snapshot={
                        'course': item['course'],
                        'result': item['result'],
                    },
                    valid_until=item.get('valid_until'),
                    corrects=list(item.get('corrects', [])),
                    superseded_by=item.get('superseded_by'),
                    needs_correction=bool(item.get('needs_correction', False)),
                    correction_id=item.get('correction_id'),
                    voided_at=item.get('voided_at'),
                )
            else:
                existing.status = item.get('status', existing.status)
                existing.requested_at = item.get('requested_at')
                existing.issued_at = item.get('issued_at')
                existing.received_at = item.get('received_at')
                existing.valid_until = item.get('valid_until')
                existing.corrects = list(item.get('corrects', []))
                existing.superseded_by = item.get('superseded_by')
                existing.needs_correction = bool(item.get('needs_correction', False))
                existing.correction_id = item.get('correction_id')
                existing.voided_at = item.get('voided_at')
        for item in state.get('corrections', []):
            ledger._corrections[item['id']] = Correction(
                id=item['id'],
                site=item['site'],
                alias=item['alias'],
                registration=item['registration'],
                from_person=item.get('from_person'),
                to_person=item['to_person'],
                status=item['status'],
                filed_at=item['filed_at'],
                note=item.get('note'),
                origin=item.get('origin', 'filed'),
                decided_at=item.get('decided_at'),
                reason=item.get('reason'),
            )
        ledger._claims = {
            item['id']: dict(item) for item in state.get('claims', [])
        }
        ledger.now = state.get('now', ledger.now)
        ledger._restore_counters()
        return ledger

    def _restore_counters(self):
        for kind, table in (
            ('correction', self._corrections),
            ('statement', self._statements),
            ('claim', self._claims),
        ):
            prefix = {'correction': 'corr', 'statement': 'stmt', 'claim': 'claim'}[kind]
            highest = 0
            for name in table:
                if name.startswith(f'{prefix}-') and name[len(prefix) + 1:].isdigit():
                    highest = max(highest, int(name[len(prefix) + 1:]))
            self._counters[kind] = max(self._counters[kind], highest)


class _Binding:
    """一条核验事实：某站把某个本地号登记到某人名下。

    ``end`` 用来表示班次或任命的结束；结束时刻不计入有效时段。只用于展示有效性，
    不改变历史注册的归属。
    """

    __slots__ = ('id', 'site', 'alias', 'person', 'at', 'end')

    def __init__(self, id, site, alias, person, at, end=None):
        self.id = id
        self.site = site
        self.alias = alias
        self.person = person
        self.at = at
        self.end = end

    def active_at(self, at):
        return _covers(self.at, self.end, at)

    def as_dict(self):
        return {
            'id': self.id,
            'site': self.site,
            'alias': self.alias,
            'person': self.person,
            'at': self.at,
            'end': self.end,
        }


class _View:
    def __init__(self, ledger):
        self._ledger = ledger

    def _at(self, at):
        if at is None:
            return self._ledger.now
        at = _time(at, 'at', 'query')
        return at


class VerifierView(_View):
    """人员核验经办：可以核对来源、受理和确认更正、追查证明。"""

    def sources(self):
        """核对三份来源的全部记录。"""

        return {
            'subjects': [
                binding.as_dict() for binding in self._ledger._bindings.values()
            ] + [copy.deepcopy(dispute) for dispute in self._ledger._disputes.values()],
            'registrations': [
                {
                    'id': item.id,
                    'site': item.site,
                    'alias': item.alias,
                    'course': item.course,
                    'result': item.result,
                    'confirmed': item.confirmed,
                }
                for item in self._ledger._registrations.values()
            ],
            'statements': [
                self._ledger._statement_dict(item)
                for item in self._ledger._statements.values()
            ],
        }

    def bindings(self, *, person=None, site=None, alias=None, at=None):
        when = self._at(at)
        result = []
        for binding in self._ledger._bindings.values():
            if person is not None and binding.person != person:
                continue
            if site is not None and binding.site != site:
                continue
            if alias is not None and binding.alias != alias:
                continue
            item = binding.as_dict()
            item['active'] = binding.active_at(when)
            result.append(item)
        return sorted(result, key=lambda item: (item['at'], item['id']))

    def registrations(self, *, person=None, site=None, alias=None):
        result = []
        for registration in self._ledger._registrations.values():
            if site is not None and registration.site != site:
                continue
            if alias is not None and registration.alias != alias:
                continue
            item = self._ledger._registration_dict(registration, include_sources=True)
            if person is not None and person != item['owner'] and person not in item['suggested']:
                continue
            result.append(item)
        return sorted(result, key=lambda item: item['id'])

    def registration(self, registration_id):
        return self._ledger._registration_dict(
            self._ledger._registration(registration_id), include_sources=True
        )

    def provenance(self, registration_id):
        """核对某次注册的来源：本地号绑定、争议、更正、证明与认领。"""

        registration = self._ledger._registration(registration_id)
        binding = self._ledger._binding_for(registration.site, registration.alias)
        return {
            'registration': self.registration(registration_id),
            'binding': binding.as_dict() if binding is not None else None,
            'disputes': [
                copy.deepcopy(dispute)
                for dispute in self._ledger._disputes.values()
                if dispute['registration'] == registration_id
            ],
            'corrections': [
                self._ledger._correction_dict(correction)
                for correction in self._ledger._corrections.values()
                if correction.registration == registration_id
            ],
            'statements': [
                self._ledger._statement_dict(statement)
                for statement in self._ledger._statements.values()
                if statement.registration == registration_id
            ],
            'claims': [
                self._ledger._claim_dict(claim)
                for claim in self._ledger._claims.values()
                if claim['registration'] == registration_id
            ],
        }

    def statements(self, *, release_by=None, audience=None, registration=None, at=None):
        result = []
        for statement in self._ledger._statements.values():
            if release_by is not None and statement.release_by != release_by:
                continue
            if audience is not None and statement.audience != audience:
                continue
            if registration is not None and statement.registration != registration:
                continue
            result.append(self._ledger._statement_dict(statement, at=self._at(at)))
        return sorted(result, key=lambda item: (item['issued_at'] or item['requested_at'] or 0, item['id']))

    def statement(self, statement_id, *, at=None):
        statement = self._ledger._statements.get(statement_id)
        if statement is None:
            raise NotFound(f'没有证明 {statement_id}')
        return self._ledger._statement_dict(statement, at=self._at(at))

    def corrections(self, *, status=None, registration=None):
        return [
            self._ledger._correction_dict(correction)
            for correction in self._ledger._corrections.values()
            if (status is None or correction.status == status)
            and (registration is None or correction.registration == registration)
        ]

    def disputes(self, *, status=None, registration=None):
        return [
            copy.deepcopy(dispute)
            for dispute in self._ledger._disputes.values()
            if (status is None or dispute['status'] == status)
            and (registration is None or dispute['registration'] == registration)
        ]

    def claims(self, *, person=None, registration=None, status=None):
        return [
            self._ledger._claim_dict(claim)
            for claim in self._ledger._claims.values()
            if (person is None or claim['person'] == person)
            and (registration is None or claim['registration'] == registration)
            and (status is None or claim['status'] == status)
        ]

    def file_correction(self, registration_id, to_person, *, from_person=None,
                        note=None, at=None):
        """受理一次只涉及该课程注册的归属更正。"""

        correction = self._ledger._file_correction(
            registration_id, to_person, from_person=from_person, note=note, at=at
        )
        return self._ledger._correction_dict(correction)

    def confirm_correction(self, correction_id, *, at=None):
        correction = self._ledger._confirm_correction(correction_id, at=at)
        return self._ledger._correction_dict(correction)

    def reject_correction(self, correction_id, *, reason=None, at=None):
        correction = self._ledger._reject_correction(correction_id, reason=reason, at=at)
        return self._ledger._correction_dict(correction)

    def confirm_dispute(self, dispute_id, *, to_person=None, at=None):
        correction = self._ledger._confirm_dispute(dispute_id, to_person=to_person, at=at)
        return self._ledger._correction_dict(correction)

    def reject_dispute(self, dispute_id, *, reason=None, at=None):
        return copy.deepcopy(self._ledger._reject_dispute(dispute_id, reason=reason, at=at))

    def pending(self):
        """核验经办手上未办结的事项：更正、争议与待补正的证明。"""

        return {
            'corrections': self.corrections(status=FILED),
            'disputes': self.disputes(status='open'),
            'needs_correction': [
                item for item in self.statements() if item['needs_correction']
            ],
        }

    def trace(self, statement_id):
        root, chain, corrections, disputes, claims = self._ledger._trace(statement_id)
        return {
            'root': self._ledger._statement_dict(root),
            'chain': [self._ledger._statement_dict(item) for item in chain],
            'corrections': [self._ledger._correction_dict(item) for item in corrections],
            'disputes': [copy.deepcopy(item) for item in disputes],
            'claims': [self._ledger._claim_dict(item) for item in claims],
        }

    def snapshot(self):
        return self._ledger.snapshot()


class StationView(_View):
    """站点：只能看到并使用本站的本地号、课程注册和自己名下出具的材料。

    站点按本方编号办事，不接触统一人员编号，也不接触其它站点的编号或材料。
    """

    def __init__(self, ledger, site):
        super().__init__(ledger)
        self.site = site

    def _registration(self, registration_id):
        registration = self._ledger._registrations.get(registration_id)
        if registration is None or registration.site != self.site:
            raise NotFound(f'本站在自己的编号中没有注册 {registration_id}')
        return registration

    def _project_registration(self, registration):
        owner, disputed = self._ledger._resolve(registration)
        return {
            'id': registration.id,
            'site': registration.site,
            'alias': registration.alias,
            'course': registration.course,
            'result': registration.result,
            'completed': registration.completed,
            'disputed': disputed,
            'correction_pending': self._ledger._open_correction(registration.id) is not None,
        }

    def _project_statement(self, statement, at):
        valid, reason = self._ledger._validity(statement, at)
        return {
            'id': statement.id,
            'registration': statement.registration,
            'audience': statement.audience,
            'course': statement.snapshot['course'],
            'result': statement.snapshot['result'],
            'issued_at': statement.issued_at,
            'received_at': statement.received_at,
            'valid_until': statement.valid_until,
            'status': statement.status,
            'needs_correction': statement.needs_correction,
            'current': valid,
            'invalid_reason': reason,
        }

    def bindings(self, *, alias=None, at=None):
        """本方的本地号登记；不返回人员编号。"""

        when = self._at(at)
        result = []
        for binding in self._ledger._bindings.values():
            if binding.site != self.site:
                continue
            if alias is not None and binding.alias != alias:
                continue
            result.append(
                {
                    'id': binding.id,
                    'alias': binding.alias,
                    'at': binding.at,
                    'active': binding.active_at(when),
                }
            )
        return sorted(result, key=lambda item: (item['at'], item['id']))

    def registrations(self, *, alias=None):
        return [
            self._project_registration(registration)
            for registration in sorted(
                self._ledger._registrations.values(), key=lambda item: item.id
            )
            if registration.site == self.site
            and (alias is None or registration.alias == alias)
        ]

    def registration(self, registration_id):
        return self._project_registration(self._registration(registration_id))

    def statements(self, *, at=None):
        when = self._at(at)
        return [
            self._project_statement(statement, when)
            for statement in sorted(
                self._ledger._statements.values(), key=lambda item: item.id
            )
            if self._registration_of(statement) is not None
        ]

    def statement(self, statement_id, *, at=None):
        statement = self._ledger._statements.get(statement_id)
        if statement is None or self._registration_of(statement) is None:
            raise NotFound(f'本站没有证明 {statement_id}')
        return self._project_statement(statement, self._at(at))

    def _registration_of(self, statement):
        registration = self._ledger._registrations.get(statement.registration)
        if registration is None or registration.site != self.site:
            return None
        return registration

    def corrections(self):
        """本站受理过的更正，不显示人员编号。"""

        return [
            {
                'id': correction.id,
                'registration': correction.registration,
                'alias': correction.alias,
                'status': correction.status,
                'filed_at': correction.filed_at,
                'decided_at': correction.decided_at,
                'note': correction.note,
                'reason': correction.reason,
                'origin': correction.origin,
            }
            for correction in self._ledger._corrections.values()
            if self._owns_registration(correction.registration)
        ]

    def _owns_registration(self, registration_id):
        registration = self._ledger._registrations.get(registration_id)
        return registration is not None and registration.site == self.site

    def file_correction(self, registration_id, to_person, *, note=None, at=None):
        """站点就本方编号下的某次课程注册转交一项更正，待核验经办确认。

        站点不能确认更正，也不因提出更正而看到统一人员编号。
        """

        correction = self._ledger._file_correction(
            registration_id,
            to_person,
            note=note,
            at=at,
            site_scope=self.site,
            origin='station',
        )
        return {
            'id': correction.id,
            'registration': correction.registration,
            'alias': correction.alias,
            'status': correction.status,
            'filed_at': correction.filed_at,
            'note': correction.note,
            'origin': correction.origin,
        }


class PersonView(_View):
    """学员本人：只看到自己的注册与本人出具的证明。"""

    def __init__(self, ledger, person):
        super().__init__(ledger)
        self.person = person

    def registrations(self):
        return [
            self._ledger._registration_dict(registration, viewer=self.person)
            for registration in sorted(
                self._ledger._registrations.values(), key=lambda item: item.id
            )
            if self._ledger._visible_to_person(registration, self.person)
        ]

    def registration(self, registration_id):
        registration = self._ledger._registration(registration_id)
        if not self._ledger._visible_to_person(registration, self.person):
            raise NotFound(f'{self.person} 没有注册 {registration_id}')
        return self._ledger._registration_dict(registration, viewer=self.person)

    def statements(self, *, at=None):
        return [
            self._ledger._statement_dict(statement, at=self._at(at))
            for statement in sorted(
                self._ledger._statements.values(), key=lambda item: item.id
            )
            if statement.release_by == self.person
        ]

    def statement(self, statement_id, *, at=None):
        statement = self._ledger._statements.get(statement_id)
        if statement is None or statement.release_by != self.person:
            raise NotFound(f'{self.person} 没有证明 {statement_id}')
        return self._ledger._statement_dict(statement, at=self._at(at))

    def request(self, registration_id, audience, *, at=None, valid_until=None):
        """提出向指定接收方出示指定课程的申请；争议中也可以提出，但不能完成。"""

        statement = self._ledger._request_statement(
            self.person,
            registration_id,
            audience,
            at=at,
            valid_until=valid_until,
        )
        return self._ledger._statement_dict(statement)

    def complete(self, statement_id, *, at=None):
        statement = self._ledger._complete_statement(self.person, statement_id, at=at)
        return self._ledger._statement_dict(statement)

    def present(self, registration_id, audience, *, at=None, valid_until=None):
        """一步完成向指定接收方的出示。归属有争议时不做任何改动。"""

        registration = self._ledger._registration(registration_id)
        if not self._ledger._visible_to_person(registration, self.person):
            raise NotFound(f'{self.person} 没有注册 {registration_id}')
        owner, disputed = self._ledger._resolve(registration)
        if disputed:
            raise Disputed(f'注册 {registration_id} 的归属尚待确认，出示暂不能完成')
        if owner != self.person:
            raise OwnershipReassigned(f'注册 {registration_id} 已不属于 {self.person}')
        statement = self._ledger._request_statement(
            self.person,
            registration_id,
            audience,
            at=at,
            valid_until=valid_until,
        )
        statement = self._ledger._complete_statement(self.person, statement.id, at=at)
        return self._ledger._statement_dict(statement)

    def cancel(self, statement_id, *, at=None):
        statement = self._ledger._cancel_statement(self.person, statement_id, at=at)
        return self._ledger._statement_dict(statement)

    def claim(self, registration_id, *, at=None):
        """认领一次已完成课程的成果。归属未决时不能认领。"""

        return self._ledger._claim_dict(
            self._ledger._claim(self.person, registration_id, at=at)
        )

    def claims(self):
        return [
            self._ledger._claim_dict(claim)
            for claim in self._ledger._claims.values()
            if claim['person'] == self.person
        ]

    def pending(self):
        """本人可以继续办理的事项：待完成的出示与可认领的成果。"""

        registrations = []
        for registration in sorted(
            self._ledger._registrations.values(), key=lambda item: item.id
        ):
            item = self._ledger._registration_dict(registration, viewer=self.person)
            if item['disputed'] or not item['completed']:
                continue
            if item['owner'] == self.person:
                claimed = bool(item['claims'])
                registrations.append(
                    {
                        'registration': item['id'],
                        'course': item['course'],
                        'claimable': not claimed,
                    }
                )
        statements = [
            self._ledger._statement_dict(statement)
            for statement in sorted(
                self._ledger._statements.values(), key=lambda item: item.id
            )
            if statement.release_by == self.person and statement.status == REQUESTED
        ]
        return {'presentations': statements, 'registrations': registrations}

    def trace(self, statement_id):
        statement = self._ledger._statements.get(statement_id)
        if statement is None or statement.release_by != self.person:
            raise NotFound(f'{self.person} 没有证明 {statement_id}')
        return self._ledger.verifier().trace(statement_id)


class RecipientView(_View):
    """接收方：只持有交给自己的证明，只核对其中项目与当前有效性。"""

    def __init__(self, ledger, audience):
        super().__init__(ledger)
        self.audience = audience

    def _held(self, statement_id):
        statement = self._ledger._statements.get(statement_id)
        # 不是交给本接收方的证明一律视为不存在，避免探测。
        if (
            statement is None
            or statement.audience != self.audience
            or statement.status not in (ISSUED, RECEIVED)
        ):
            raise NotFound(f'本接收方没有证明 {statement_id}')
        return statement

    def _public(self, statement, at):
        valid, reason = self._ledger._validity(statement, at)
        replacement = None
        if statement.superseded_by is not None:
            replacement = {
                'statement': statement.superseded_by,
                'status': self._ledger._statements[statement.superseded_by].status,
            }
        return {
            'statement': statement.id,
            'audience': statement.audience,
            'course': statement.snapshot['course'],
            'result': statement.snapshot['result'],
            'issued_at': statement.issued_at,
            'received_at': statement.received_at,
            'valid_until': statement.valid_until,
            'status': statement.status,
            'current': valid,
            'needs_correction': statement.needs_correction,
            'replacement': replacement,
            'invalid_reason': reason,
        }

    def remediation(self, *, at=None):
        """列出本接收方手上仍待补正的证明，以及已经发出的补正件。"""

        when = self._at(at)
        pending, supplied = [], []
        for statement in sorted(
            self._ledger._statements.values(), key=lambda item: item.id
        ):
            if statement.audience != self.audience or statement.status not in (ISSUED, RECEIVED):
                continue
            if statement.needs_correction:
                pending.append(self._public(statement, when))
            if statement.corrects:
                supplied.append(self._public(statement, when))
        return {'pending': pending, 'supplied': supplied}

    def held(self, *, at=None):
        when = self._at(at)
        return [
            self._public(statement, when)
            for statement in sorted(
                self._ledger._statements.values(),
                key=lambda item: (item.issued_at or 0, item.id),
            )
            if statement.audience == self.audience
            and statement.status in (ISSUED, RECEIVED)
        ]

    def verify(self, statement_id, *, at=None):
        """核对持有的证明：只返回其中项目与当前有效性。"""

        return self._public(self._held(statement_id), self._at(at))

    def receive(self, statement_id, *, at=None):
        """签收已经出具给本接收方的证明；若它是补正件，原证明随之补正完毕。"""

        statement = self._held(statement_id)
        if statement.status != RECEIVED:
            when = self._stamp_receive(statement, at)
            statement.received_at = when
            statement.status = RECEIVED
            for original_id in statement.corrects:
                original = self._ledger._statements.get(original_id)
                if (
                    original is not None
                    and original.audience == statement.audience
                    and original.superseded_by == statement.id
                ):
                    original.needs_correction = False
        return self._public(statement, self._at(at))

    def _stamp_receive(self, statement, at):
        when = self._ledger._stamp(at)
        if statement.issued_at is not None and when < statement.issued_at:
            raise InvalidState('签收时间不能早于出具时间')
        return when
