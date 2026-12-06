"""临时准备便签的寿命管理（不连外网的受托柜）。

委托方可以把临时准备便签作为独立交办事项交到接待点的受托柜；
被交办台只能看到手头仍有效的便签。预约一改时间，预约侧出具
*对账依据*（现行委托期限 / 上一接待任期 / 改动已确认时刻），
受托柜凭它与自己的权限办理：

* 真正返还到委托方私档（归档格），接待入口随即查到“已交回”；
* 到期先撤下接待台读权——可整批封存，待具备交接资格再统一交回；
* 对已过寿命、无保留授权的便签执行销除，动作凭件可查。

只有真实改约（对账依据里的新确认任期）才能移动需要保留的时限；
便签自身的保留授权只决定到期后是延长保留还是按约定交回 / 销除。
受托柜不连外网：对账依据是自包含凭据，所有动作逐条记入本地日志，
事后可审计核对。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .model import Series


class NoteError(Exception):
    """便签寿命规则被违反（状态、权限或凭据不符）。"""


class NoteState:
    ACTIVE = "ACTIVE"        # 在手头有效
    SEALED = "SEALED"        # 已封存（到期先撤读，待交接）
    RETURNED = "RETURNED"    # 已交回委托方私档
    DESTROYED = "DESTROYED"  # 已销除


# ---------------------------------------------------------------------------
# 预约侧的对账依据
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TermView:
    """一个接待任期的对账视图。"""

    start: datetime
    end: datetime
    confirmed_at: datetime | None   # 该任期被确认的时刻（原始排期为 None）


@dataclass(frozen=True)
class ReconciliationStatement:
    """预约侧交出的对账依据：自包含，离线受托柜凭此办理。"""

    uid: str
    recurrence_id: datetime              # 原实例标识
    issuer: str                          # 出具方（预约台）
    issued_at: datetime                  # 出具时刻
    current: TermView | None             # 现行委托期限（None = 已取消）
    previous: TermView | None            # 上一接待任期（被最近改动取代）
    change_confirmed_at: datetime | None  # 最近一次改动的确认时刻


def reconciliation_from_series(series: Series, recurrence_id: datetime,
                               issued_at: datetime,
                               issuer: str = "") -> ReconciliationStatement:
    """从内档周期事件重建对账依据。

    被取代的旧例外仍留在 ``series.overrides`` 里（SEQUENCE 较小），
    据此分清“上一接待任期”与“现行委托期限”。
    """
    if recurrence_id not in series.expand():
        raise ValueError("RECURRENCE-ID 不是该周期的真实实例")
    duration = series.end - series.start
    terms = [TermView(start=recurrence_id, end=recurrence_id + duration,
                      confirmed_at=None)]
    change_confirmed_at = None
    cancelled = False
    relevant = sorted((ov for ov in series.overrides
                       if ov.recurrence_id == recurrence_id),
                      key=lambda ov: ov.sequence)
    for ov in relevant:
        change_confirmed_at = ov.confirmed_at
        cancelled = ov.cancelled
        if ov.is_reschedule:
            terms.append(TermView(start=ov.new_start,
                                  end=ov.new_start + duration,
                                  confirmed_at=ov.confirmed_at))
    if cancelled:
        current, previous = None, terms[-1]
    else:
        current = terms[-1]
        previous = terms[-2] if len(terms) > 1 else None
    return ReconciliationStatement(
        uid=series.uid, recurrence_id=recurrence_id, issuer=issuer,
        issued_at=issued_at, current=current, previous=previous,
        change_confirmed_at=change_confirmed_at)


# ---------------------------------------------------------------------------
# 便签与动作凭件
# ---------------------------------------------------------------------------

class PreparationNote:
    """临时准备便签（委托方的独立交办事项）。

    ``usage_until`` 是事先约好的使用期，对外只读：只有真实改约（受托柜
    收到新的对账依据）才能移动它，委托方与值班人都不能单方更改。
    """

    def __init__(self, note_id: str, client: str, trustee: str, uid: str,
                 recurrence_id: datetime, body: str, usage_until: datetime,
                 archive_box: str = "", disposal: str = "RETURN",
                 retention_authorized: bool = False) -> None:
        if disposal not in ("RETURN", "DESTROY"):
            raise ValueError(f"未知的到期处置约定: {disposal!r}")
        self.note_id = note_id
        self.client = client                # 委托方
        self.trustee = trustee              # 受托人（当前值班的被交办台）
        self.uid = uid
        self.recurrence_id = recurrence_id  # 所准备的预约实例
        self.body = body                    # 便签内容（私密，仅受托人可读）
        self._usage_until = usage_until
        self.archive_box = archive_box      # 交回后落入委托方私档的归档格
        self.disposal = disposal            # 事先约好的到期处置
        self.retention_authorized = retention_authorized  # 委托方授权延长保留
        self.state = NoteState.ACTIVE
        # 委托是否存续：取消后保留授权随之失效，便签只能交回、不能续命
        self._commission_open = True

    @property
    def usage_until(self) -> datetime:
        """事先约好的使用期（只能被真实改约移动）。"""
        return self._usage_until


@dataclass(frozen=True)
class NoteActionReceipt:
    """受托柜动作凭件（留在本地日志，离线可查、事后可核对）。"""

    action_id: str
    note_id: str
    action: str         # "SUBMIT" | "EXTEND" | "SEAL" | "RETURN" | "DESTROY" | "REASSIGN"
    actor: str          # 受托柜标识
    moment: datetime
    detail: str


class NoteCabinet:
    """不连外网的受托柜：便签的受托人、保留授权、归档格与动作日志。"""

    def __init__(self, cabinet_id: str) -> None:
        self.cabinet_id = cabinet_id
        self._notes: dict[str, PreparationNote] = {}
        self._statements: dict[tuple[str, datetime], ReconciliationStatement] = {}
        self._archive: dict[str, dict[str, list[PreparationNote]]] = {}
        self._journal: list[NoteActionReceipt] = []
        self._seq = 0

    # ------------------------------------------------------------------
    # 交办与对账
    # ------------------------------------------------------------------
    def submit(self, note: PreparationNote, moment: datetime) -> NoteActionReceipt:
        """委托方交办一张新便签。

        已在手的对账依据足以离线核对：使用期必须按现行委托期限约定；
        委托已结束（取消）的实例拒收。
        """
        if note.note_id in self._notes:
            raise NoteError(f"便签 {note.note_id} 已登记，旧件不能重新交办")
        stmt = self._statements.get((note.uid, note.recurrence_id))
        if stmt is not None:
            if stmt.current is None:
                raise NoteError("该预约委托已结束，受托柜拒收新便签")
            if note.usage_until != stmt.current.start:
                raise NoteError(
                    "使用期与最新对账依据不符：须按现行委托期限 "
                    f"{stmt.current.start:%Y-%m-%d %H:%M} 约定")
        self._notes[note.note_id] = note
        return self._record(note, "SUBMIT", moment,
                            f"委托方 {note.client} 交办，受托人 {note.trustee}")

    def receive_statement(self, stmt: ReconciliationStatement,
                          moment: datetime) -> list[NoteActionReceipt]:
        """接收预约侧的对账依据（离线自包含凭据）。

        只有真实改约才移动时限：授权延长保留的便签顺延到新确认任期
        （留下 EXTEND 凭件）；未授权保留的便签使用期止于改动确认时刻，
        转为到期应办。内容不变的凭据不移动任何时限。
        """
        key = (stmt.uid, stmt.recurrence_id)
        existing = self._statements.get(key)
        if existing is not None and stmt.issued_at < existing.issued_at:
            raise NoteError("对账依据早于已在手的一份，疑为过期凭据")
        self._statements[key] = stmt
        confirmed = stmt.change_confirmed_at or stmt.issued_at
        receipts: list[NoteActionReceipt] = []
        for note in self._notes.values():
            if note.state != NoteState.ACTIVE:
                continue
            if (note.uid, note.recurrence_id) != key:
                continue
            if stmt.current is not None and stmt.current.start == note.usage_until:
                continue  # 凭据未带来真实变化，时限不动
            if stmt.current is not None and note.retention_authorized:
                old = note.usage_until
                note._usage_until = stmt.current.start
                receipts.append(self._record(
                    note, "EXTEND", moment,
                    f"真实改约确认，保留时限 {old:%Y-%m-%d %H:%M} → "
                    f"{stmt.current.start:%Y-%m-%d %H:%M}"))
            else:
                # 未授权保留 / 委托已取消：使用期止于改动确认时刻
                note._usage_until = min(note.usage_until, confirmed)
                if stmt.current is None:
                    note._commission_open = False
        return receipts

    # ------------------------------------------------------------------
    # 接待台视角
    # ------------------------------------------------------------------
    def valid_notes_for(self, desk_id: str,
                        moment: datetime) -> list[PreparationNote]:
        """被交办台手头有效便签；到期未授权的一律先撤读。"""
        return [n for n in self._notes.values()
                if n.trustee == desk_id and n.state == NoteState.ACTIVE
                and (moment < n.usage_until
                     or (n.retention_authorized and n._commission_open))]

    def due_notes(self, moment: datetime) -> list[PreparationNote]:
        """已到使用期、未授权保留（或委托已结束）、待交回或销除的便签。"""
        return [n for n in self._notes.values()
                if n.state == NoteState.ACTIVE and moment >= n.usage_until
                and not (n.retention_authorized and n._commission_open)]

    # ------------------------------------------------------------------
    # 寿命动作
    # ------------------------------------------------------------------
    def seal_due(self, moment: datetime) -> list[NoteActionReceipt]:
        """整批封存到期件：先撤读，待具备交接资格再统一交回 / 销除。"""
        receipts = []
        for note in self.due_notes(moment):
            note.state = NoteState.SEALED
            receipts.append(self._record(note, "SEAL", moment,
                                         "到期撤读，封存待交接"))
        return receipts

    def return_note(self, note_id: str, moment: datetime,
                    handover_authorized: bool = False) -> NoteActionReceipt:
        """把便签真正交回委托方私档（归档格），并撤下接待台读权。"""
        note = self._get(note_id)
        if note.state not in (NoteState.ACTIVE, NoteState.SEALED):
            raise NoteError(f"便签 {note_id} 已办结（{note.state}），不能重复交回")
        if note.disposal != "RETURN":
            raise NoteError(f"便签 {note_id} 事先约定到期销除，不能交回")
        if moment < note.usage_until:
            raise NoteError("使用期未满，交回须按事先约好的使用期办理")
        if not handover_authorized:
            raise NoteError("不具备交接资格：委托方（或其授权人）不在场")
        note.state = NoteState.RETURNED
        box = self._archive.setdefault(note.client, {}).setdefault(
            note.archive_box, [])
        box.append(note)
        return self._record(note, "RETURN", moment,
                            f"交回委托方 {note.client} 私档归档格 "
                            f"{note.archive_box!r}")

    def destroy_note(self, note_id: str, moment: datetime) -> NoteActionReceipt:
        """销除已过寿命、无保留授权的便签，留下可查动作凭件。"""
        note = self._get(note_id)
        if note.state not in (NoteState.ACTIVE, NoteState.SEALED):
            raise NoteError(f"便签 {note_id} 已办结（{note.state}），不能重复销除")
        if note.retention_authorized:
            raise NoteError("委托方已授权延长保留，不得销除")
        if note.disposal != "DESTROY":
            raise NoteError(f"便签 {note_id} 事先约定到期交回，不能销除")
        if moment < note.usage_until:
            raise NoteError("便签尚未过寿命，不能销除")
        note.state = NoteState.DESTROYED
        note.body = ""  # 内容真正销除，只留凭件
        return self._record(note, "DESTROY", moment,
                            "已过寿命且无保留授权，执行销除")

    def assign_trustee(self, note_id: str, desk_id: str,
                       moment: datetime) -> NoteActionReceipt:
        """轮值交接：仅在手头有效的便签可转给另一值班人。

        已交回 / 已销除的便签不在柜上，不能直接重新借出——确有需要时
        只能由委托方重新交办一张新便签。
        """
        note = self._get(note_id)
        if note.state != NoteState.ACTIVE:
            raise NoteError(
                f"便签 {note_id} 已办结或封存，不能直接重新借给另一值班人")
        if moment >= note.usage_until and not (note.retention_authorized
                                               and note._commission_open):
            raise NoteError("便签已到期撤读，应先办结再谈重新交办")
        old = note.trustee
        note.trustee = desk_id
        return self._record(note, "REASSIGN", moment,
                            f"受托人 {old} → {desk_id}")

    # ------------------------------------------------------------------
    # 查询与凭件
    # ------------------------------------------------------------------
    def entrance_lookup(self, note_id: str, moment: datetime) -> str:
        """接待入口可公开查询的状态（不含便签内容）。"""
        note = self._notes.get(note_id)
        if note is None:
            return "未登记"
        if note.state == NoteState.RETURNED:
            return "已交回"
        if note.state == NoteState.DESTROYED:
            return "已销除"
        if note.state == NoteState.SEALED:
            return "已封存"
        if moment < note.usage_until or (note.retention_authorized
                                         and note._commission_open):
            return "可读"
        return "已撤读待处理"

    def receipts_for(self, note_id: str) -> list[NoteActionReceipt]:
        return [r for r in self._journal if r.note_id == note_id]

    def journal(self) -> list[NoteActionReceipt]:
        return list(self._journal)

    def private_archive(self, client: str) -> dict[str, list[PreparationNote]]:
        """委托方私档：归档格 → 已交回的便签。"""
        return {box: list(notes)
                for box, notes in self._archive.get(client, {}).items()}

    # ------------------------------------------------------------------
    def _get(self, note_id: str) -> PreparationNote:
        try:
            return self._notes[note_id]
        except KeyError:
            raise NoteError(f"受托柜中没有便签 {note_id}") from None

    def _record(self, note: PreparationNote, action: str, moment: datetime,
                detail: str) -> NoteActionReceipt:
        self._seq += 1
        receipt = NoteActionReceipt(
            action_id=f"NA-{self.cabinet_id}-{self._seq:04d}",
            note_id=note.note_id, action=action, actor=self.cabinet_id,
            moment=moment, detail=detail)
        self._journal.append(receipt)
        return receipt
