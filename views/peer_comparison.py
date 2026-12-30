import pandas as pd
import streamlit as st
import json

from database.db import get_watchlist
from database.supabase_client import supabase
from database.load_repository import load_peer_summary
from database.load_repository import load_analysis_data
from services.analysis_loader import prepare_analysis_for_view
from services.analysis_loader import restore_analysis_to_session


def load_json(value):
    if value is None:
        return {}
    if isinstance(value, dict):
        return value      # Supabase
    return json.loads(value)   # SQLite


def safe_float(x):
    try:
        return float(x)
    except:
        return None


def ticker_key(value):
    """証券コードの表記ゆれを統一"""
    if value is None:
        return ""
    value = str(value).strip()
    if value.endswith(".0"):
        value = value[:-2]
    return value


def get_watchlist_info(watchlist_map, ticker):
    """ウォッチリストから投資メモ・評価を取得"""
    info = watchlist_map.get(ticker_key(ticker), {})

    memo = info.get("investment_memo") or ""

    # 評価のDBカラム名に対応
    evaluation = (
        info.get("evaluation")
        or info.get("評価")
        or info.get("rating")
        or ""
    )

    return memo, evaluation


def find_peer_candidates(current_ticker, existing_tickers):
    """
    全社のpeer_comparison_jsonを検索し、
    現在分析中の銘柄を同業他社として登録している会社を抽出
    """

    response = (
        supabase
        .table("initial_data")
        .select("ticker, peer_comparison_json")
        .execute()
    )

    candidates = []

    current_key = ticker_key(current_ticker)
    existing_keys = {
        ticker_key(t) for t in existing_tickers if ticker_key(t)
    }

    # 会社情報を取得
    watchlist_df = get_watchlist()

    company_map = {}
    if not watchlist_df.empty:
        company_map = {
            ticker_key(row["ticker"]): row
            for _, row in watchlist_df.iterrows()
        }

    for record in response.data:

        owner_ticker = ticker_key(record.get("ticker"))

        # 自社自身は除外
        if owner_ticker == current_key:
            continue

        peer_data = load_json(record.get("peer_comparison_json"))

        if isinstance(peer_data, dict):
            peer_data = peer_data.get("data", [])

        if not isinstance(peer_data, list):
            continue

        # 他社の比較表に現在の分析銘柄が存在するか確認
        found = any(
            ticker_key(peer.get("証券コード")) == current_key
            for peer in peer_data
            if isinstance(peer, dict)
        )

        if not found:
            continue

        # 既に比較表に登録済みなら除外
        if owner_ticker in existing_keys:
            continue

        company_info = company_map.get(owner_ticker, {})

        company_name = (
            company_info.get("company_name", "")
            if company_info is not None
            else ""
        )

        if not company_name:
            company_name = owner_ticker

        candidates.append({
            "会社名": company_name,
            "証券コード": owner_ticker
        })

    # 証券コードの重複を除去
    unique_candidates = {
        item["証券コード"]: item
        for item in candidates
    }

    return list(unique_candidates.values())


def render_peer_comparison(tic, comp, analysis):

    row_data, meta_row = load_analysis_data(tic)

    # ----------------------------------
    # ウォッチリスト取得
    # ----------------------------------

    watchlist_df = get_watchlist()

    watchlist_map = {}

    if not watchlist_df.empty:
        watchlist_map = {
            ticker_key(row["ticker"]): row
            for _, row in watchlist_df.iterrows()
        }

    current_memo, current_evaluation = get_watchlist_info(
        watchlist_map, tic
    )

    # ----------------------------------
    # 現在分析中の会社の財務情報
    # ----------------------------------

    ap = analysis["meta"].get("annual_performance") or {}
    history = ap.get("history", {})

    actual_years = sorted(
        [k for k, v in history.items() if v.get("type") == "actual"]
    )

    current_year = history[actual_years[-1]] if actual_years else {}
    previous_year = history[actual_years[-2]] if len(actual_years) >= 2 else {}

    annual_sales = safe_float(current_year.get("revenue")) or 0
    annual_operating_income = safe_float(
        current_year.get("operating_income")
    ) or 0

    previous_sales = safe_float(previous_year.get("revenue")) or 0

    sales_growth = (
        (annual_sales - previous_sales) / previous_sales * 100
        if previous_sales > 0 else None
    )

    op_margin = (
        annual_operating_income / annual_sales * 100
        if annual_sales else None
    )

    financial_meta = (
        load_json(meta_row["financial_meta_json"])
        if meta_row and meta_row.get("financial_meta_json")
        else {}
    )

    exchange_name = financial_meta.get("exchange_name") or "不明"
    equity_ratio = safe_float(financial_meta.get("equity_ratio")) or 0

    shares_issued = safe_float(
        analysis["meta"].get("shares_issued")
    ) or 0

    treasury_shares = safe_float(
        analysis["meta"].get("treasury_shares")
    ) or 0

    ns_shares = shares_issued - treasury_shares

    price = (
        safe_float(meta_row.get("current_price"))
        if meta_row else None
    )

    ap_forecast = analysis["meta"].get("user_forecast") or {}
    year1 = ap_forecast.get("year1", {})

    user_fc_net_income = safe_float(year1.get("net_income"))

    user_fc_per = None

    if (
        user_fc_net_income is not None
        and user_fc_net_income > 0
        and ns_shares > 0
        and price is not None
    ):
        user_fc_eps = (user_fc_net_income / ns_shares) * 1000000

        if user_fc_eps > 0:
            user_fc_per = price / user_fc_eps

    # ----------------------------------
    # 比較表の列
    # ----------------------------------

    columns = [
        "会社名",
        "証券コード",
        "上場区分",
        "投資メモ",
        "評価",
        "PER",
        "独自予想PER",
        "PBR",
        "配当利回り",
        "自己資本比率",
        "通期実績売上",
        "売上成長率",
        "通期実績営業利益率"
    ]

    # ----------------------------------
    # 比較表の初期化
    # ----------------------------------

    if (
        "peer_comparison_df" not in st.session_state
        or not isinstance(
            st.session_state.peer_comparison_df, pd.DataFrame
        )
        or st.session_state.peer_comparison_df.empty
        or ticker_key(
            st.session_state.peer_comparison_df.iloc[0].get("証券コード")
        ) != ticker_key(tic)
    ):

        first_row = {
            "会社名": comp,
            "証券コード": tic,
            "上場区分": exchange_name,
            "投資メモ": current_memo,
            "評価": current_evaluation,
            "PER": (
                f"{float(meta_row['per']):.2f}"
                if meta_row and meta_row.get("per") not in (None, "")
                else ""
            ),
            "独自予想PER": (
                f"{user_fc_per:.2f}"
                if user_fc_per is not None else ""
            ),
            "PBR": (
                f"{float(meta_row['pbr']):.2f}"
                if meta_row and meta_row.get("pbr") not in (None, "")
                else ""
            ),
            "配当利回り": (
                f"{float(meta_row['div_yield']):.2f}%"
                if meta_row and meta_row.get("div_yield") not in (None, "")
                else ""
            ),
            "自己資本比率": f"{equity_ratio:.1f}%",
            "通期実績売上": str(int(annual_sales)) if annual_sales else "",
            "売上成長率": (
                f"{sales_growth:.1f}%"
                if sales_growth is not None else ""
            ),
            "通期実績営業利益率": (
                f"{op_margin:.1f}%"
                if op_margin is not None else ""
            )
        }

        empty_rows = [
            {col: "" for col in columns}
            for _ in range(5)
        ]

        st.session_state.peer_comparison_df = pd.DataFrame(
            [first_row] + empty_rows,
            columns=columns
        )

    # ----------------------------------
    # 既存データの列を補完
    # ----------------------------------

    peer_df = st.session_state.peer_comparison_df.copy()

    for col in columns:
        if col not in peer_df.columns:
            peer_df[col] = ""

    peer_df = peer_df[columns].reset_index(drop=True)

    # ----------------------------------
    # 比較候補の抽出・表示
    # ----------------------------------

    existing_tickers = peer_df["証券コード"].tolist()

    candidates = find_peer_candidates(tic, existing_tickers)

    if candidates:

        st.markdown("#### 🔎 比較候補")

        st.caption(
            "他社の同業他社比較表に、現在分析中の会社が登録されています。"
            "比較対象として追加できます。"
        )

        candidate_df = pd.DataFrame(candidates)

        st.dataframe(
            candidate_df,
            width="stretch",
            hide_index=True
        )

        candidate_cols = st.columns(4)

        for i, candidate in enumerate(candidates):

            candidate_ticker = candidate["証券コード"]
            candidate_name = candidate["会社名"]

            with candidate_cols[i % 4]:

                if st.button(
                    f"＋ {candidate_name}",
                    key=f"add_peer_candidate_{tic}_{candidate_ticker}",
                    use_container_width=True
                ):

                    new_row = {
                        col: "" for col in columns
                    }

                    new_row["会社名"] = candidate_name
                    new_row["証券コード"] = candidate_ticker

                    # 保存済み分析データから比較情報を取得
                    peer = load_peer_summary(candidate_ticker)

                    if peer is not None:
                        for col in columns:
                            if col in peer:
                                new_row[col] = peer[col]

                    # ウォッチリストの情報を反映
                    memo, evaluation = get_watchlist_info(
                        watchlist_map, candidate_ticker
                    )

                    new_row["投資メモ"] = memo
                    new_row["評価"] = evaluation

                    # 空欄に追加
                    empty_index = None

                    for idx in range(len(peer_df)):
                        if not ticker_key(
                            peer_df.at[idx, "証券コード"]
                        ):
                            empty_index = idx
                            break

                    if empty_index is not None:
                        peer_df.loc[empty_index] = new_row
                    else:
                        peer_df = pd.concat(
                            [
                                peer_df,
                                pd.DataFrame([new_row])
                            ],
                            ignore_index=True
                        )

                    st.session_state.peer_comparison_df = peer_df.copy()

                    # data_editorの古い入力状態をリセット
                    st.session_state.pop(
                        "peer_comparison_editor", None
                    )

                    st.rerun()

    # ----------------------------------
    # 同業他社比較表
    # ----------------------------------

    st.markdown("#### 📊 同業他社比較")

    with st.form(key=f"user_comparison_form_{tic}"):

        edited_df = peer_df.copy()

        # 先頭行は現在分析中の会社
        edited_df.loc[0] = {
            "会社名": comp,
            "証券コード": tic,
            "上場区分": exchange_name,
            "投資メモ": current_memo,
            "評価": current_evaluation,
            "PER": (
                f"{float(meta_row['per']):.2f}"
                if meta_row and meta_row.get("per") not in (None, "")
                else ""
            ),
            "独自予想PER": (
                f"{user_fc_per:.2f}"
                if user_fc_per is not None else ""
            ),
            "PBR": (
                f"{float(meta_row['pbr']):.2f}"
                if meta_row and meta_row.get("pbr") not in (None, "")
                else ""
            ),
            "配当利回り": (
                f"{float(meta_row['div_yield']):.2f}%"
                if meta_row and meta_row.get("div_yield") not in (None, "")
                else ""
            ),
            "自己資本比率": f"{equity_ratio:.1f}%",
            "通期実績売上": str(int(annual_sales)) if annual_sales else "",
            "売上成長率": (
                f"{sales_growth:.1f}%"
                if sales_growth is not None else ""
            ),
            "通期実績営業利益率": (
                f"{op_margin:.1f}%"
                if op_margin is not None else ""
            )
        }

        edited_df = st.data_editor(
            edited_df,
            width="stretch",
            num_rows="fixed",
            key="peer_comparison_editor"
        )

        submitted = st.form_submit_button(
            "💾 同業他社比較を更新",
            width="stretch"
        )

    # ----------------------------------
    # 比較表の更新
    # ----------------------------------

    if submitted:

        for i in range(len(edited_df)):

            ticker = ticker_key(
                edited_df.at[i, "証券コード"]
            )

            if not ticker:
                continue

            # 現在分析中の会社は既に最新情報を表示している
            if ticker == ticker_key(tic):
                continue

            peer = load_peer_summary(ticker)

            if peer is not None:

                for col in columns:
                    if col in peer:
                        edited_df.at[i, col] = peer[col]

            # 投資メモ・評価はウォッチリストから取得
            memo, evaluation = get_watchlist_info(
                watchlist_map, ticker
            )

            edited_df.at[i, "投資メモ"] = memo
            edited_df.at[i, "評価"] = evaluation

        st.session_state.peer_comparison_df = (
            edited_df.copy().reset_index(drop=True)
        )

        st.success("同業他社比較表を更新しました")



    # ----------------------------------
    # 同業他社リンク（別タブで開く）
    # ----------------------------------

    st.markdown("#### 同業他社リンク")

    from urllib.parse import urlencode

    peer_df = st.session_state.peer_comparison_df

    cols = st.columns(5)

    i = 0

    # Streamlit CloudのアプリURL
    base_url = "https://kessananalyzer-6gcx7fg86rx6jswqnueafn.streamlit.app/"

    for _, row in peer_df.iterrows():

        ticker = ticker_key(row["証券コード"])
        company = str(row["会社名"]).strip()

        if not ticker or ticker == ticker_key(tic):
            continue

        # 別タブ用URL
        peer_url = (
            f"{base_url}?"
            f"{urlencode({
                'ticker': ticker,
                'mode': 'saved'
            })}"
        )

        with cols[i % 5]:

            st.link_button(
                company,
                peer_url,
                use_container_width=True
            )

        i += 1
