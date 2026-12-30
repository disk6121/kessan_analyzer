import io
import re
import os
import requests
import streamlit as st
import pandas as pd
import json

from datetime import datetime
from urllib.parse import quote_plus, urlparse
from decimal import Decimal, ROUND_HALF_UP
from database.db import refresh_watchlist_prices_batch
from database.db import get_watchlist
from database.db import delete_company
from utils.get_alert_utils import get_alert_status
from database.save_repository import save_companies_memo
from database.save_repository import save_common_note
from database.save_repository import save_analysis_data
from database.load_repository import load_common_note
from views.peer_comparison import render_peer_comparison
from views.investment_report import render_investment_report
from services.analysis_loader import restore_analysis_to_session
from services.analysis_loader import load_saved_reports_to_session
from services.analysis_loader import restore_saved_user_data_to_session
from services.gemini_service import investigate_topic
from services.gemini_service import investigate_custom_query
from services.analysis_manager import manage_analysis
from services.analysis_loader import prepare_analysis_for_view
from services.investment_report import generate_investment_report
from services.calc_expectation_service import calc_expectation
from services.announcement_service import get_company_schedule
from services.announcement_service import get_schedule_dict
from services.announcement_service import get_days_until_announcement
from services.announcement_service import get_days_diff
from services.web_pdf import download_pdf_from_url
from services.web_pdf import render_web_kessan_search
from services.screening_service import screening_to_dict
from services.screening_service import screening_float
from services.screening_service import screening_fetch_all
from services.screening_service import screening_normalize_ticker
from services.screening_service import screening_extract_quarters
from services.screening_service import screening_growth
from services.screening_service import screening_build_company
from services.screening_service import screening_filter_range
from services.screening_service import screening_range_input
from views.analysis_view import render_analysis_visuals

import time
import requests

from bs4 import BeautifulSoup
from pypdf import PdfReader
from io import BytesIO
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urljoin
from urllib.parse import urlencode
from database.supabase_client import supabase

# =========================================================
# api取得
# =========================================================
api_key = os.environ.get("GEMINI_API_KEY")
if not api_key:
    api_key = st.sidebar.text_input("Gemini API Keyを入力してください", type="password")

# ==========================================================
# Web検索・決算短信PDF取得
# ==========================================================

class WebPDFFile:
    """
    Webから取得したPDFを、
    StreamlitのUploadedFileと同じように扱うためのクラス
    """

    def __init__(self, name, data):
        self.name = name
        self.data = data

    def getbuffer(self):
        return memoryview(self.data)

    def getvalue(self):
        return self.data

    def read(self):
        return self.data

    def seek(self, position):
        self._buffer = io.BytesIO(self.data)
        self._buffer.seek(position)






# ---------------------------------------------------------
# タイトル
# ---------------------------------------------------------
st.set_page_config(page_title="決算分析アプリ", layout="wide")
st.title("📊 決算短信分析アプリ")

# ---------------------------------------------------------
# スマホ・PC表示切り替え
# ---------------------------------------------------------
st.markdown("""
<style>

/* 通常はスマホ用表示を隠す */
.st-key-mobile_alert_view,
.st-key-mobile_schedule_view {
    display: none;
}

/* スマホ表示 */
@media (max-width: 768px) {

    /* PC用表示を隠す */
    .st-key-desktop_alert_view,
    .st-key-desktop_schedule_view {
        display: none !important;
    }

    /* スマホ用表示を出す */
    .st-key-mobile_alert_view,
    .st-key-mobile_schedule_view {
        display: block !important;
    }

}

</style>
""", unsafe_allow_html=True)


# ---------------------------------------------------------
# 【構成１】ウォッチリスト（既存データ）
# ---------------------------------------------------------
st.subheader("🗂️ 保存済み企業一覧")

# 【1-1】株価更新ボタン
col1, col2 = st.columns([1, 4])
with col1:
    if st.button("🔄 株価更新",width="stretch"):
        refresh_watchlist_prices_batch()
        st.success("株価を更新しました")
        st.rerun()

def calculate_target_price(eps, assumed_per):
    """想定EPS × 想定PERを四捨五入して目標株価を計算"""

    if eps is None or assumed_per is None:
        return None

    try:
        value = Decimal(str(eps)) * Decimal(str(assumed_per))

        return int(
            value.quantize(
                Decimal("1"),
                rounding=ROUND_HALF_UP
            )
        )

    except Exception:
        return None

# ---------------------------------------------------------
# スマホ用カード表示
# ---------------------------------------------------------
def render_mobile_cards(df, show_memo=False, show_date=False):
    if df.empty:
        st.caption("該当する銘柄はありません")
        return

    for _, row in df.iterrows():
        with st.container(border=True):
            # 企業名・証券コード
            st.markdown(
                f"**{row['企業名']}**　`{row['証券コード']}`"
            )

            # 決算予定日
            if show_date and "決算予定" in df.columns:
                st.caption(f"📅 決算予定：{row['決算予定']}")

            # 乖離率・決算期待度
            if "乖離率(%)" in df.columns:
                deviation = row["乖離率(%)"]
                expectation = row["決算期待度(%)"]

                metric_parts = []

                if pd.notna(deviation):
                    metric_parts.append(f"乖離率 **{deviation:+.1f}%**")

                if pd.notna(expectation):
                    metric_parts.append(f"決算期待度 {expectation}%")

                if metric_parts:
                    st.markdown("　｜　".join(metric_parts))

            # 長期・短期投資候補
            if "長期投資候補" in df.columns:
                long_term = "ON" if row["長期投資候補"] else "OFF"
                short_term = "ON" if row["短期投資候補"] else "OFF"
                st.caption(
                    f"長期候補：{long_term}　｜　短期候補：{short_term}"
                )

            # 投資メモは折りたたんで表示
            if show_memo and "投資メモ" in df.columns:
                memo = row["投資メモ"]
                if pd.notna(memo) and str(memo).strip():
                    with st.expander("📝 投資メモ"):
                        st.write(str(memo))


# 【1-2】ウォッチリストを表形式で表示
df_db = get_watchlist()

# 保存日の新しい順に並べ替え
df_db["saved_date"] = pd.to_datetime(
    df_db["saved_date"],
    format="mixed",
    errors="coerce",
    utc=True
)

df_db = df_db.sort_values(
    "saved_date",
    ascending=False
).reset_index(drop=True)

df_db["saved_date"] = df_db["saved_date"].dt.tz_convert("Asia/Tokyo")

# 決算予定情報
schedule_dict = get_schedule_dict("kessan_schedule.xlsx")

df_db["schedule"] = df_db["ticker"].apply(
    lambda x: get_company_schedule(x, schedule_dict)
)

df_db["announcement_date"] = df_db["schedule"].apply(
    lambda x: x["announcement_date"] if x else pd.NaT
)

df_db["announcement_type"] = df_db["schedule"].apply(
    lambda x: x["announcement_type"] if x else ""
)

df_db["days_until"] = df_db["announcement_date"].apply(
    get_days_until_announcement
)

df_db["announcement_display"] = df_db.apply(
    lambda row:
        f'{row["announcement_date"].strftime("%Y/%m/%d")} ({row["days_until"]})'
        if pd.notna(row["announcement_date"])
        else "",
    axis=1
)

df_db["days_diff"] = df_db["announcement_date"].apply(
    get_days_diff
)

df_db["expectation"] = df_db.apply(
    calc_expectation,
    axis=1
)


if not df_db.empty:

    df_db["is_favorite"] = df_db["is_favorite"].fillna(False)
    df_db["is_short_term"] = df_db["is_short_term"].fillna(False)

    df_db["assumed_eps"] = pd.to_numeric(df_db["assumed_eps"],errors="coerce")
    
    df_db["assumed_per"] = pd.to_numeric(
        df_db["assumed_per"],
        errors="coerce"
    )

    df_db["target_price"] = df_db.apply(
        lambda row: calculate_target_price(
            row["assumed_eps"],
            row["assumed_per"]
        ),
        axis=1
    )

    # 表示用DataFrame
    df_display = df_db[
        [
            "ticker",
            "company_name",
            "investment_memo",
            "saved_date",
            "current_price",
            "is_favorite",
            "is_short_term",
            "evaluation",
            "assumed_per",
            "assumed_eps",
            "target_price",
            "expectation"
        ]
    ].rename(columns={
        "ticker": "証券コード",
        "company_name": "企業名",
        "investment_memo": "投資メモ",
        "saved_date": "保存日",
        "current_price": "株価",
        "is_favorite": "長期投資候補",
        "is_short_term": "短期投資候補",
        "evaluation": "評価",
        "assumed_per": "想定PER",
        "assumed_eps": "想定EPS",
        "target_price": "目標株価",
        "expectation": "決算期待度(%)"
    })

    df_display["保存日"] = df_display["保存日"].dt.strftime(
        "%Y-%-m-%-d %H:%M"
    )

    edited_df = st.data_editor(
        df_display,

        column_config={
            "長期投資候補": st.column_config.CheckboxColumn(
                help="長期投資候補として登録"
            ),

            "短期投資候補": st.column_config.CheckboxColumn(
                help="短期投資候補として登録"
            ),

            "投資メモ": st.column_config.TextColumn(
                width="large"
            ),

            "評価": st.column_config.TextColumn(
                help="企業の評価を自由に入力"
            ),

            "想定PER": st.column_config.NumberColumn(
                help="想定するPERを入力",
                format="%.1f"
            ),

            "想定EPS": st.column_config.NumberColumn(
                format="%.1f"
            ),

            "目標株価": st.column_config.NumberColumn(
                format="%d"
            )
        },

        disabled=[
            "証券コード",
            "企業名",
            "保存日",
            "株価",
            "想定EPS",
            "目標株価",
            "決算期待度(%)"
        ],

        width="stretch",
        key="editor_v2"
    )

    

# 【1-3】ウォッチリストの修正保存ボタンと削除ボタン
    col_btn1, col_btn2 = st.columns([1, 1])

    with col_btn1:
        if st.button(
            "📌 リストの変更（候補・評価・PER・メモ）を保存する",
            width="stretch"
        ):

            updated_count = save_companies_memo(
                edited_df,
                df_display
            )

            if updated_count > 0:
                st.success(
                    f"{updated_count}銘柄の変更内容をSupabaseに保存しました！"
                )
            else:
                st.info("変更された項目はありませんでした。")

            st.rerun()
    
    with col_btn2:
        # st.markdown("🗑️ **削除する企業**")
        # 証券コードを手入力
        delete_ticker_input = st.text_input(
            "証券コード",
            placeholder="削除する企業の証券コードを入力　例：7203",
            label_visibility="collapsed",
            key="delete_ticker_input"
        )
        if delete_ticker_input:
            # 前後の空白を削除
            ticker_to_delete = delete_ticker_input.strip().upper()
            # 入力された証券コードに一致する企業を検索
            matched = df_db[
                df_db["ticker"].astype(str).str.upper() == ticker_to_delete
            ]

            if len(matched) == 0:

                st.warning(
                    f"証券コード「{ticker_to_delete}」の企業は"
                    "ウォッチリストにありません。"
                )

            else:
                company_name = matched.iloc[0]["company_name"]
    
                st.warning(
                    f"⚠️ **{company_name}** のデータを削除しますか？"
                )

                if st.button(
                    f"🚨 {ticker_to_delete} を完全に削除",
                    type="primary",
                    width="stretch",
                    key="delete_company_button"
                ):
                    delete_company(ticker_to_delete)

                    st.success(
                        f"🗑️ [{ticker_to_delete}] "
                        f"{company_name} のデータを削除しました。"
                    )

                    st.rerun()


# 【1-4】全体メモ欄
    with st.expander("📝 共通メモ"):
        if "common_note_editor" not in st.session_state:
            st.session_state.common_note_editor = load_common_note()

        st.text_area(
            "",
            height=180,
            key="common_note_editor"
        )

        if st.button("💾 メモを保存", key="save_common_note"):
            save_common_note(st.session_state.common_note_editor)
            st.success("保存しました")


# 【1-5】アラート点灯リスト
    with st.expander("🗂️ アラート点灯リスト"):

        threshold = st.slider(
            "参考銘柄に表示する最低乖離率（％）",
            min_value=0,
            max_value=100,
            value=40,
            step=5
        )

        alert_data = edited_df.copy()

        # チェックボックスの欠損値対策
        for col in ["長期投資候補", "短期投資候補"]:
            alert_data[col] = (
                alert_data[col].fillna(False).astype(bool)
            )

        # 数値型に変換
        for col in ["株価", "目標株価"]:
            alert_data[col] = pd.to_numeric(
                alert_data[col],
                errors="coerce"
            )
    
        # 目標株価と現在株価の乖離率
        # （目標株価 - 現在株価）÷ 現在株価 × 100
        alert_data["乖離率(%)"] = (
            (
                alert_data["目標株価"] - alert_data["株価"]
            )
            / alert_data["株価"].where(alert_data["株価"] > 0)
            * 100
        )

        # 共通表示列
        display_cols = [
            "証券コード",
            "企業名",
            "投資メモ",
            "乖離率(%)",
            "決算期待度(%)"
        ]

        # 表示用の乖離率は小数第1位まで
        alert_data["乖離率(%)"] = alert_data["乖離率(%)"].round(1)

        # =====================================================
        # ① 買いシグナル（短期）
        # 株価 < 目標株価 ＋ 短期候補ON ＋ 乖離率が閾値以上
        # =====================================================
        buy_short_df = alert_data[
            (alert_data["株価"] < alert_data["目標株価"])
            & (alert_data["短期投資候補"])
            & (alert_data["乖離率(%)"] >= threshold)
        ].copy()

        buy_short_df = buy_short_df.sort_values(
            "乖離率(%)",
            ascending=False,
            na_position="last"
        )[display_cols]

        # =====================================================
        # ② 売りシグナル（短期）
        # 株価 > 目標株価 ＋ 短期候補ON ＋ 乖離率の絶対値が閾値以上
        # =====================================================
        sell_short_df = alert_data[
            (alert_data["株価"] > alert_data["目標株価"])
            & (alert_data["短期投資候補"])
            & (alert_data["乖離率(%)"] <= -threshold)
        ].copy()

        sell_short_df = sell_short_df.sort_values(
            "乖離率(%)",
            ascending=True,
            na_position="last"
        )[display_cols]


    # =====================================================
    # ③ 買いシグナル（長期）
    # 株価 < 目標株価 ＋ 長期候補ON
    # =====================================================
        buy_long_df = alert_data[
            (alert_data["株価"] < alert_data["目標株価"])
            & (alert_data["長期投資候補"])
        ].copy()

        buy_long_df = buy_long_df.sort_values(
            "乖離率(%)",
            ascending=False,
            na_position="last"
        )[display_cols]

    # =====================================================
    # ④ 参考銘柄（割安）
    # 長期・短期候補OFF ＋ 乖離率 > 閾値
    # =====================================================
        no_candidate = (
            (~alert_data["長期投資候補"])
            & (~alert_data["短期投資候補"])
        )

        reference_cheap_df = alert_data[
            no_candidate
            & (alert_data["乖離率(%)"] > threshold)
        ].copy()

        reference_cheap_df = reference_cheap_df.sort_values(
            "乖離率(%)",
            ascending=False,
            na_position="last"
        )[display_cols]

    # =====================================================
    # ⑤ 参考銘柄（割高）
    # 長期・短期候補OFF ＋ 乖離率 × -1 > 閾値
    # =====================================================
        reference_expensive_df = alert_data[
            no_candidate
            & (alert_data["乖離率(%)"] * -1 > threshold)
        ].copy()

        reference_expensive_df = reference_expensive_df.sort_values(
            "乖離率(%)",
            ascending=True,
            na_position="last"
        )[display_cols]

    # =====================================================
    # PC用表示
    # =====================================================
        with st.container(key="desktop_alert_view"):

            col1, col2 = st.columns(2)

            with col1:
                st.success(
                    f"🟢 買いシグナル（短期） {len(buy_short_df)}件"
                )
                st.dataframe(
                    buy_short_df,
                    width="stretch",
                    hide_index=True
                )

            with col2:
                st.warning(
                    f"🔴 売りシグナル（短期） {len(sell_short_df)}件"
                )
                st.dataframe(
                    sell_short_df,
                    width="stretch",
                    hide_index=True
                )

            col3, col4 = st.columns(2)

            with col3:
                st.info(
                    f"🟢 買いシグナル（長期） {len(buy_long_df)}件"
                )
                st.dataframe(
                    buy_long_df,
                    width="stretch",
                    hide_index=True
                )

            with col4:
                st.info(
                    f"📈 参考銘柄（割安） {len(reference_cheap_df)}件"
                )
                st.dataframe(
                    reference_cheap_df,
                    width="stretch",
                    hide_index=True
                )

            st.info(
                f"📉 参考銘柄（割高） {len(reference_expensive_df)}件"
            )
            st.dataframe(
                reference_expensive_df,
                width="stretch",
                hide_index=True
            )

    # =====================================================
    # スマホ用表示
    # =====================================================
        with st.container(key="mobile_alert_view"):
            alert_options = {
                f"買い（短期） {len(buy_short_df)}件": buy_short_df,
                f"売り（短期） {len(sell_short_df)}件": sell_short_df,
                f"買い（長期） {len(buy_long_df)}件": buy_long_df,
                f"割安（参考） {len(reference_cheap_df)}件": reference_cheap_df,
                f"割高（参考） {len(reference_expensive_df)}件": reference_expensive_df,
            }

            selected_alert = st.selectbox(
                "表示するアラート",
                options=list(alert_options.keys()),
                key="mobile_alert_category",
            )

            render_mobile_cards(
                alert_options[selected_alert],
                show_memo=True,
            )

    

# 【1-6】決算発表スケジュール
    with st.expander("📅 決算発表スケジュール"):

        today_df = df_db[df_db["days_diff"] == 0]

        today_df = today_df[
            [
                "ticker",
                "company_name",
                "is_favorite",
                "is_short_term",
                "expectation"
            ]
        ].rename(columns={
            "ticker": "証券コード",
            "company_name": "企業名",
            "is_favorite": "長期投資候補",
            "is_short_term": "短期投資候補",
            "expectation": "決算期待度(%)"
        })

        upcoming_df = df_db[
            (df_db["days_diff"] >= 1)
            & (df_db["days_diff"] <= 7)
        ].sort_values("days_diff")

        upcoming_df = upcoming_df[
            [
                "ticker",
                "company_name",
                "is_favorite",
                "is_short_term",
                "announcement_display",
                "expectation"
            ]
        ].rename(columns={
            "ticker": "証券コード",
            "company_name": "企業名",
            "is_favorite": "長期投資候補",
            "is_short_term": "短期投資候補",
            "announcement_display": "決算予定",
            "expectation": "決算期待度(%)"
        })

        recent_df = df_db[
            (df_db["days_diff"] >= -7)
            & (df_db["days_diff"] <= -1)
        ].sort_values("days_diff", ascending=False)

        recent_df = recent_df[
            [
                "ticker",
                "company_name",
                "is_favorite",
                "is_short_term",
                "announcement_display",
                "expectation"
            ]
        ].rename(columns={
            "ticker": "証券コード",
            "company_name": "企業名",
            "is_favorite": "長期投資候補",
            "is_short_term": "短期投資候補",
            "announcement_display": "決算予定",
            "expectation": "決算期待度(%)"
        })

    # =====================================================
    # PC用表示
    # =====================================================
        with st.container(key="desktop_schedule_view"):

            col1, col2, col3 = st.columns(3)

            with col1:
                if not today_df.empty:
                    st.success("🔴 今日発表")
                    st.dataframe(
                        today_df,
                        hide_index=True,
                        width="stretch"
                    )

            with col2:
                if not upcoming_df.empty:
                    st.warning("🟠 7日以内に発表予定")
                    st.dataframe(
                        upcoming_df,
                        hide_index=True,
                        width="stretch"
                    )

            with col3:
                if not recent_df.empty:
                    st.info("🟢 過去7日以内に発表")
                    st.dataframe(
                        recent_df,
                        hide_index=True,
                        width="stretch"
                    )


    # =====================================================
    # スマホ用表示
    # =====================================================
        with st.container(key="mobile_schedule_view"):

            # 1. 決算発表時期を選択
            schedule_options = {
                f"今日の決算 {len(today_df)}件": today_df,
                f"今後7日 {len(upcoming_df)}件": upcoming_df,
                f"直近7日 {len(recent_df)}件": recent_df,
            }

            selected_schedule = st.selectbox(
                "表示する決算スケジュール",
                options=list(schedule_options.keys()),
                key="mobile_schedule_category",
            )

            # 選択された期間のデータを取得
            selected_df = schedule_options[selected_schedule].copy()

            # 2. 投資候補の状態で絞り込み
            candidate_filter = st.selectbox(
                "投資候補で絞り込み",
                options=[
                    "すべて表示",
                    "長期投資候補 ON のみ",
                    "短期投資候補 ON のみ",
                    "長期・短期ともに OFF のみ",
                ],
                key="mobile_schedule_candidate_filter",
            )

            if candidate_filter == "長期投資候補 ON のみ":
                selected_df = selected_df[
                    selected_df["長期投資候補"] == True
                ]

            elif candidate_filter == "短期投資候補 ON のみ":
                selected_df = selected_df[
                    selected_df["短期投資候補"] == True
                ]

            elif candidate_filter == "長期・短期ともに OFF のみ":
                selected_df = selected_df[
                    (selected_df["長期投資候補"] == False)
                    & (selected_df["短期投資候補"] == False)
                ]

            # 3. 絞り込み後の件数を表示
            st.caption(f"該当銘柄：{len(selected_df)}件")

            # 4. 銘柄カードを表示
            render_mobile_cards(
                selected_df,
                show_memo=False,
                show_date=True,
            )


# 【1-7】銘柄スクリーニング
    with st.expander("🔎 銘柄スクリーニング"):

        st.caption(
            "保存済み企業の決算データ・財務指標を使って、"
            "複数条件で銘柄を絞り込みます。"
        )

        with st.expander("⚙️ スクリーニング条件", expanded=True):
            with st.form("stock_screening_form"):
                st.markdown("#### ① 四半期業績")
                st.caption(
                    "成長率は四半期単独の実績値を使って計算します。"
                )
                col1, col2 = st.columns(2)
                with col1:
                    st.markdown("**売上高**")

                    revenue_qoq_range = screening_range_input(
                        "前四半期比（%）",
                        "screen_revenue_qoq"
                    )
                    revenue_yoy_range = screening_range_input(
                        "前年同期比（%）",
                        "screen_revenue_yoy"
                    )

                with col2:
                    st.markdown("**営業利益**")
                    operating_income_qoq_range = screening_range_input(
                        "前四半期比（%）",
                        "screen_operating_income_qoq"
                    )
                    operating_income_yoy_range = screening_range_input(
                        "前年同期比（%）",
                        "screen_operating_income_yoy"
                    )

                st.divider()
                st.markdown("#### ② 収益性")
                col1, col2 = st.columns(2)
                with col1:
                    operating_margin_range = screening_range_input(
                        "営業利益率（%）",
                        "screen_operating_margin"
                    )    
                with col2:
                    roe_range = screening_range_input(
                        "ROE（予想・%）",
                        "screen_roe"
                    )

                st.divider()
                st.markdown("#### ③ 株価指標・企業規模")
                col1, col2 = st.columns(2)
                with col1:
                    per_range = screening_range_input(
                        "PER（倍）",
                        "screen_per"
                    )
                    pbr_range = screening_range_input(
                        "PBR（倍）",
                        "screen_pbr"
                    )
                with col2:
                    dividend_range = screening_range_input(
                        "配当利回り（%）",
                        "screen_dividend"
                    )
                    market_cap_range = screening_range_input(
                        "時価総額（億円）",
                        "screen_market_cap"
                    )

                st.divider()
                submitted = st.form_submit_button(
                    "🔍 この条件で検索",
                    type="primary",
                    width="stretch"
                )

            if submitted:
                with st.spinner("保存済み企業のデータを取得しています..."):
                # ---------------------------------------------
                # Supabaseから全企業データを取得
                # ---------------------------------------------
                    companies_rows = screening_fetch_all("companies")
                    initial_rows = screening_fetch_all("initial_data")

                    # initial_dataをtickerで辞書化
                    initial_map = {
                        screening_normalize_ticker(row.get("ticker")): row
                        for row in initial_rows
                    }

                    # ---------------------------------------------
                    # 各銘柄のスクリーニングデータを作成
                    # ---------------------------------------------
                    records = []

                    for company in companies_rows:
                        ticker = screening_normalize_ticker(
                            company.get("ticker")
                        )
    
                        initial = initial_map.get(ticker)

                        if not initial:
                            continue

                        record = screening_build_company(
                            company,
                            initial
                        )

                        if record:
                            records.append(record)
    
                    result_df = pd.DataFrame(records)

                    # ---------------------------------------------
                    # 指定条件で絞り込み
                    # ---------------------------------------------
                    if not result_df.empty:

                        conditions = [
                            ("売上高QoQ(%)", revenue_qoq_range),
                            ("売上高YoY(%)", revenue_yoy_range),
                            ("営業利益QoQ(%)", operating_income_qoq_range),
                            ("営業利益YoY(%)", operating_income_yoy_range),
                            ("営業利益率(%)", operating_margin_range),
                            ("ROE(予想)(%)", roe_range),
                            ("PER", per_range),
                            ("PBR", pbr_range),
                            ("配当利回り(%)", dividend_range),
                            ("時価総額(億円)", market_cap_range)
                        ]

                        for column, value_range in conditions:
                            result_df = screening_filter_range(
                                result_df,
                                column,
                                value_range[0],
                                value_range[1]
                            )

                    # 検索結果を保存
                    st.session_state.screening_result_df = result_df
                    st.session_state.screening_total_count = len(records)
                    st.session_state.screening_executed = True


        # =========================================================
        # 検索結果表示
        # =========================================================
        if st.session_state.get("screening_executed", False):
            result_df = st.session_state.get(
                "screening_result_df",
                pd.DataFrame()
            )

            total_count = st.session_state.get(
                "screening_total_count",
                0
            )

            st.markdown("#### 📊 検索結果")

            st.caption(
                f"決算データがある銘柄：{total_count}件 "
                f"｜ 条件に一致：{len(result_df)}件"
            )

            if result_df.empty:
                st.info("条件に一致する銘柄はありませんでした。")
            else:

                # ---------------------------------------------
                # 表示用DataFrame
                # ---------------------------------------------
                display_columns = [
                    "証券コード",
                    "企業名",
                    "最新決算期",
                    "売上高QoQ(%)",
                    "売上高YoY(%)",
                    "営業利益QoQ(%)",
                    "営業利益YoY(%)",
                    "営業利益率(%)",
                    "ROE(予想)(%)",
                    "PER",
                    "PBR",
                    "配当利回り(%)",
                    "時価総額(億円)",
                    "投資メモ"
                ]    

                display_df = result_df[
                    display_columns
                ].copy()

                # ---------------------------------------------
                # 数値の表示形式
                # ---------------------------------------------
                number_columns = [
                    "売上高QoQ(%)",
                    "売上高YoY(%)",
                    "営業利益QoQ(%)",
                    "営業利益YoY(%)",
                    "営業利益率(%)",
                    "ROE(予想)(%)",
                    "PER",
                    "PBR",
                    "配当利回り(%)",
                    "時価総額(億円)"
                ]

                column_config = {
                    "証券コード": st.column_config.TextColumn(
                        "証券コード",
                        width="small"
                    ),

                    "企業名": st.column_config.TextColumn(
                        "企業名",
                        width="medium"
                    ),

                    "最新決算期": st.column_config.TextColumn(
                        "最新決算期",
                        width="small"
                    ),

                    "売上高QoQ(%)": st.column_config.NumberColumn(
                        "売上高QoQ",
                        format="%.1f%%"
                    ),

                    "売上高YoY(%)": st.column_config.NumberColumn(
                        "売上高YoY",
                        format="%.1f%%"
                    ),

                    "営業利益QoQ(%)": st.column_config.NumberColumn(
                        "営業利益QoQ",
                        format="%.1f%%"
                    ),

                    "営業利益YoY(%)": st.column_config.NumberColumn(
                        "営業利益YoY",
                        format="%.1f%%"
                    ),

                    "営業利益率(%)": st.column_config.NumberColumn(
                        "営業利益率",
                        format="%.1f%%"
                    ),

                    "ROE(予想)(%)": st.column_config.NumberColumn(
                        "ROE（予想）",
                        format="%.1f%%"
                    ),

                    "PER": st.column_config.NumberColumn(
                        "PER",
                        format="%.1f倍"
                    ),

                    "PBR": st.column_config.NumberColumn(
                        "PBR",
                        format="%.2f倍"
                    ),

                    "配当利回り(%)": st.column_config.NumberColumn(
                        "配当利回り",
                        format="%.2f%%"
                    ),
    
                    "時価総額(億円)": st.column_config.NumberColumn(
                        "時価総額（億円）",
                        format="%.1f"
                    ),

                    "投資メモ": st.column_config.TextColumn(
                        "投資メモ",
                        width="large"
                    )
                }

                st.dataframe(
                    display_df,
                    column_config=column_config,
                    width="stretch",
                    hide_index=True,
                    height=550
                )

                # ---------------------------------------------
                # 選択した銘柄を別タブで開く
                # ---------------------------------------------
                st.divider()
                st.markdown("#### 📂 選択した銘柄の分析画面を開く")

                ticker_options = result_df["証券コード"].astype(str).tolist()

                ticker_name_map = dict(
                    zip(
                        result_df["証券コード"].astype(str),
                        result_df["企業名"].astype(str)
                    )
                )

                selected_screening_ticker = st.selectbox(
                    "分析する銘柄",
                    options=ticker_options,
                    format_func=lambda x: (
                        f"{x}　{ticker_name_map.get(x, '')}"
                    ),
                    key="screening_selected_ticker"
                )

                # ---------------------------------------------
                # 選択銘柄のURLを生成
                # ---------------------------------------------
                from urllib.parse import urlencode

                base_url = "https://kessananalyzer-6gcx7fg86rx6jswqnueafn.streamlit.app/"

                new_tab_url = (
                    f"{base_url}?"
                    f"{urlencode({
                        'ticker': selected_screening_ticker,
                        'mode': 'saved'
                    })}"
                )

                # ---------------------------------------------
                # 別タブで分析画面を開く
                # ---------------------------------------------
                st.link_button(
                    "📊 この銘柄の分析画面を別タブで開く",
                    new_tab_url,
                    type="primary",
                    use_container_width=True
                )



# 【1-8】過去の分析結果詳細の呼び出し
    st.write("#### 📂 過去の分析結果を呼び出す")

    # ---------------------------------------------------------
    # URLパラメータから別タブ用の証券コードを取得
    # ---------------------------------------------------------
    url_ticker = st.query_params.get("ticker", "")
    open_saved_mode = st.query_params.get("mode", "")

    # 別タブから開いた場合はURLの証券コードを優先
    if open_saved_mode == "saved" and url_ticker:
        st.session_state.input_ticker = url_ticker

    # ---------------------------------------------------------
    # 証券コード入力
    # ---------------------------------------------------------
    if "selected_ticker" in st.session_state:
        ticker = st.session_state.pop("selected_ticker")
        st.session_state.input_ticker = ticker

    input_ticker = st.text_input(
        "企業の証券コード（4桁）",
        key="input_ticker",
        max_chars=4,
        placeholder="例: 7203"
    ).strip()

    # ---------------------------------------------------------
    # ボタン表示
    # ---------------------------------------------------------
    if input_ticker and len(input_ticker) == 4 and input_ticker.isdigit():

        col1, col2 = st.columns(2)
        with col1:
            load_button = st.button(
                "📂 この画面で開く",
                use_container_width=True
            )
        with col2:
            # Streamlit CloudのアプリURLを取得
            base_url = "https://kessananalyzer-6gcx7fg86rx6jswqnueafn.streamlit.app/"

            new_tab_url = (
                f"{base_url}?"
                f"{urlencode({'ticker': input_ticker, 'mode': 'saved'})}"
            )

            st.link_button(
                "↗ 別タブで開く",
                new_tab_url,
                use_container_width=True
            )

        # -----------------------------------------------------
        # 通常画面での過去データ呼び出し
        # -----------------------------------------------------
        if load_button:

            # 現在の分析結果を取得
            current_analysis = st.session_state.get(
                "current_analysis",
                {}
            )

            current_meta = current_analysis.get("meta", {})

            current_ticker = str(
                current_meta.get("ticker", "")
            ).replace(".T", "").strip()

            # 銘柄が変わった場合、または分析結果がない場合だけDBから読み込む
            if (
                not current_analysis
                or current_ticker != input_ticker
            ):

                loaded = prepare_analysis_for_view(input_ticker)

                if loaded:

                    # 保存済みデータをセッションに復元
                    restore_analysis_to_session(
                        input_ticker,
                        loaded
                    )

                    # 現在の分析結果を設定
                    st.session_state.current_analysis = {
                        "meta": loaded["meta"],
                        "combined": loaded["combined"],
                        "seg": loaded["seg"],
                        "source": "pdf"
                    }

                    current_analysis = st.session_state.current_analysis

                    st.info(
                        f"📁 データベースから過去データをロードしました。"
                        f"対象企業: {loaded['meta']['company_name']} "
                        f"({loaded['meta']['ticker']}.T)"
                    )

                else:
                    st.error(
                        "該当する企業の保存データが見つかりませんでした。"
                    )

                    st.stop()

            else:
                # すでに同じ銘柄の分析結果がある場合は再ロードしない
                current_analysis = st.session_state.current_analysis

    # ---------------------------------------------------------
    # 別タブから開いた場合の自動ロード
    # ---------------------------------------------------------
    if (
        open_saved_mode == "saved"
        and url_ticker
        and len(url_ticker) == 4
        and url_ticker.isdigit()
    ):

        current_analysis = st.session_state.get(
            "current_analysis",
            {}
        )

        current_meta = current_analysis.get("meta", {})

        current_ticker = str(
            current_meta.get("ticker", "")
        ).replace(".T", "").strip()

        if (
            not current_analysis
            or current_ticker != url_ticker
        ):

            loaded = prepare_analysis_for_view(url_ticker)

            if loaded:
                restore_analysis_to_session(
                    url_ticker,
                    loaded
                )

                st.session_state.current_analysis = {
                    "meta": loaded["meta"],
                    "combined": loaded["combined"],
                    "seg": loaded["seg"],
                    "source": "pdf"
                }

                st.success(
                    f"📁 {loaded['meta']['company_name']} "
                    f"の過去データをロードしました。"
                )

            else:
                st.error(
                    "該当する企業の保存データが見つかりませんでした。"
                )


    # ---------------------------------------------------------
    # Web決算短信の検索・分析
    # ---------------------------------------------------------
    current_analysis = st.session_state.get(
        "current_analysis",
        {}
    )

    current_meta = current_analysis.get("meta", {})

    current_ticker = str(
        current_meta.get("ticker", "")
    ).replace(".T", "").strip()

    # 入力銘柄と現在表示中の分析銘柄が一致する場合のみ表示
    if (
        input_ticker
        and current_analysis
        and current_ticker == input_ticker
    ):

        company_name = current_meta.get(
            "company_name",
            ""
        )

        with st.expander("最新決算取得"):
            render_web_kessan_search(
                input_ticker,
                company_name,
                api_key
            )

# ---------------------------------------------------------
# 【構成２】分析エリア（新規解析）
# ---------------------------------------------------------

# 【2-1-1】新規の決算短信分析
if not input_ticker:

    st.divider()
    st.subheader("📥 新しい決算短信PDFを解析する")

    uploaded_files = st.file_uploader(
        "決算短信のPDFファイルを選択（複数可）",
        type=["pdf"],
        accept_multiple_files=True,
        key="new_uploader"
    )

    if uploaded_files:

        if st.button(
            "すべての決算をまとめて徹底分析",
            type="primary",
            key="analyze_btn"
        ):

            analysis = manage_analysis(
                uploaded_files,
                api_key
            )

            ticker = analysis["meta"]["ticker"]

            st.session_state.current_analysis = analysis

            load_saved_reports_to_session(ticker)

            restore_saved_user_data_to_session(ticker)


# ---------------------------------------------------------
# 【2-1-2】分析結果の共通表示
# ---------------------------------------------------------

if st.session_state.get("current_analysis"):

    analysis = st.session_state.current_analysis

    if "reports_dict" not in st.session_state:
        st.session_state.reports_dict = {}

    if analysis.get("source") in ("pdf", "web"):
        render_analysis_visuals(
            analysis["meta"],
            analysis["combined"],
            analysis["seg"]
        )


# 【2-2】AI定型調査     
    with st.expander("🔍 Webリアルタイム深掘り調査"):
   
        col_b1, col_b2 = st.columns(2)
        col_b3, col_b4 = st.columns(2)
        col_b5, col_b6 = st.columns(2)
        col_b7, col_b8 = st.columns(2)
        clicked_topic = None
        if col_b1.button("🏢 事業概要", width="stretch"): clicked_topic = "事業概要"
        if col_b2.button("📈 増収減収要因", width="stretch"): clicked_topic = "増収減収要因"
        if col_b3.button("💰 増益減益要因", width="stretch"): clicked_topic = "増益減益要因"
        if col_b4.button("🏆 競争優位性", width="stretch"): clicked_topic = "競争優位性"
        if col_b5.button("🚀 成長戦略", width="stretch"): clicked_topic = "成長戦略"
        if col_b6.button("🌏 市場環境", width="stretch"): clicked_topic = "市場環境"
        if col_b7.button("⚠️ 事業リスク", width="stretch"): clicked_topic = "事業リスク"
        if col_b8.button("📊 重要KPI", width="stretch"): clicked_topic = "重要KPI"
    
        comp = analysis["meta"]["company_name"]
        tic = analysis["meta"]["ticker"]

        if clicked_topic:
            result = investigate_topic(api_key, clicked_topic,comp,tic)
            st.session_state.reports_dict[clicked_topic] = result

# 【2-3】AI自由調査

        custom_query = st.text_input(
            label="自由記述調査",
            placeholder=f"例: {comp}の最近の対話型AIに関するプレスリリースや、市場での評価について教えてください。",
            key=f"custom_query_input_{tic}"
        )
   
        if st.button("🔍 自由記述でWebリアルタイム調査を実行", type="secondary", width="stretch"):
            result = investigate_custom_query(api_key, comp, tic, custom_query)
            st.session_state.reports_dict["自由カスタム調査"] = result

        # --- 調査結果の表示エリア ---
        st.divider()
        has_any_report = False
        for label, report_content in st.session_state.reports_dict.items():
            if report_content:
                has_any_report = True
                st.write(f"##### 📝 【{label}】の調査結果")
                st.success(report_content)


# 【2-4】同業他社比較欄
    with st.expander("✍️ 同業他社比較"):
        render_peer_comparison(tic=tic, comp=comp, analysis=analysis)


# 【2-5】AIレポート欄
#    st.write("##### ✍️ AIレポート")
#    col1, col2 = st.columns([1, 4])
#    with col1:
#        if st.button("🌟 この分析結果をもとにAIレポートを作成する", width="stretch"):
#            report = generate_investment_report(api_key,tic)
#            render_investment_report(report)
    
    
# 【2-6】メモ欄
    st.write("##### ✍️ 調査メモ・考察（自由記述欄）")
    if "deep_dive_memo_input" not in st.session_state:
        st.session_state.deep_dive_memo_input = ""
   
    user_memo = st.text_area(
        label="深掘り調査やAIレポートを踏まえたメモをここに入力してください。企業データと一緒にウォッチリストに保存されます。",
        placeholder="例: バリュー株投資候補／グロース株投資候補／割高修正投資候補＿＿買い○○円、売り○○円",
        height=150,
        key="deep_dive_memo_input"
    )
    st.session_state.deep_dive_memo = user_memo


    

# 【2-7】分析結果を保存
    st.divider()
    st.write("#### 💾 この企業のデータをウォッチリストに保存しますか？")
    
    if st.button("🌟 この分析結果をデータベースに保存する", type="primary", width="stretch"):
        save_analysis_data(
            analysis,
            st.session_state.reports_dict,
            st.session_state.deep_dive_memo_input,
            st.session_state.peer_comparison_df
        )
 
        st.success(f"🎉 {analysis['meta']['company_name']} のデータを【統合保存】しました！")
        st.rerun() 

