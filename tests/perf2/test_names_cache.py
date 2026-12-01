"""R7 perf2: cached customization name sets equal the uncached ones."""
from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from unihome.core.customizes import names as N
from unihome.core.spec import SpecAction, SpecProperty, SpecService, Urn


def _ref_service(svc):
    n = N.fmt(svc.name)
    out = {n, f"{n}-{svc.siid}", svc.name.lower()}
    d = N._desc(svc.description)
    if d:
        out.add(d)
    return {x for x in out if x}


def _ref_prop(svc, prop):
    sn, pn = N.fmt(svc.name), N.fmt(prop.name)
    out = {pn, prop.name.lower(), f"{pn}-{prop.piid}", f"{sn}.{pn}", f"{sn}-{svc.siid}.{pn}-{prop.piid}",
           f"{sn}-{svc.siid}.{pn}", f"{sn}.{pn}-{prop.piid}"}
    d = N._desc(prop.description)
    if d:
        out.update({d, f"{sn}.{d}"})
    return out


def _ref_action(svc, act):
    sn, an = N.fmt(svc.name), N.fmt(act.name)
    out = {an, act.name.lower(), f"{an}-{act.aiid}", f"{sn}.{an}", f"{sn}-{svc.siid}.{an}-{act.aiid}",
           f"{sn}-{svc.siid}.{an}"}
    d = N._desc(act.description)
    if d:
        out.update({d, f"{sn}.{d}"})
    return out


_word = st.text(alphabet="aB-_ .9é", max_size=10)
_iid = st.integers(1, 30)


@settings(max_examples=300, deadline=None)
@given(_word, _iid, _word, _word, _iid, _word)
def test_name_sets_match_the_plain_build(sname, siid, sdesc, ename, iid, edesc):
    svc = SpecService(siid=siid, urn=Urn(raw="x", name=sname), description=sdesc)
    prop = SpecProperty(siid=siid, piid=iid, urn=Urn(raw="y", name=ename), description=edesc)
    act = SpecAction(siid=siid, aiid=iid, urn=Urn(raw="z", name=ename), description=edesc)
    for _ in range(2):
        assert N.service_names(svc) == _ref_service(svc)
        assert N.prop_names(svc, prop) == _ref_prop(svc, prop)
        assert N.action_names(svc, act) == _ref_action(svc, act)


def test_returned_sets_are_private_copies():
    svc = SpecService(siid=2, urn=Urn(raw="x", name="fan"))
    a = N.service_names(svc)
    a.add("junk")
    assert "junk" not in N.service_names(svc)


def test_none_description_is_treated_as_empty():
    svc = SpecService(siid=2, urn=Urn(raw="x", name="fan"), description=None)  # type: ignore[arg-type]
    assert N.service_names(svc) == {"fan", "fan-2"}


def _ref_hit(names, patterns):
    pats = [N._compile(p) for p in patterns if p and p.strip()]
    return bool(pats) and any(p.match(n) for n in names for p in pats)


_glob = st.text(alphabet="ab*?[]!.-_ ", max_size=6)


@settings(max_examples=500, deadline=None)
@given(st.lists(st.text(alphabet="ab.-_", max_size=6), max_size=5), st.lists(_glob, max_size=4))
def test_combined_regex_hits_like_one_regex_per_glob(names, patterns):
    assert N._hit(names, patterns) == _ref_hit(names, patterns)
    assert N._hit(set(names), iter(patterns)) == _ref_hit(names, patterns)


def test_blank_patterns_never_hit():
    assert N._hit(["fan"], ["", "  "]) is False
    assert N._hit(["fan"], []) is False
    assert N._hit(["fan"], [" FAN "]) is True
