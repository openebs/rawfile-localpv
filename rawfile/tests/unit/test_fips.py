import pytest
from utils import fips


@pytest.mark.parametrize("mode", [True, False])
def test_check_fips_matching_mode(monkeypatch, mode):
    monkeypatch.setattr(fips, "fips_enabled", lambda: mode)
    fips.check_fips(mode)


@pytest.mark.parametrize("mode", [True, False])
def test_check_fips_mismatching_mode(monkeypatch, mode):
    monkeypatch.setattr(fips, "fips_enabled", lambda: not mode)
    with pytest.raises(RuntimeError, match=f"--supports-fips={str(mode).lower()}"):
        fips.check_fips(mode)
