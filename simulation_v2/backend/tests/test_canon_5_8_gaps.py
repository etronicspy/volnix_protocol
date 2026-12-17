"""Canon 5.8-sim gap closures: params, tie-break, dust, citizen ANT, IBC, migrate."""

from __future__ import annotations

import pytest

from volnix.app.modules.anteil import deliver_place, quote_cost, quote_cost_ceil, quote_dust
from volnix.app.modules.bank import BankError, can_hold_ant, credit
from volnix.app.modules.ident import IdentError, deliver_migrate, deliver_resign
from volnix.app.modules.povb import PovbError, deliver_declare, process_endblocker
from volnix.app.state import PROTOCOL_TREASURY, SCALE, Account, AppState, Params
from volnix.consensus.validator_set import increment_proposer_priority
from volnix.types.msgs import (
    MsgDeclareParticipation,
    MsgMigrateRole,
    MsgPlaceOrder,
    MsgResignRole,
)
from volnix.types.msgs import msg_from_dict
from volnix.types.role import Role
from volnix.types.validator import Validator, ValidatorSet, voting_power


def test_params_validate_ok_and_bounds():
    Params().validate()
    bad = Params(epoch_blocks=0)
    with pytest.raises(ValueError, match="epoch_blocks"):
        bad.validate()
    bad_a = Params(alpha_num=1, alpha_den=5)  # 1/5 > 1/10
    with pytest.raises(ValueError, match="alpha"):
        bad_a.validate()
    bad_l = Params(lambda_num=1, lambda_den=1)  # 1 > 5/12
    with pytest.raises(ValueError, match="lambda"):
        bad_l.validate()


def test_proposer_tiebreak_smaller_address():
    scale = SCALE
    a = Validator(
        address="volnix1aaa",
        pub_hex="aa" * 32,
        l_i=scale,
        s_i=scale,
        w_i=1.0,
        power=voting_power(scale, scale),
        proposer_priority=10,
    )
    b = Validator(
        address="volnix1zzz",
        pub_hex="bb" * 32,
        l_i=scale,
        s_i=scale,
        w_i=1.0,
        power=voting_power(scale, scale),
        proposer_priority=10,
    )
    vset = ValidatorSet(validators=[b, a], proposer=b.address)
    # Equal priority before increment; after +=power both still tie → smaller address.
    for v in vset.validators:
        v.proposer_priority = 0
    # Force equal priority after the +=power step by setting power equal and priority equal
    p = increment_proposer_priority(vset)
    # First rotation: both start 0, after +=power both have `power`; smaller addr wins.
    assert p.address == "volnix1aaa"


def test_quote_dust_to_protocol():
    # 1 micro-ANT at price 1 → raw=1; floor=0, ceil=1, dust=1
    assert quote_cost(1, 1) == 0
    assert quote_cost_ceil(1, 1) == 1
    assert quote_dust(1, 1) == 1
    st = AppState()
    st.accounts["sup"] = Account(address="sup", role=Role.SUPPLIER, ant=1)
    st.accounts["val"] = Account(
        address="val", role=Role.VALIDATOR, wrt=10, lzn_activated=SCALE
    )
    deliver_place(
        st,
        MsgPlaceOrder(
            owner="sup",
            market="ANT/WRT",
            side="SELL",
            order_type="LIMIT",
            amount=1,
            price=1,
        ),
    )
    deliver_place(
        st,
        MsgPlaceOrder(
            owner="val",
            market="ANT/WRT",
            side="BUY",
            order_type="LIMIT",
            amount=1,
            price=1,
        ),
    )
    assert st.accounts["sup"].wrt == 0  # floor
    assert st.accounts[PROTOCOL_TREASURY].wrt == 1  # dust
    assert st.accounts["val"].ant == 1
    assert st.accounts["val"].wrt == 9


def test_citizen_cannot_hold_ant():
    assert can_hold_ant(Role.CITIZEN) is False
    st = AppState()
    st.accounts["c"] = Account(address="c", role=Role.CITIZEN)
    with pytest.raises(BankError, match="citizen cannot hold ANT"):
        credit(st, "c", "uant", 1)


def test_declare_rejects_insufficient_ant_on_deliver():
    st = AppState()
    st.accounts["v"] = Account(
        address="v", role=Role.VALIDATOR, lzn_activated=SCALE, ant=10
    )
    with pytest.raises(PovbError, match="insufficient ANT"):
        deliver_declare(st, MsgDeclareParticipation(validator="v", b_i=500_000, s_i=400_000))


def test_declare_reserves_ant_against_same_block_spend():
    """DeliverTx locks f+b+s; draining free ANT mid-block cannot steal declare fuel."""
    st = AppState()
    st.height = 1
    addr = "volnix1" + "0" * 40
    need = 20_000 + 500_000 + 400_000
    st.accounts[addr] = Account(
        address=addr, role=Role.VALIDATOR, lzn_activated=SCALE, ant=need + 50
    )
    deliver_declare(
        st, MsgDeclareParticipation(validator=addr, b_i=500_000, s_i=400_000)
    )
    assert st.accounts[addr].ant == 50
    assert st.declares[addr].reserved_ant == need
    # Same-block spend of free balance leaves reserved intact for EndBlocker.
    st.accounts[addr].ant = 0
    vset = ValidatorSet(
        validators=[
            Validator(
                address=addr,
                pub_hex="ab" * 32,
                l_i=SCALE,
                s_i=SCALE,
                w_i=1.0,
                power=voting_power(SCALE, SCALE),
            )
        ]
    )
    _, _, trace = process_endblocker(st, vset)
    assert trace["set_updated"] is True
    by = {d["validator"]: d for d in trace["declares"]}
    assert by[addr]["valid"] is True and by[addr]["passed"] is True
    assert st.accounts[addr].ant == 0
    assert st.declares[addr].reserved_ant == 0


def test_params_validate_on_from_snapshot():
    snap = AppState().to_snapshot()
    snap["params"] = Params(epoch_blocks=0).to_dict()
    with pytest.raises(ValueError, match="epoch_blocks"):
        AppState.from_snapshot(snap)


def test_ibc_message_rejected():
    with pytest.raises(ValueError, match="IBC"):
        msg_from_dict({"type": "ibc/MsgTransfer", "token": "uant"})


def test_genesis_no_zkp_migrate_reject():
    st = AppState()
    st.accounts["gen"] = Account(
        address="gen",
        role=Role.VALIDATOR,
        lzn_activated=SCALE,
        ant=SCALE,
        genesis_no_zkp=True,
        zkp_id="",
    )
    st.accounts["dst"] = Account(address="dst", role=Role.CITIZEN)
    with pytest.raises(IdentError, match="genesis validator without ZKP"):
        deliver_migrate(
            st,
            MsgMigrateRole(from_address="gen", to_address="dst", zkp_proof="new-zkp"),
        )


def test_resign_strips_to_citizen_and_queues_valset_removal():
    st = AppState()
    st.accounts["v"] = Account(
        address="v",
        role=Role.VALIDATOR,
        lzn_activated=SCALE,
        ant=100,
        zkp_id="zkp-v",
    )
    st.nullifiers.add("zkp-v")
    events = deliver_resign(st, MsgResignRole(address="v"))
    assert st.accounts["v"].role == Role.CITIZEN
    assert st.accounts["v"].ant == 0
    assert "zkp-v" not in st.nullifiers
    assert "v" in st.pending_valset_removals
    assert any(e.type == "ident.role_changed" for e in events)


def test_bs_burn_event_deferred_one_height():
    st = AppState()
    st.height = 1
    addr = "volnix1" + "0" * 40
    st.accounts[addr] = Account(
        address=addr, role=Role.VALIDATOR, lzn_activated=SCALE, ant=2 * SCALE
    )
    vset = ValidatorSet(
        validators=[
            Validator(
                address=addr,
                pub_hex="ab" * 32,
                l_i=SCALE,
                s_i=SCALE,
                w_i=1.0,
                power=voting_power(SCALE, SCALE),
            )
        ]
    )
    from volnix.app.state import DeclareRecord

    st.declares[addr] = DeclareRecord(validator=addr, b_i=500_000, s_i=400_000)
    _, events1, trace = process_endblocker(st, vset)
    assert trace["set_updated"] is True
    assert st.pending_bs_burns == [(addr, 900_000)]
    assert not any(
        e.type == "consensus.burn_executed"
        and any(a.key == "kind" and a.value == "b_s" for a in e.attributes)
        for e in events1
    )
    # Next height EndBlocker finalizes pending burns first.
    st.height = 2
    st.declares = {addr: DeclareRecord(validator=addr, b_i=500_000, s_i=400_000)}
    st.accounts[addr].ant = 2 * SCALE
    _, events2, _ = process_endblocker(st, vset)
    assert any(
        e.type == "consensus.burn_executed"
        and any(a.key == "kind" and a.value == "b_s" for a in e.attributes)
        for e in events2
    )
