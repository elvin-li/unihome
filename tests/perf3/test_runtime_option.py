"""perf3: ``Runtime.option`` answers exactly what ``Runtime.options.get`` answers, from a cache."""
from __future__ import annotations

from types import SimpleNamespace

from hypothesis import given, settings
from hypothesis import strategies as st

from custom_components.unihome import const
from custom_components.unihome.runtime import UniHomeRuntime as Runtime


def _rt(options):
    rt = object.__new__(Runtime)             # only ``entry`` is read, no HA needed
    rt.entry = SimpleNamespace(options=options)
    return rt


_scalar = st.one_of(st.booleans(), st.integers(0, 3600), st.text(max_size=6), st.none())
_value = st.one_of(_scalar, st.lists(_scalar, max_size=3),
                   st.dictionaries(st.text(alphabet="abc", max_size=3), _scalar, max_size=3))
_keys = list(const.DEFAULT_OPTIONS) + ["bindkeys", "unknown", "hide_non_standard", "link_stats"]
_options = st.dictionaries(st.sampled_from(_keys), _value, max_size=8)


@settings(max_examples=300, deadline=None)
@given(_options, _options)
def test_option_equals_options_get_before_and_after_a_change(first, second):
    opts = dict(first)
    rt = _rt(opts)
    for key in _keys:
        assert rt.option(key) == rt.options.get(key)
        assert rt.option(key, "dflt") == rt.options.get(key, "dflt")
    opts.clear()                              # in-place edit of the stored mapping
    opts.update(second)
    for key in _keys:
        assert rt.option(key) == rt.options.get(key)
    rt.entry.options = dict(first)            # replaced by a new mapping (HA update_entry)
    for key in _keys:
        assert rt.option(key, 7) == rt.options.get(key, 7)


def test_nested_edit_in_place_is_seen():
    opts = {"filters": {"homes": ["a"]}}
    rt = _rt(opts)
    assert rt.option("filters") == {"homes": ["a"]}
    opts["filters"]["homes"].append("b")
    assert rt.option("filters") == {"homes": ["a", "b"]}


def test_containers_are_copies_and_scalars_are_cached():
    rt = _rt({"pins": {"1": "miio_lan"}})
    got = rt.option("pins")
    got["2"] = "x"
    assert rt.option("pins") == {"1": "miio_lan"}
    assert rt.option("hide_non_standard", True) is True
    assert rt._opt_merged is rt._opt_merged and rt._opt_raw == {"pins": {"1": "miio_lan"}}


def test_merged_options_is_not_called_again_while_nothing_changes(monkeypatch):
    calls = []
    real = const.merged_options
    import custom_components.unihome.runtime as R

    monkeypatch.setattr(R, "merged_options", lambda o: calls.append(1) or real(o))
    rt = _rt({"link_stats": True})
    assert [rt.option("link_stats") for _ in range(50)] == [True] * 50
    assert len(calls) == 1
    rt.entry.options = {"link_stats": False}
    assert rt.option("link_stats") is False and len(calls) == 2


async def _entities(tmp_path, tag, opts):
    from homeassistant.core import HomeAssistant

    from tests.ha.conftest import FakeConfigEntries, FakeHttp, Harness, light_info, load_doc, plug_info
    from unihome.core.spec import SpecLoader
    from unihome.core.types import TransportKind

    hass = HomeAssistant(str(tmp_path / tag))
    hass.config_entries = FakeConfigEntries(hass)
    hass.http = FakeHttp()
    loader = SpecLoader(None, None)
    loader.add(load_doc("light"), model="fake.light.v1")
    loader.add(load_doc("plug"), model="fake.plug.v1")
    h = Harness(hass, loader)
    h.add(TransportKind.XIAOMIHUB, [light_info(), plug_info(extra={"rssi": -61})],
          state={("1001", 2, 1): True, ("1001", 2, 2): 50, ("1002", 2, 1): False})
    h.probe_open.add(("127.0.0.1", 1883))
    entry = await h.setup(options=opts)
    rows = {u: (type(e).__name__, getattr(e, "entity_registry_enabled_default", None),
                str(getattr(e, "entity_category", None)))
            for u, e in h.entities(entry).items()}
    await hass.config_entries.async_unload(entry.entry_id)
    return rows


async def test_entity_set_is_the_same_with_the_cached_option(tmp_path, monkeypatch):
    seen = []
    for n, opts in enumerate(({}, {"link_stats": True}, {"hide_non_standard": False},
                              {"link_stats": True, "hide_non_standard": False})):
        new = await _entities(tmp_path, f"new{n}", opts)
        with monkeypatch.context() as m:
            m.setattr(Runtime, "option", lambda self, key, default=None: self.options.get(key, default))
            old = await _entities(tmp_path, f"old{n}", opts)
        assert new == old and new
        seen.append(new)
    assert len(seen[1]) > len(seen[0])          # link_stats really adds entities, so the test can fail
