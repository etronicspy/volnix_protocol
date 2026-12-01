"""Mempool packing: fee competition among sequence-ready tips (§5.2)."""

from volnix.app.state import Account
from volnix.app.txutil import build_tx
from volnix.crypto.keys import derive_keypair
from volnix.node.node import Node
from volnix.types.msgs import MsgDeclareParticipation, MsgSend
from volnix.types.role import Role

from tests.conftest import write_genesis


def _node(tmp_path) -> Node:
    g = write_genesis(tmp_path / "genesis.default.json")
    n = Node(data_dir=tmp_path / "data", genesis_path=g, auto_declare=False)
    n.load_or_init()
    return n


def test_reap_picks_higher_fee_ready_tip_first(tmp_path, genesis_kp):
    n = _node(tmp_path)
    cheap = derive_keypair("aaa-cheap-sender")  # sorts before genesis alphabetically
    n.app.state.accounts[cheap.address] = Account(
        address=cheap.address,
        pub_hex=cheap.pub_hex,
        role=Role.CITIZEN,
        wrt=1_000_000,
        sequence=0,
    )
    # Flood with fee=0 from the early address — under signer-first packing these would win.
    for i in range(3):
        tx = build_tx(
            n.app.state,
            cheap,
            [MsgSend(from_address=cheap.address, to_address=cheap.address, denom="uwrt", amount=1)],
            fee=0,
            sequence=i,
        )
        assert n.broadcast_tx(tx)["code"] == 0

    decl = build_tx(
        n.app.state,
        genesis_kp,
        [MsgDeclareParticipation(validator=genesis_kp.address, b_i=400_000, s_i=200_000)],
        fee=5,
    )
    assert n.broadcast_tx(decl)["code"] == 0

    # Only enough gas for one tx → must be the higher-fee declare, not alphabetical cheap tips.
    picked = n.mempool.reap(max_gas=200_000, max_bytes=10_000_000)
    assert len(picked) == 1
    assert any(m.type == "povb/MsgDeclareParticipation" for m in picked[0].body.messages)


def test_reap_preserves_per_signer_sequence(tmp_path, genesis_kp):
    n = _node(tmp_path)
    n.app.state.accounts[genesis_kp.address].wrt = 10_000_000
    base = n.app.state.accounts[genesis_kp.address].sequence
    for i, fee in enumerate((1, 100, 2)):
        tx = build_tx(
            n.app.state,
            genesis_kp,
            [
                MsgSend(
                    from_address=genesis_kp.address,
                    to_address=genesis_kp.address,
                    denom="uwrt",
                    amount=1,
                )
            ],
            fee=fee,
            sequence=base + i,
        )
        assert n.broadcast_tx(tx)["code"] == 0

    picked = n.mempool.reap(max_gas=600_000, max_bytes=10_000_000)
    seqs = [t.auth_info.signer_infos[0].sequence for t in picked]
    assert seqs == [base, base + 1, base + 2]
