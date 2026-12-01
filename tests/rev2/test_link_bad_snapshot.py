"""R6 review LINK-1: a malformed SUB snapshot must not end the link retry loop for good.

Before the fix ``_apply_snapshot`` raised outside the ``try`` in ``_connect_link``, the
``_link_loop`` task died, and the transport stayed on MQTT until HA was restarted."""
import asyncio

from unihome.transports.xiaomihub.link import codec as C

from ..link.test_transport import until, world  # noqa: F401  (fixture)


async def test_bad_snapshot_is_retried_and_link_comes_up(world):  # noqa: F811
    broker, hub, rig, make, serve_unix, _ = world
    srv = await serve_unix()
    real = srv._handle
    bad = {"left": 1}

    async def handle(sess, ftype, seq, body):
        if ftype == C.SUB and bad["left"]:
            bad["left"] -= 1
            sess.w.write(C.encode_frame(C.RESULT, seq, ["not", "a", "snapshot"]))
            return
        await real(sess, ftype, seq, body)

    srv._handle = handle
    t = await make()
    assert await until(lambda: t.channel == "link-unix", 3.0), t.status()
    assert srv.accepts >= 2 and bad["left"] == 0
    assert t.health.errors >= 1
    assert {d.did for d in await t.list_devices()} == {"5001", "5002"}
    await asyncio.wait_for(t.stop(), 3)
