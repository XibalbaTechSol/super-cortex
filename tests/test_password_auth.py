"""Email/password authentication: credentials, sessions and failure uniformity."""
from __future__ import annotations

import pytest

from super_cortex.managed import ManagedConfig, ManagedControl
from super_cortex.store import ProvenanceStore


def _ctrl(tmp_path) -> ManagedControl:
    store = ProvenanceStore(tmp_path / "prov.db")
    return ManagedControl(ManagedConfig(home=tmp_path / "managed"), store=store)


def test_register_then_login_opens_a_real_session(tmp_path) -> None:
    ctrl = _ctrl(tmp_path)
    created = ctrl.password_register(email="Nurse@Example.org", password="correct horse battery")
    assert created["account"]["email"] == "nurse@example.org"
    assert created["session"]["token"].startswith("cxs_")

    login = ctrl.password_login(email="nurse@example.org", password="correct horse battery")
    assert login["account"]["id"] == created["account"]["id"]

    resolved = ctrl.authenticate_session(login["session"]["token"])
    assert resolved is not None
    account, _tenant, _csrf = resolved
    assert account["email"] == "nurse@example.org"


def test_login_failures_are_uniform(tmp_path) -> None:
    """Unknown email and wrong password must be indistinguishable."""
    ctrl = _ctrl(tmp_path)
    ctrl.password_register(email="a@example.org", password="a-long-password")
    with pytest.raises(ValueError) as wrong:
        ctrl.password_login(email="a@example.org", password="nope-nope-nope")
    with pytest.raises(ValueError) as missing:
        ctrl.password_login(email="missing@example.org", password="nope-nope-nope")
    assert str(wrong.value) == str(missing.value) == "invalid email or password"


def test_register_refuses_duplicate_without_confirming_it(tmp_path) -> None:
    ctrl = _ctrl(tmp_path)
    ctrl.password_register(email="dup@example.org", password="a-long-password")
    with pytest.raises(ValueError, match="unable to create an account"):
        ctrl.password_register(email="dup@example.org", password="another-long-password")


def test_register_refuses_short_password(tmp_path) -> None:
    ctrl = _ctrl(tmp_path)
    with pytest.raises(ValueError, match="at least 10 characters"):
        ctrl.password_register(email="short@example.org", password="short")


def test_change_password_requires_the_current_one(tmp_path) -> None:
    ctrl = _ctrl(tmp_path)
    created = ctrl.password_register(email="rotate@example.org", password="first-password")
    account = ctrl.get_account_by_id(created["account"]["id"])
    assert account is not None

    with pytest.raises(ValueError, match="current password is incorrect"):
        ctrl.password_change(account=account, current_password="wrong-password", new_password="second-password")

    ctrl.password_change(account=account, current_password="first-password", new_password="second-password")
    assert ctrl.password_login(email="rotate@example.org", password="second-password")
    with pytest.raises(ValueError):
        ctrl.password_login(email="rotate@example.org", password="first-password")


def test_operator_set_password_bootstraps_an_existing_account(tmp_path) -> None:
    """The operator path exists for accounts created by OAuth, which have no usable password."""
    ctrl = _ctrl(tmp_path)
    created = ctrl.password_register(email="boot@example.org", password="original-password")
    ctrl.password_set_for_email(email="boot@example.org", new_password="operator-set-password")
    login = ctrl.password_login(email="boot@example.org", password="operator-set-password")
    assert login["account"]["id"] == created["account"]["id"]
