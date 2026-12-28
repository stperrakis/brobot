"""The extra clocks on the overview."""
import pytest

ATHENS = {"place": "Office in Patras", "zone": "Europe/Athens"}


def test_clocks_are_kept_in_order_and_removed(world):
    client = world.client()
    assert client.get("/api/clocks").json() == []
    clocks = [ATHENS, {"place": "Buenos Aires", "zone": "America/Argentina/Buenos_Aires"}]
    assert client.put("/api/clocks", json={"clocks": clocks}).json() == clocks
    assert world.client().get("/api/clocks").json() == clocks
    client.put("/api/clocks", json={"clocks": clocks[1:]})
    assert client.get("/api/clocks").json() == clocks[1:]
    settings = client.get("/api/settings").json()
    assert "clocks" not in settings, "the settings page has no field for them"
    assert client.put("/api/settings", json=settings).status_code == 200
    assert client.get("/api/clocks").json() == clocks[1:]


@pytest.mark.parametrize("clocks", [[{**ATHENS, "place": " "}], [{**ATHENS, "place": "x" * 61}],
    [{**ATHENS, "zone": "<script>"}], [{**ATHENS, "zone": ""}], [ATHENS] * 13])
def test_odd_clocks_are_refused(world, clocks):
    client = world.client()
    assert client.put("/api/clocks", json={"clocks": clocks}).status_code == 422
    assert client.get("/api/clocks").json() == []


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_clocks_need_a_login(world, method):
    assert world.client(login=False).request(method, "/api/clocks", json={}).status_code == 401
