from lib.nav import torrserver


def test_torznab_flow_is_removed_from_torrserver_navigation():
    assert not hasattr(torrserver, "torznab_search")
    assert callable(torrserver.torrserver_add)
