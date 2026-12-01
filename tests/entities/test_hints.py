from tests.entities import specs
from unihome.core.customizes import device_hints, load_customizes
from unihome.core.customizes.hints import DeviceHints, PollChunk


def test_hints_from_user_data():
    s = specs.generic()
    cz = load_customizes({"acme.gadget.v1": {
        "interval_seconds": 30, "chunk_properties": 4, "parallel_updates": 1, "auto_cloud": True,
        "miot_type": "urn:miot-spec-v2:device:gadget:0000A001:acme-v1:1",
        "exclude_miot_properties": "secret_counter",
        "chunk_coordinators": [{"interval": 10, "props": ["level", "mode", "missing"]}, {"interval": 60, "props": ["voltage"]}],
    }})
    h = device_hints(s, "acme.gadget.v1", cz)
    assert h.poll_interval == 30 and h.batch_size == 4 and h.parallel_updates == 1 and h.auto_cloud
    assert h.miot_type.endswith("acme-v1:1")
    assert (2, 5) in h.exclude_props
    assert [c.interval for c in h.chunks] == [10.0, 60.0]
    assert h.chunks[0].props == ((2, 2), (2, 1)) or set(h.chunks[0].props) == {(2, 1), (2, 2)}
    plan = h.poll_plan(s)
    assert len(plan) == 2


def test_default_poll_plan_skips_excluded_and_unreadable():
    s = specs.generic()
    h = DeviceHints(model="m", exclude_props=frozenset({(2, 5)}))
    refs = h.poll_plan(s)[0].props
    assert (2, 5) not in refs and (2, 1) in refs
    assert DeviceHints(model="m", unreadable=True).poll_plan(s) == []


def test_batches_split():
    h = DeviceHints(model="m", batch_size=2)
    refs = tuple((2, i) for i in range(1, 6))
    assert [len(b) for b in h.batches(refs)] == [2, 2, 1]
    assert [len(b) for b in DeviceHints(model="m").batches(refs, default=16)] == [5]
    assert PollChunk(1.0, refs).interval == 1.0


def test_unknown_model_gives_empty_hints_and_none_spec_ok():
    h = device_hints(None, "nobody.nothing.v0")
    assert h.poll_interval is None and h.chunks == () and h.batch_size is None


def test_shipped_aircondition_chunks_resolve(fixture_spec):
    s = fixture_spec("ac")
    h = device_hints(s, "acme.aircondition.v1")
    assert h.chunks, "*.aircondition.* ships poll chunks"
    assert all(c.interval > 0 and c.props for c in h.chunks)
    assert h.batches(h.chunks[0].props)
