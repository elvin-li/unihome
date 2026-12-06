from custom_components.unihome.core import cloud
from custom_components.unihome import services
from custom_components.unihome.core.redact import MASK, REDACTED, mask_middle, scrub


def test_scrub_and_masks_keep_their_output():
    assert scrub("token=abc def") == f"token={REDACTED} def"
    assert scrub("x " + "a1" * 12) == f"x {REDACTED}"
    assert mask_middle("abcdefghij", 2, 2) == "ab******ij"
    assert services.mask_secret("0123456789ab") == "0123****89ab"
    assert services.mask_secret("short") == "*****"
    assert cloud.mask_user("123456789") == "12*****89"
    assert cloud.mask_user("1234") == "1" + MASK and cloud.mask_user(None) == ""
