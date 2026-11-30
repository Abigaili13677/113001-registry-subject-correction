"""在项目中办理更正、本人出示与接收方核对，并追查原证明与补正件。

示例（默认读取 ``records/``，状态保存在 ``ledger-state.json``）：

    python3 ledger_cli.py show
    python3 ledger_cli.py confirm-dispute dispute-b p9
    python3 ledger_cli.py present p9 enrol-u co-op-2
    python3 ledger_cli.py receive co-op-2 stmt-1
    python3 ledger_cli.py trace proof-old
    python3 ledger_cli.py verify co-op-2 proof-old

每次写操作都会立即保存状态；``--state`` 可改用别的状态文件，``--reset`` 丢弃已有
状态、只按 ``records/`` 重新开始。
"""

import argparse
import json
import sys
from pathlib import Path

from training_ledger import Ledger, LedgerError

DEFAULT_STATE = Path(__file__).parent / 'ledger-state.json'
DEFAULT_RECORDS = Path(__file__).parent / 'records'


def build_parser():
    parser = argparse.ArgumentParser(description='技术培训登记的分站身份号更正与成果认领')
    parser.add_argument('--directory', type=Path, default=DEFAULT_RECORDS,
                        help='资料目录（默认 records/）')
    parser.add_argument('--state', type=Path, default=DEFAULT_STATE,
                        help='状态文件（默认 ledger-state.json）')
    parser.add_argument('--reset', action='store_true', help='忽略已有状态，按资料重新开始')
    commands = parser.add_subparsers(dest='command', required=True)

    commands.add_parser('show', help='按核验经办视角列出未办结事项')

    file_correction = commands.add_parser('file-correction', help='受理某次课程注册的更正')
    file_correction.add_argument('registration')
    file_correction.add_argument('to_person')
    file_correction.add_argument('--note')

    confirm = commands.add_parser('confirm-correction', help='确认更正')
    confirm.add_argument('correction')

    reject = commands.add_parser('reject-correction', help='驳回更正')
    reject.add_argument('correction')
    reject.add_argument('--reason')

    confirm_dispute = commands.add_parser('confirm-dispute', help='确认归属争议')
    confirm_dispute.add_argument('dispute')
    confirm_dispute.add_argument('to_person', nargs='?')

    reject_dispute = commands.add_parser('reject-dispute', help='驳回归属争议')
    reject_dispute.add_argument('dispute')
    reject_dispute.add_argument('--reason')

    present = commands.add_parser('present', help='本人向指定接收方出示指定课程')
    present.add_argument('person')
    present.add_argument('registration')
    present.add_argument('audience')
    present.add_argument('--valid-until', type=float)

    request = commands.add_parser('request', help='只提出出示申请')
    request.add_argument('person')
    request.add_argument('registration')
    request.add_argument('audience')
    request.add_argument('--valid-until', type=float)

    complete = commands.add_parser('complete', help='完成已提出的出示')
    complete.add_argument('person')
    complete.add_argument('statement')

    receive = commands.add_parser('receive', help='接收方签收证明')
    receive.add_argument('audience')
    receive.add_argument('statement')

    verify = commands.add_parser('verify', help='接收方核对持有的证明')
    verify.add_argument('audience')
    verify.add_argument('statement')
    verify.add_argument('--at', type=float)

    held = commands.add_parser('held', help='接收方列出持有的证明')
    held.add_argument('audience')
    held.add_argument('--at', type=float)

    trace = commands.add_parser('trace', help='追查原证明与后来发出的补正件')
    trace.add_argument('statement')

    return parser


def dispatch(ledger, options):
    verifier = ledger.verifier()
    if options.command == 'show':
        return verifier.pending()
    if options.command == 'file-correction':
        return verifier.file_correction(
            options.registration, options.to_person, note=options.note
        )
    if options.command == 'confirm-correction':
        return verifier.confirm_correction(options.correction)
    if options.command == 'reject-correction':
        return verifier.reject_correction(options.correction, reason=options.reason)
    if options.command == 'confirm-dispute':
        return verifier.confirm_dispute(options.dispute, to_person=options.to_person)
    if options.command == 'reject-dispute':
        return verifier.reject_dispute(options.dispute, reason=options.reason)
    if options.command == 'present':
        return ledger.person(options.person).present(
            options.registration, options.audience, valid_until=options.valid_until
        )
    if options.command == 'request':
        return ledger.person(options.person).request(
            options.registration, options.audience, valid_until=options.valid_until
        )
    if options.command == 'complete':
        return ledger.person(options.person).complete(options.statement)
    if options.command == 'receive':
        return ledger.recipient(options.audience).receive(options.statement)
    if options.command == 'verify':
        return ledger.recipient(options.audience).verify(options.statement, at=options.at)
    if options.command == 'held':
        return ledger.recipient(options.audience).held(at=options.at)
    if options.command == 'trace':
        return verifier.trace(options.statement)
    raise AssertionError(options.command)


def load_ledger(options):
    if options.reset or not options.state.exists():
        return Ledger.from_directory(options.directory)
    return Ledger.load(options.state, options.directory)


def main(argv=None):
    parser = build_parser()
    options = parser.parse_args(argv)
    try:
        ledger = load_ledger(options)
        result = dispatch(ledger, options)
        if options.command not in ('show', 'verify', 'held', 'trace'):
            ledger.save(options.state)
    except LedgerError as error:
        parser.exit(2, f'{error.code}: {error}\n')
    except (OSError, ValueError) as error:
        parser.exit(2, f'{error}\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
