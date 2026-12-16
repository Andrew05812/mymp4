"""3.14.3 CI closeout: classification contract of _ambiguous_send_error.

The SIM103 fix replaced the trailing `if isinstance(exc, ServerError):
return True / return False` with a direct `return isinstance(...)`. These
tests pin the contract so the (behavior-preserving) rewrite is proven, not
asserted:

* result is always a real bool (never truthy);
* FloodWaitError -> False (delivery PROVED not happened -> safe retry);
* TimeoutError / ConnectionError -> True (ambiguous);
* ServerError and subclasses -> True (ambiguous);
* anything else -> False;
* ordering matters: FloodWaitError is checked BEFORE the ServerError branch
  (its Telethon MRO is FloodError -> RPCError, not a ServerError subclass,
  verified live below so a Telethon change would fail this file loudly).
"""
import telethon.errors as terr

from app.core.processor import FloodWaitError, _ambiguous_send_error


def test_floodwait_is_not_ambiguous():
    exc = terr.FloodWaitError(None, 5)
    assert _ambiguous_send_error(exc) is False


def test_floodwait_mro_is_not_server_error():
    # If Telethon ever re-parents FloodWaitError under ServerError, the
    # guard order in _ambiguous_send_error becomes load-bearing -- this
    # test fails loudly instead of silently changing delivery semantics.
    assert not issubclass(FloodWaitError, terr.ServerError)


def test_network_level_errors_are_ambiguous():
    assert _ambiguous_send_error(TimeoutError("t")) is True
    assert _ambiguous_send_error(ConnectionError("c")) is True


def test_server_error_and_subclass_are_ambiguous():
    assert _ambiguous_send_error(terr.ServerError(None, "x")) is True

    class MyServerError(terr.ServerError):
        pass

    assert _ambiguous_send_error(MyServerError(None, "x")) is True


def test_other_exceptions_are_not_ambiguous():
    for exc in (ValueError("v"), OSError("o"), KeyError("k"),
                Exception("x")):
        assert _ambiguous_send_error(exc) is False


def test_result_is_always_bool():
    # isinstance() returns bool -- the direct return preserves the exact
    # bool type the old if/return-True/return-False chain produced.
    for exc in (TimeoutError(), terr.ServerError(None, "x"), ValueError()):
        assert type(_ambiguous_send_error(exc)) is bool