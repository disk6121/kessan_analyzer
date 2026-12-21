import os
import streamlit as st
import pandas as pd
import json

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
from views.analysis_view import render_analysis_visuals

import re
import time
import requests
import streamlit as st

from bs4 import BeautifulSoup
from pypdf import PdfReader
from io import BytesIO
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urljoin

# =========================================================
# api取得
# =========================================================
api_key = os.environ.get("GEMINI_API_KEY")
if not api_key:
    api_key = st.sidebar.text_input("Gemini API Keyを入力してください", type="password")


# =========================================================
# Web取得設定
# =========================================================

TDNET_BASE_URL = "https://www.release.tdnet.info/inbs/"
TDNET_LIST_URL = "https://www.release.tdnet.info/inbs/I_list_001_{date}.html"

TDNET_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

MAX_PDF_SIZE = 30 * 1024 * 1024


# =========================================================
# 証券コードの正規化
# =========================================================

def normalize_tdnet_code(code):

    code = str(code).strip().upper()

    # TDnetでは4桁コードの末尾に0が付く形式がある
    if len(code) == 5 and code.endswith("0"):
        code = code[:4]

    return code


# =========================================================
# TDnet公開ページから決算短信を検索
# =========================================================

def search_latest_kessan(ticker, days=31):

    ticker = normalize_tdnet_code(ticker)

    session = requests.Session()
    session.headers.update(TDNET_HEADERS)

    results = []

    today = datetime.now(
        ZoneInfo("Asia/Tokyo")
    ).date()

    for day_offset in range(days):

        target_date = today - timedelta(days=day_offset)
        date_str = target_date.strftime("%Y%m%d")

        page_url = TDNET_LIST_URL.format(date=date_str)

        # 同じ日の2ページ目以降も取得
        page_count = 0

        while page_url and page_count < 10:

            page_count += 1

            try:
                response = session.get(
                    page_url,
                    timeout=15
                )

                if response.status_code != 200:
                    break

                response.encoding = response.apparent_encoding

                soup = BeautifulSoup(
                    response.text,
                    "html.parser"
                )

                # 開示一覧の行を取得
                for tr in soup.find_all("tr"):

                    cells = tr.find_all("td")

                    if len(cells) < 4:
                        continue

                    row_text = tr.get_text(
                        " ",
                        strip=True
                    )

                    # 証券コードを確認
                    row_code = normalize_tdnet_code(
                        cells[1].get_text(strip=True)
                    )

                    if row_code != ticker:
                        continue

                    # 表題を取得
                    title = cells[3].get_text(
                        " ",
                        strip=True
                    )

                    # 決算短信以外は除外
                    if "決算短信" not in title:
                        continue

                    # PDFリンクを取得
                    pdf_link = None

                    for a in cells[3].find_all("a", href=True):

                        href = a["href"]

                        if ".pdf" in href.lower():
                            pdf_link = urljoin(
                                page_url,
                                href
                            )
                            break

                    if not pdf_link:
                        continue

                    company_name = cells[2].get_text(
                        " ",
                        strip=True
                    )

                    time_text = cells[0].get_text(
                        " ",
                        strip=True
                    )

                    results.append({
                        "date": target_date.strftime("%Y-%m-%d"),
                        "time": time_text,
                        "ticker": ticker,
                        "company_name": company_name,
                        "title": title,
                        "pdf_url": pdf_link,
                        "source_url": page_url,
                        "is_correction": (
                            "訂正" in title
                            or "修正" in title
                        )
                    })

                # 次ページのリンクを取得
                next_url = None

                for a in soup.find_all("a", href=True):

                    link_text = a.get_text(
                        " ",
                        strip=True
                    )

                    if "次へ" in link_text:

                        next_url = urljoin(
                            page_url,
                            a["href"]
                        )
                        break

                page_url = next_url

                # TDnetへの連続アクセスを抑制
                time.sleep(0.15)

            except requests.RequestException:
                break

    # 日付・時刻の新しい順
    results.sort(
        key=lambda x: (
            x["date"],
            x["time"]
        ),
        reverse=True
    )

    return results


# =========================================================
# PDFをダウンロード
# =========================================================

def download_kessan_pdf(pdf_url):

    response = requests.get(
        pdf_url,
        headers=TDNET_HEADERS,
        timeout=30,
        stream=True
    )

    response.raise_for_status()

    content = bytearray()

    for chunk in response.iter_content(
        chunk_size=1024 * 1024
    ):

        if not chunk:
            continue

        content.extend(chunk)

        if len(content) > MAX_PDF_SIZE:
            raise ValueError(
                "PDFサイズが30MBを超えています。"
            )

    pdf_bytes = bytes(content)

    # PDFファイルか確認
    if not pdf_bytes.startswith(b"%PDF"):
        raise ValueError(
            "取得したファイルがPDFではありません。"
        )

    return pdf_bytes


# =========================================================
# PDFの内容を確認
# =========================================================

def validate_kessan_pdf(pdf_bytes, expected_ticker):

    try:

        reader = PdfReader(
            BytesIO(pdf_bytes)
        )

        if reader.is_encrypted:
            raise ValueError(
                "暗号化されたPDFは解析できません。"
            )

        if len(reader.pages) == 0:
            raise ValueError(
                "PDFにページがありません。"
            )

        # 最初の2ページからテキストを取得
        first_text = ""

        for page in reader.pages[:2]:

            first_text += (
                page.extract_text() or ""
            )

        if not first_text.strip():
            raise ValueError(
                "PDFから文字情報を取得できません。"
            )

        # PDF内の証券コードを確認
        code_matches = re.findall(
            r"コード番号\s*[:：]?\s*([0-9A-Z]{4,5})",
            first_text
        )

        normalized_codes = [
            normalize_tdnet_code(x)
            for x in code_matches
        ]

        expected_ticker = normalize_tdnet_code(
            expected_ticker
        )

        if expected_ticker not in normalized_codes:

            raise ValueError(
                "PDF内の証券コードが検索対象と一致しません。"
                f" 対象：{expected_ticker}"
                f" PDF内：{normalized_codes}"
            )

        # 決算短信であることを確認
        if "決算短信" not in first_text:

            raise ValueError(
                "PDF内に「決算短信」の記載がありません。"
            )

        return {
            "valid": True,
            "text": first_text,
            "page_count": len(reader.pages)
        }

    except ValueError:
        raise

    except Exception as e:

        raise ValueError(
            f"PDFの検証に失敗しました: {e}"
        )


# =========================================================
# Streamlit UploadedFile互換アダプター
# =========================================================

class WebPDFFile:

    def __init__(self, name, pdf_bytes):

        self.name = name
        self._buffer = BytesIO(pdf_bytes)

    def getbuffer(self):

        return self._buffer.getbuffer()

    def getvalue(self):

        return self._buffer.getvalue()

    def read(self, *args):

        return self._buffer.read(*args)

    def seek(self, *args):

        return self._buffer.seek(*args)


# =========================================================
# 検索結果を画面に表示
# =========================================================

def render_web_kessan_search(ticker):

    st.divider()

    st.write("#### 🌐 最新の決算短信をWebから取得")

    if st.button(
        "🔍 TDnetから決算短信を検索する",
        key=f"web_search_{ticker}",
        width="stretch"
    ):

        with st.spinner(
            "TDnetの公開情報を検索しています..."
        ):

            try:

                results = search_latest_kessan(
                    ticker,
                    days=31
                )

                st.session_state.web_kessan_results = results
                st.session_state.web_kessan_ticker = ticker
                st.session_state.web_kessan_selected = None
                st.session_state.web_kessan_pdf = None

            except Exception as e:

                st.error(
                    f"検索に失敗しました: {e}"
                )

    results = st.session_state.get(
        "web_kessan_results"
    )

    if results is None:
        return
    if len(results) == 0:
        st.warning(
            "過去31日間に該当する決算短信は見つかりませんでした。"
            "企業IRサイトまたは手動PDF添付をご利用ください。"
        )
        return

    if st.session_state.get(
        "web_kessan_ticker"
    ) != ticker:
        return

    if len(results) == 0:

        st.warning(
            "過去31日間に該当する決算短信は見つかりませんでした。"
            "企業IRサイトまたは手動PDF添付をご利用ください。"
        )

        return

    st.success(
        f"{len(results)}件の決算短信候補が見つかりました。"
    )

    options = []

    for i, item in enumerate(results):

        correction_label = (
            "【訂正・修正】"
            if item["is_correction"]
            else ""
        )

        label = (
            f'{item["date"]} {item["time"]} '
            f'{correction_label}'
            f'{item["title"]}'
        )

        options.append(label)

    selected_index = st.selectbox(
        "分析する決算短信を選択してください",
        options=range(len(options)),
        format_func=lambda x: options[x],
        key=f"web_kessan_select_{ticker}"
    )

    selected = results[selected_index]

    st.write("**選択した資料の情報**")

    st.write(f'会社名：{selected["company_name"]}')
    st.write(f'証券コード：{selected["ticker"]}')
    st.write(f'公表日：{selected["date"]}')
    st.write(f'資料名：{selected["title"]}')

    if selected["is_correction"]:

        st.warning(
            "訂正・修正を含む資料です。"
            "訂正前の資料と取り違えないよう確認してください。"
        )

    st.markdown(
        f'[TDnetのPDFを開く]({selected["pdf_url"]})'
    )

    if st.button(
        "📥 選択したPDFを取得・確認する",
        key=f"web_download_{ticker}",
        width="stretch"
    ):

        with st.spinner(
            "PDFをダウンロードして内容を確認しています..."
        ):

            try:

                pdf_bytes = download_kessan_pdf(
                    selected["pdf_url"]
                )

                validation = validate_kessan_pdf(
                    pdf_bytes,
                    ticker
                )

                st.session_state.web_kessan_pdf = {
                    "bytes": pdf_bytes,
                    "selected": selected,
                    "validation": validation
                }

                st.success(
                    "PDFの取得と証券コードの確認が完了しました。"
                )

            except Exception as e:

                st.session_state.web_kessan_pdf = None

                st.error(
                    f"PDFの取得・確認に失敗しました: {e}"
                )

    # PDF取得後の解析ボタン
    pdf_data = st.session_state.get(
        "web_kessan_pdf"
    )

    if not pdf_data:
        return

    if pdf_data["selected"]["pdf_url"] != selected["pdf_url"]:
        return

    st.info(
        f'PDFページ数：{pdf_data["validation"]["page_count"]}ページ'
    )

    st.caption(
        "PDF内の証券コードと決算短信の記載を確認しました。"
    )

    # 同一決算期の上書き確認は解析後に行う
    if st.button(
        "🤖 この決算短信をGeminiで分析する",
        type="primary",
        key=f"web_analyze_{ticker}",
        width="stretch"
    ):

        analyze_web_kessan(
            ticker,
            api_key
        )


# =========================================================
# Web取得PDFを既存解析処理に渡す
# =========================================================

def analyze_web_kessan(ticker, api_key):

    if not api_key:
        st.error(
            "Gemini API Keyが設定されていません。"
        )
        return

    pdf_data = st.session_state.get(
        "web_kessan_pdf"
    )
    if not pdf_data:
        st.error("PDFが取得されていません。")
        return
    
    selected = pdf_data["selected"]

    pdf_file = WebPDFFile(
        name=f'{ticker}_{selected["date"]}_決算短信.pdf',
        pdf_bytes=pdf_data["bytes"]
    )

    try:

        with st.spinner(
            "Geminiで決算短信を分析しています..."
        ):

            # 既存の分析処理を利用
            analysis = manage_analysis(
                [pdf_file],
                api_key
            )

            if not analysis:
                raise ValueError(
                    "分析結果を取得できませんでした。"
                )

            # Web取得情報を付加
            analysis["source"] = "web"

            analysis["source_metadata"] = {
                "source_type": "TDnet",
                "source_url": selected["pdf_url"],
                "listing_url": selected["source_url"],
                "published_date": selected["date"],
                "published_time": selected["time"],
                "document_title": selected["title"],
                "is_correction": selected["is_correction"],
                "retrieved_at": datetime.now(
                    ZoneInfo("Asia/Tokyo")
                ).isoformat()
            }

            # 検索対象と解析結果の証券コードを照合
            analyzed_ticker = normalize_tdnet_code(
                analysis["meta"].get("ticker", "")
            )

            if analyzed_ticker != normalize_tdnet_code(ticker):

                raise ValueError(
                    "解析結果の証券コードが検索対象と一致しません。"
                    f" 検索対象：{ticker}"
                    f" 解析結果：{analyzed_ticker}"
                )

            # Web取得情報をセッションに保存
            st.session_state.current_analysis = analysis

            st.session_state.web_analysis_pending = True

            st.session_state.web_analysis_metadata = (
                analysis["source_metadata"]
            )

            st.success(
                "決算短信の分析が完了しました。"
            )

            st.rerun()

    except Exception as e:

        st.error(
            f"Web取得PDFの分析に失敗しました: {e}"
        )

        st.info(
            "必要に応じて、従来のPDF添付機能をご利用ください。"
        )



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
            value=50,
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

    
# 【1-7】過去の分析結果詳細の呼び出し
    st.write("#### 📂 過去の分析結果を呼び出す")
    if "selected_ticker" in st.session_state:
        ticker = st.session_state.pop("selected_ticker")
        st.session_state.input_ticker = ticker
        analysis = prepare_analysis_for_view(ticker)
        if analysis is not None:
            restore_analysis_to_session(ticker, analysis)
            st.session_state.current_analysis = analysis
    input_ticker = st.text_input(
        "企業の証券コード（4桁）",
        key="input_ticker",
        max_chars=4,
        placeholder="例: 7203"
    ).strip()


    if input_ticker:
        loaded = prepare_analysis_for_view(input_ticker)
        if loaded:
            restore_analysis_to_session(input_ticker, loaded)
            st.info(
                f"📁 データベースから過去データをロードしました。"
                f"対象企業: {loaded['meta']['company_name']} "
                f"({loaded['meta']['ticker']}.T)"
            )

            # Webから最新決算短信を検索
            render_web_kessan_search(input_ticker)

            # 従来の分析画面
            render_analysis_visuals(
                st.session_state.current_analysis["meta"],
                st.session_state.current_analysis["combined"],
                st.session_state.current_analysis["seg"]
            )

        else:
            st.error(
               "該当する企業の保存データが見つかりませんでした。"
            )


# ---------------------------------------------------------
# 【構成２】分析エリア（新規解析）
# ---------------------------------------------------------

# 【2-1】新規の決算短信分析
    if not input_ticker:

        st.divider()
        st.subheader("📥 新しい決算短信PDFを解析する")
        uploaded_files = st.file_uploader("決算短信のPDFファイルを選択（複数可）", type=["pdf"], accept_multiple_files=True, key="new_uploader")

        if uploaded_files:
            if st.button("すべての決算をまとめて徹底分析", type="primary", key="analyze_btn"):

                analysis = manage_analysis(uploaded_files,api_key)

                ticker = analysis["meta"]["ticker"]
                
                st.session_state.current_analysis = analysis

                load_saved_reports_to_session(ticker)
                
                restore_saved_user_data_to_session(ticker)

if st.session_state.get("current_analysis"):
    analysis = st.session_state.current_analysis
 
    if "reports_dict" not in st.session_state:
        st.session_state.reports_dict = {}


    if analysis.get("source") in ("pdf", "web"):
        render_analysis_visuals(analysis["meta"], analysis["combined"], analysis["seg"])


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

