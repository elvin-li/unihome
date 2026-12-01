from unihome.net.jsonwire import dumps_bytes, dumps_compact, loads_object


def test_compact():
    assert dumps_compact({"a": [1, 2]}) == '{"a":[1,2]}'
    assert dumps_bytes({"b": 1}, sort_keys=True) == b'{"b":1}'


def test_loads_object():
    d = {"x": 1}
    assert loads_object(d) is d
    assert loads_object(b'{"x":1}') == {"x": 1}
    assert loads_object('{"x":1}') == {"x": 1}
    assert loads_object(b"[1]") is None and loads_object(b"[1]", {}) == {}
    assert loads_object(b"{bad", {}) == {}
    assert loads_object(None, {}) == {}
    bad_utf8 = b'{"x":"\xff"}'
    assert loads_object(bad_utf8) == {"x": "\ufffd"}
    assert loads_object(bad_utf8, lossy=False) is None
