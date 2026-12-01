from __future__ import annotations

from volnix.app.abci import BaseApp
from volnix.types.tx import Tx, TxResult


class Mempool:
    def __init__(self, app: BaseApp) -> None:
        self.app = app
        self._txs: dict[str, Tx] = {}
        self._order: list[str] = []

    def _signer_sequence(self, tx: Tx) -> int:
        if not tx.auth_info.signer_infos:
            return 0
        return int(tx.auth_info.signer_infos[0].sequence)

    def pending_count(self, address: str) -> int:
        return sum(1 for t in self.pending() if t.signer() == address)

    def _pending_count(self, address: str) -> int:
        return self.pending_count(address)

    def check(self, tx: Tx) -> TxResult:
        """Validate tx; sequence must be account.sequence + pending from signer."""
        info = tx.auth_info.signer_infos[0] if tx.auth_info.signer_infos else None
        if info is None:
            return self.app.check_tx(tx)
        signer = tx.signer()
        acc = self.app.state.accounts.get(signer)
        base = acc.sequence if acc else 0
        expected = base + self._pending_count(signer)
        if info.sequence != expected:
            return TxResult(
                code=1,
                log="incorrect sequence",
                gas_wanted=tx.auth_info.fee.gas_limit,
                gas_used=0,
            )
        if expected == base:
            return self.app.check_tx(tx)
        # Pending chain: temporarily align account.sequence for app check_tx.
        if acc is None:
            return self.app.check_tx(tx)
        saved = acc.sequence
        acc.sequence = info.sequence
        try:
            return self.app.check_tx(tx)
        finally:
            acc.sequence = saved

    def _has_pending_declare(self, sender: str) -> bool:
        return any(
            t.signer() == sender
            and any(m.type == "povb/MsgDeclareParticipation" for m in t.body.messages)
            for t in self.pending()
        )

    def insert(self, tx: Tx) -> TxResult:
        result = self.check(tx)
        if result.code != 0:
            return result
        h = tx.tx_hash()
        # One declare per sender per attempt. Replacing would leave a sequence gap
        # that invalidates every later pending tx from the same signer.
        types = [m.type for m in tx.body.messages]
        if "povb/MsgDeclareParticipation" in types and self._has_pending_declare(tx.signer()):
            return TxResult(
                code=2,
                log="declare already pending for sender",
                gas_wanted=tx.auth_info.fee.gas_limit,
                gas_used=0,
            )
        if h not in self._txs:
            self._txs[h] = tx
            self._order.append(h)
        return result

    def reap(self, max_gas: int, max_bytes: int) -> list[Tx]:
        """Pack by fee competition (§5.2) while preserving per-signer sequence order.

        Among each signer's next pending tx (lowest sequence not yet taken), pick the
        highest fee that still fits gas/bytes; advance that signer; repeat.
        """
        by_signer: dict[str, list[Tx]] = {}
        for tx in self._txs.values():
            by_signer.setdefault(tx.signer(), []).append(tx)
        for bucket in by_signer.values():
            bucket.sort(key=lambda t: (self._signer_sequence(t), t.tx_hash()))

        selected: list[Tx] = []
        gas = 0
        size = 0
        next_idx = {signer: 0 for signer in by_signer}
        while True:
            ready: list[Tx] = []
            for signer, bucket in by_signer.items():
                i = next_idx[signer]
                if i >= len(bucket):
                    continue
                tx = bucket[i]
                g = tx.auth_info.fee.gas_limit
                s = len(tx.sign_bytes())
                if gas + g > max_gas or size + s > max_bytes:
                    continue
                ready.append(tx)
            if not ready:
                break
            ready.sort(key=lambda t: (-t.auth_info.fee.amount, t.tx_hash()))
            picked = ready[0]
            selected.append(picked)
            gas += picked.auth_info.fee.gas_limit
            size += len(picked.sign_bytes())
            next_idx[picked.signer()] += 1

        for tx in selected:
            h = tx.tx_hash()
            self._txs.pop(h, None)
            if h in self._order:
                self._order.remove(h)
        return selected

    def pending(self) -> list[Tx]:
        return [self._txs[h] for h in self._order]

    def size(self) -> int:
        return len(self._txs)

    def clear(self) -> None:
        self._txs.clear()
        self._order.clear()
