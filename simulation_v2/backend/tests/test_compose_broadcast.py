"""Operator signing: concurrent compose+broadcast must not reuse a sequence."""

from concurrent.futures import ThreadPoolExecutor

from volnix.node.node import Node
from volnix.types.msgs import MsgDeclareParticipation, MsgSend
from tests.conftest import write_genesis


def _node(tmp_path) -> Node:
    g = write_genesis(tmp_path / "genesis.default.json")
    n = Node(data_dir=tmp_path / "data", genesis_path=g, auto_declare=False)
    n.load_or_init()
    return n


def _pending_sequences(n: Node, address: str) -> list[int]:
    return sorted(
        tx.auth_info.signer_infos[0].sequence for tx in n.mempool.pending() if tx.signer() == address
    )


def test_compose_and_broadcast_parallel_unique_sequences(tmp_path, genesis_kp):
    n = _node(tmp_path)
    n.app.state.accounts[genesis_kp.address].wrt = 10_000_000
    base = n.app.state.accounts[genesis_kp.address].sequence

    def submit(_: int) -> dict:
        return n.compose_and_broadcast(
            genesis_kp,
            [
                MsgSend(
                    from_address=genesis_kp.address,
                    to_address=genesis_kp.address,
                    denom="uwrt",
                    amount=1,
                )
            ],
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(16)))

    assert all(r["code"] == 0 for r in results)
    assert _pending_sequences(n, genesis_kp.address) == list(range(base, base + 16))


def test_second_pending_declare_rejected_without_sequence_gap(tmp_path, genesis_kp):
    n = _node(tmp_path)
    base = n.app.state.accounts[genesis_kp.address].sequence
    first = n.compose_and_broadcast(
        genesis_kp, [MsgDeclareParticipation(validator=genesis_kp.address, b_i=1, s_i=1)]
    )
    second = n.compose_and_broadcast(
        genesis_kp, [MsgDeclareParticipation(validator=genesis_kp.address, b_i=2, s_i=1)]
    )
    assert first["code"] == 0
    assert second["code"] != 0
    assert _pending_sequences(n, genesis_kp.address) == [base]
