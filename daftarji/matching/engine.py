"""Match incoming CliQ transfers to open debts in the notebook.

Every suggestion carries a score out of 100 and the written reasons behind it:
  amount (40 exact / 30 sum of debts / 15 partial) + name similarity (25)
  + alias history (20) + timing (7) + uniqueness (8).
The engine only *suggests*. Nothing is written until the owner approves (see ledger.actions)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from itertools import combinations

from daftarji.config import HIGH, MEDIUM
from daftarji.money import fmt
from daftarji.names import name_similarity


@dataclass
class Debt:
    id: str
    customer_id: str
    date: date
    amount_fils: int
    remaining_fils: int


@dataclass
class Suggestion:
    ref: str
    customer_id: str
    ledger_name: str
    allocations: list[tuple[str, int]]
    score: int
    kind: str                         # exact | sum | total | partial
    reasons: list[tuple[str, int]] = field(default_factory=list)
    runner_up: tuple[str, int] | None = None

    @property
    def band(self) -> str:
        if self.score >= HIGH and not self.close_call:
            return "high"
        if self.score >= MEDIUM:
            return "medium"
        return "low"

    @property
    def close_call(self) -> bool:
        return bool(self.runner_up and self.score - self.runner_up[1] < 5)

    def explain_ar(self) -> str:
        lines = [f"{'✔' if pts > 0 else '✖'} {text} (+{pts})" for text, pts in self.reasons]
        if self.close_call:
            lines.append(f"⚠ في احتمال قريب: {self.runner_up[0]} ({self.runner_up[1]}/100)")
        return "\n".join(lines)


@lru_cache(maxsize=200_000)
def _name_sim(sender: str, ledger_name: str):
    return name_similarity(sender, ledger_name)


class Matcher:
    def __init__(self, customers: dict[str, str], alias_memory: dict[str, str] | None = None):
        self.customers = customers                  # customer_id -> ledger name
        self.alias_memory = alias_memory or {}      # alias -> customer_id (learned from approvals)

    def learn_alias(self, alias: str, customer_id: str):
        if alias:
            self.alias_memory[alias] = customer_id

    def suggest(self, ref: str, tx_date: date, amount: int, sender: str, alias: str,
                open_debts: list[Debt]) -> Suggestion | None:
        if amount <= 0:
            return None
        by_c: dict[str, list[Debt]] = {}
        for d in open_debts:
            if d.remaining_fils > 0 and d.date <= tx_date and (tx_date - d.date).days <= 150:
                by_c.setdefault(d.customer_id, []).append(d)
        exact_owners = {c for c, ds in by_c.items() if any(d.remaining_fils == amount for d in ds)}
        known = self.alias_memory.get(alias)

        cands: list[Suggestion] = []
        for cid, ds in by_c.items():
            if known and known != cid:
                continue  # this alias belongs to another customer
            ds.sort(key=lambda d: d.date)
            sim, why = _name_sim(sender, self.customers[cid])
            alias_hit = known == cid
            options = []
            exact = [d for d in ds if d.remaining_fils == amount]
            if exact:
                d = exact[0]
                options.append(("exact", 40, [(d.id, amount)], f"نفس المبلغ بالفلس لدين بتاريخ {d.date:%d/%m}"))
            recent = ds[-15:]
            for a, b in combinations(recent, 2):
                if a.remaining_fils + b.remaining_fils == amount:
                    options.append(("sum", 30, [(a.id, a.remaining_fils), (b.id, b.remaining_fils)],
                                    f"المبلغ يساوي مجموع دينين ({fmt(a.remaining_fils)} + {fmt(b.remaining_fils)})"))
                    break
            total = sum(d.remaining_fils for d in ds)
            if len(ds) >= 3 and total == amount:
                options.append(("total", 30, [(d.id, d.remaining_fils) for d in ds], "المبلغ يساوي كامل رصيده"))
            # People pay part of a debt in round amounts ("حوّلتلك عشرة"); counter purchases
            # by regular customers are odd amounts like 7.350 and must not look like debt payments.
            if (alias_hit or sim >= 0.75) and amount < total and not exact and amount % 500 == 0:
                alloc, left = [], amount  # pay oldest debts first
                for d in ds:
                    if left <= 0:
                        break
                    take = min(left, d.remaining_fils)
                    alloc.append((d.id, take))
                    left -= take
                options.append(("partial", 15, alloc, "دفعة جزئية تُخصم من أقدم ديونه"))
            if not options or (sim < 0.45 and not alias_hit and not exact):
                continue
            for kind, amount_pts, alloc, amount_why in options:
                reasons = [(amount_why, amount_pts)]
                name_pts = round(25 * sim)
                reasons.append((why, name_pts))
                reasons.append(("هذا الـ alias دفع عنه سابقًا" if alias_hit else "أول مرة بيوصل من هالـ alias",
                                20 if alias_hit else 0))
                newest = max(self._debt(ds, i).date for i, _ in alloc)
                gap = (tx_date - newest).days
                timing = 7 if gap <= 45 else 0
                reasons.append((f"التحويل بعد الدين بـ {gap} يوم", timing))
                unique = 8 if kind == "exact" and exact_owners == {cid} else 0
                if kind == "exact":
                    reasons.append(("ما في زبون ثاني عليه دين بنفس المبلغ" if unique
                                    else "في زبائن ثانيين عليهم نفس المبلغ", unique))
                weak = 0
                if not alias_hit and sim < 0.6:
                    weak = -10
                    reasons.append(("الاسم ما بطابق بقوة وما في alias معروف", weak))
                score = amount_pts + name_pts + (20 if alias_hit else 0) + timing + unique + weak
                cands.append(Suggestion(ref, cid, self.customers[cid], alloc, score, kind, reasons))
        if not cands:
            return None
        cands.sort(key=lambda s: s.score, reverse=True)
        best = cands[0]
        other = next((c for c in cands[1:] if c.customer_id != best.customer_id), None)
        if other:
            best.runner_up = (other.ledger_name, other.score)
        return best

    @staticmethod
    def _debt(ds: list[Debt], debt_id: str) -> Debt:
        return next(d for d in ds if d.id == debt_id)
