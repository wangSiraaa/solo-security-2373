"""临时准备便签的寿命：对账依据、交回、撤读、销除与离线办理。"""

import unittest

from caldesk.notes import (NoteCabinet, NoteError, NoteState, PreparationNote)
from caldesk.scenario import build_world
from caldesk.time_utils import local

RID = local(2026, 11, 18, 10, 0)     # 原实例（隔周周三 10:00）
FIRST = local(2026, 11, 4, 16, 0)    # 第一次改到的时段
SECOND = local(2026, 11, 5, 16, 0)   # 再次改到的时段
T_FIRST = local(2026, 11, 1, 9, 0)   # 第一次改动确认时刻
T_SECOND = local(2026, 11, 2, 9, 0)  # 第二次改动确认时刻
T_ISSUE = local(2026, 11, 2, 12, 0)  # 对账依据出具时刻
T_HANDOVER = local(2026, 11, 3, 9, 0)  # 具备交接资格的时刻


def _note(note_id, client, disposal="RETURN", retention=False,
          usage_until=FIRST, archive_box=""):
    return PreparationNote(
        note_id, client=client, trustee="desk-north",
        uid="north-biweekly", recurrence_id=RID,
        body=f"{client}的会谈提纲", usage_until=usage_until,
        archive_box=archive_box, disposal=disposal,
        retention_authorized=retention)


def _cabinet_after_second_reschedule():
    """同一受托柜：甲的临时委托已完成，乙刚延长一回，丙约定到期销除。

    会面（11-18 原实例）先改到 11-04 16:00，再次改日到 11-05 16:00；
    三张便签都在第一次改约后按当时现行委托期限交办。
    """
    world = build_world()
    world.engine.reschedule_instance("north-biweekly", RID, FIRST, None,
                                     moment=T_FIRST)
    stmt1 = world.engine.reconciliation_statement(
        "north-biweekly", RID, T_FIRST)
    cabinet = NoteCabinet("cabinet-1")
    cabinet.receive_statement(stmt1, T_FIRST)
    cabinet.submit(_note("N-甲", "当事人甲", disposal="RETURN",
                         archive_box="甲-私档-2026"), T_FIRST)
    cabinet.submit(_note("N-乙", "当事人乙", disposal="RETURN", retention=True,
                         archive_box="乙-私档-2026"), T_FIRST)
    cabinet.submit(_note("N-丙", "当事人丙", disposal="DESTROY"), T_FIRST)
    # 一场会面再次改日
    world.engine.reschedule_instance("north-biweekly", RID, SECOND, None,
                                     moment=T_SECOND)
    stmt2 = world.engine.reconciliation_statement(
        "north-biweekly", RID, T_ISSUE)
    return world, cabinet, stmt2


class ReconciliationStatementTests(unittest.TestCase):
    def test_statement_distinguishes_current_previous_and_confirmed(self):
        world, _cabinet, stmt = _cabinet_after_second_reschedule()
        self.assertEqual(stmt.issuer, "desk-north")
        self.assertEqual(stmt.current.start, SECOND)           # 现行委托期限
        self.assertEqual(stmt.current.confirmed_at, T_SECOND)
        self.assertEqual(stmt.previous.start, FIRST)           # 上一接待任期
        self.assertEqual(stmt.previous.confirmed_at, T_FIRST)
        self.assertEqual(stmt.change_confirmed_at, T_SECOND)   # 改动已确认时刻

    def test_statement_without_changes_has_no_previous(self):
        world = build_world()
        stmt = world.engine.reconciliation_statement(
            "north-biweekly", RID, T_FIRST)
        self.assertEqual(stmt.current.start, RID)
        self.assertIsNone(stmt.previous)
        self.assertIsNone(stmt.change_confirmed_at)

    def test_cancellation_makes_all_notes_due_at_confirmed_moment(self):
        world = build_world()
        world.engine.cancel_instance("north-biweekly", RID, moment=T_FIRST)
        stmt = world.engine.reconciliation_statement(
            "north-biweekly", RID, T_ISSUE)
        self.assertIsNone(stmt.current)                 # 委托已结束
        self.assertEqual(stmt.previous.start, RID)
        self.assertEqual(stmt.change_confirmed_at, T_FIRST)
        cabinet = NoteCabinet("cabinet-1")
        cabinet.submit(_note("N-Z", "当事人甲", retention=True,
                             usage_until=RID, archive_box="甲-私档-2026"),
                       local(2026, 10, 30, 9, 0))
        cabinet.receive_statement(stmt, T_ISSUE)
        # 取消后连授权保留的便签也到期撤读，但仍只能交回、不得销除
        self.assertEqual(cabinet.valid_notes_for("desk-north", T_ISSUE), [])
        with self.assertRaises(NoteError):
            cabinet.destroy_note("N-Z", T_HANDOVER)
        cabinet.return_note("N-Z", T_HANDOVER, handover_authorized=True)
        self.assertEqual(cabinet.entrance_lookup("N-Z", T_HANDOVER), "已交回")


class NoteLifetimeTests(unittest.TestCase):
    def test_second_reschedule_settles_notes_piece_by_piece(self):
        """办一路：新时间确认后分件履行返还。"""
        _world, cabinet, stmt2 = _cabinet_after_second_reschedule()
        receipts = cabinet.receive_statement(stmt2, T_ISSUE)
        # 乙授权延长保留：真实改约把时限移到新确认任期，留 EXTEND 凭件
        self.assertEqual([(r.note_id, r.action) for r in receipts],
                         [("N-乙", "EXTEND")])
        # 甲、丙未授权保留：使用期止于改动确认时刻，当即撤读
        self.assertEqual(
            {n.note_id for n in cabinet.valid_notes_for("desk-north", T_ISSUE)},
            {"N-乙"})
        # 甲的临时委托已经完成：先交回甲这张（分件履行）
        r1 = cabinet.return_note("N-甲", T_HANDOVER, handover_authorized=True)
        self.assertEqual(r1.action, "RETURN")
        # 接待入口查到“已交回”而不是继续可读
        self.assertEqual(cabinet.entrance_lookup("N-甲", T_HANDOVER), "已交回")
        self.assertNotIn(
            "N-甲",
            {n.note_id for n in cabinet.valid_notes_for("desk-north",
                                                        T_HANDOVER)})
        # 真正落到委托方私档的归档格
        boxes = cabinet.private_archive("当事人甲")
        self.assertEqual([n.note_id for n in boxes["甲-私档-2026"]], ["N-甲"])
        # 丙约定到期销除且无保留授权：执行销除，凭件可查
        r3 = cabinet.destroy_note("N-丙", T_HANDOVER)
        self.assertEqual(r3.action, "DESTROY")
        self.assertEqual(cabinet.entrance_lookup("N-丙", T_HANDOVER), "已销除")
        self.assertEqual([r.action for r in cabinet.receipts_for("N-丙")],
                         ["SUBMIT", "DESTROY"])
        # 乙刚延长一回：新时限前仍有效
        self.assertEqual(
            cabinet.entrance_lookup("N-乙", local(2026, 11, 5, 15, 0)), "可读")

    def test_fixed_statement_only_retention_authorization_changes_lifetime(self):
        _world, cabinet, stmt2 = _cabinet_after_second_reschedule()
        cabinet.receive_statement(stmt2, T_ISSUE)
        # 再收一份内容相同的凭据：任何时限都不再移动
        self.assertEqual(cabinet.receive_statement(stmt2, T_ISSUE), [])
        # 授权者被顺延且不得销除；未授权者到期可销除
        with self.assertRaises(NoteError):
            cabinet.destroy_note("N-乙", local(2026, 11, 6, 9, 0))
        r = cabinet.destroy_note("N-丙", T_HANDOVER)
        self.assertEqual(r.action, "DESTROY")

    def test_return_requires_due_and_handover_qualification(self):
        _world, cabinet, stmt2 = _cabinet_after_second_reschedule()
        cabinet.receive_statement(stmt2, T_ISSUE)
        # 不具备交接资格：不能交回
        with self.assertRaises(NoteError):
            cabinet.return_note("N-甲", T_ISSUE)
        # 使用期未满（乙已顺延到 11-05 16:00）：不能提前交回
        with self.assertRaises(NoteError):
            cabinet.return_note("N-乙", T_ISSUE, handover_authorized=True)

    def test_seal_batch_then_return_when_handover_qualified(self):
        """另一路：先封存到期批，具备交接资格时统一交回。"""
        _world, cabinet, stmt2 = _cabinet_after_second_reschedule()
        cabinet.receive_statement(stmt2, T_ISSUE)
        sealed = cabinet.seal_due(T_ISSUE)
        self.assertEqual({r.note_id for r in sealed}, {"N-甲", "N-丙"})
        self.assertEqual(cabinet.entrance_lookup("N-甲", T_ISSUE), "已封存")
        self.assertEqual(
            {n.note_id for n in cabinet.valid_notes_for("desk-north", T_ISSUE)},
            {"N-乙"})
        # 封存后按各自约定统一办结
        cabinet.return_note("N-甲", T_HANDOVER, handover_authorized=True)
        cabinet.destroy_note("N-丙", T_HANDOVER)
        self.assertEqual(cabinet.entrance_lookup("N-甲", T_HANDOVER), "已交回")
        self.assertEqual(cabinet.entrance_lookup("N-丙", T_HANDOVER), "已销除")

    def test_destroy_requires_expiry_and_no_retention_authorization(self):
        world = build_world()
        stmt0 = world.engine.reconciliation_statement(
            "north-biweekly", RID, T_FIRST)
        cabinet = NoteCabinet("cabinet-1")
        cabinet.receive_statement(stmt0, T_FIRST)
        cabinet.submit(_note("N-X", "当事人甲", disposal="DESTROY",
                             usage_until=RID), T_FIRST)
        cabinet.submit(_note("N-Y", "当事人乙", disposal="RETURN",
                             usage_until=RID, archive_box="乙-私档-2026"),
                       T_FIRST)
        # 未过寿命：不能销除
        with self.assertRaises(NoteError):
            cabinet.destroy_note("N-X", local(2026, 11, 10, 9, 0))
        # 约定交回的便签不能销除
        with self.assertRaises(NoteError):
            cabinet.destroy_note("N-Y", local(2026, 11, 19, 9, 0))
        # 过寿命、无保留授权、约定销除：执行并留凭件，内容真正清除
        r = cabinet.destroy_note("N-X", local(2026, 11, 19, 9, 0))
        self.assertEqual(r.action, "DESTROY")
        self.assertEqual(cabinet.entrance_lookup(
            "N-X", local(2026, 11, 19, 9, 0)), "已销除")
        note = cabinet._notes["N-X"]
        self.assertEqual(note.body, "")

    def test_returned_note_cannot_be_relent_to_another_duty_desk(self):
        _world, cabinet, stmt2 = _cabinet_after_second_reschedule()
        cabinet.receive_statement(stmt2, T_ISSUE)
        cabinet.return_note("N-甲", T_HANDOVER, handover_authorized=True)
        # 已交回者不在柜上：不能直接重新借给另一值班人
        with self.assertRaises(NoteError):
            cabinet.assign_trustee("N-甲", "desk-south", T_HANDOVER)
        # 仍在手头有效的便签轮值交接是可以的，并留凭件
        r = cabinet.assign_trustee("N-乙", "desk-south", T_ISSUE)
        self.assertEqual(r.action, "REASSIGN")
        self.assertIn(
            "N-乙",
            {n.note_id for n in cabinet.valid_notes_for("desk-south", T_ISSUE)})
        # 另一值班人确有需要，只能由委托方重新交办一张新便签
        cabinet.submit(_note("N-甲2", "当事人甲", usage_until=SECOND,
                             archive_box="甲-私档-2026"), T_ISSUE)
        cabinet.assign_trustee("N-甲2", "desk-south", T_ISSUE)
        self.assertIn(
            "N-甲2",
            {n.note_id for n in cabinet.valid_notes_for("desk-south", T_ISSUE)})

    def test_offline_cabinet_processes_later_note_against_onfile_statement(self):
        _world, cabinet, stmt2 = _cabinet_after_second_reschedule()
        cabinet.receive_statement(stmt2, T_ISSUE)
        # 柜台不连外网：凭已在手的对账依据核对后来一张便签的使用期
        cabinet.submit(_note("N-丁", "当事人丁", usage_until=SECOND,
                             archive_box="丁-私档-2026"), T_ISSUE)
        self.assertIn(
            "N-丁",
            {n.note_id for n in cabinet.valid_notes_for("desk-north", T_ISSUE)})
        # 使用期与现行委托期限不符的，拒收
        with self.assertRaises(NoteError):
            cabinet.submit(_note("N-戊", "当事人戊", usage_until=FIRST), T_ISSUE)
        # 全过程无需联机：动作凭件已在本地日志，可事后核对
        self.assertTrue(cabinet.journal())
        self.assertTrue(all(r.actor == "cabinet-1" for r in cabinet.journal()))


if __name__ == "__main__":
    unittest.main()
