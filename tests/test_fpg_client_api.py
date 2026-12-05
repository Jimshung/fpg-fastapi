from app.services.fpg_http_client import FpgHttpClient


def test_client_exposes_site_data_methods():
    # build_site 依賴這些方法；曾經因區段替換被誤刪過
    for name in ("fetch_bid_overview", "fetch_history", "fetch_wins", "search_bid_history", "fetch_bid_detail_html"):
        assert callable(getattr(FpgHttpClient, name)), name
