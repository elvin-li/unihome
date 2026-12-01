from unihome.daemon.metrics import Metrics


def test_counter_histogram_gauge_render():
    m = Metrics()
    m.describe("c_total", "a counter")
    m.inc("c_total", {"result": "ok"})
    m.inc("c_total", {"result": "ok"}, by=2)
    m.observe("lat", 0.003)
    m.observe("lat", 0.2)
    m.observe("lat", 99)
    m.gauge_fn("g", "gauge", lambda: [({"t": 'a"b'}, 1.5)])
    out = m.render()
    assert 'c_total{result="ok"} 3' in out
    assert "# HELP c_total a counter" in out
    assert 'lat_bucket{le="0.005"} 1' in out
    assert 'lat_bucket{le="0.25"} 2' in out
    assert 'lat_bucket{le="+Inf"} 3' in out
    assert "lat_count 3" in out
    assert 'g{t="a\\"b"} 1.5' in out
    assert "unihome_uptime_seconds" in out
    assert m.counter_value("c_total", {"result": "ok"}) == 3
    assert m.hist_count("lat") == 3


def test_broken_gauge_does_not_break_scrape():
    m = Metrics()
    m.gauge_fn("bad", "x", lambda: 1 / 0)
    assert "unihome_uptime_seconds" in m.render()
