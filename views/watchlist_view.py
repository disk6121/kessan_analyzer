
from database.db import get_watchlist
import streamlit as st
import pandas as pd
import re
import json
import math


def render_watchlist_info(stock_meta):

    ticker = str(stock_meta.get("ticker", "")).strip()

    # ウォッチリストを取得
    df_watchlist = get_watchlist()

    if df_watchlist is None or df_watchlist.empty:
        st.caption("ウォッチリストに登録されていません。")
        return

    # 証券コードで対象企業を抽出
    df_target = df_watchlist[
        df_watchlist["ticker"].astype(str).str.strip() == ticker
    ]

    if df_target.empty:
        st.caption("ウォッチリストに登録されていません。")
        return

    row = df_target.iloc[0]

    # 各項目を取得
    investment_memo = row.get("investment_memo", "")
    is_favorite = row.get("is_favorite", False)
    is_short_term = row.get("is_short_term", False)
    evaluation = row.get("evaluation", "")

    # NaN対策
    investment_memo = (
        "" if pd.isna(investment_memo) else str(investment_memo)
    )

    evaluation = (
        "" if pd.isna(evaluation) else str(evaluation)
    )

    is_favorite = False if pd.isna(is_favorite) else bool(is_favorite)
    is_short_term = False if pd.isna(is_short_term) else bool(is_short_term)

    st.markdown("##### 📝 投資情報")


    # 投資候補・評価
    col1, col2, col3, col4 = st.columns(4)

    with col1:
        st.markdown("**投資メモ**")
        st.write(investment_memo if investment_memo else "（未登録）")
    
    with col2:
        st.markdown("**長期投資候補**")
        st.write("✅ ON" if is_favorite else "OFF")

    with col3:
        st.markdown("**短期投資候補**")
        st.write("✅ ON" if is_short_term else "OFF")

    with col4:
        st.markdown("**評価**")
        st.write(evaluation if evaluation else "（未登録）")

