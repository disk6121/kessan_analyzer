import io
import re
import os
import requests
import streamlit as st
import pandas as pd
import json


from services.analysis_loader import restore_analysis_to_session
from services.analysis_loader import restore_saved_user_data_to_session
from services.analysis_loader import load_saved_reports_to_session
from services.analysis_manager import manage_analysis

import re
import time
import requests
import streamlit as st

from datetime import datetime
from urllib.parse import quote_plus, urlparse
from bs4 import BeautifulSoup
from pypdf import PdfReader
from io import BytesIO
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urljoin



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



def download_pdf_from_url(url):

    try:
        parsed = urlparse(url.strip())

        if parsed.scheme not in ("http", "https"):
            st.error("URLは https:// または http:// から始まる必要があります。")
            return None

        if not parsed.netloc:
            st.error("正しいURLを入力してください。")
            return None

        response = requests.get(
            url.strip(),
            headers={
                "User-Agent": "Mozilla/5.0"
            },
            timeout=30,
            allow_redirects=True
        )

        response.raise_for_status()

        pdf_data = response.content

        # ファイルサイズ確認（50MBまで）
        if len(pdf_data) > 50 * 1024 * 1024:
            st.error("PDFのサイズが50MBを超えています。")
            return None

        # PDF形式か確認
        if not pdf_data.startswith(b"%PDF"):
            st.error(
                "指定されたURLからPDFを取得できませんでした。"
                "PDFファイルへの直接リンクを入力してください。"
            )
            return None

        filename = urlparse(response.url).path.split("/")[-1]

        if not filename.lower().endswith(".pdf"):
            filename = "web_kessan.pdf"

        return WebPDFFile(
            name=filename,
            data=pdf_data
        )

    except requests.exceptions.Timeout:
        st.error("PDFの取得がタイムアウトしました。")
        return None

    except requests.exceptions.RequestException as e:
        st.error(f"PDFの取得に失敗しました: {e}")
        return None

    except Exception as e:
        st.error(f"予期しないエラーが発生しました: {e}")
        return None


# ==========================================================
# Google検索から決算短信PDFを探す画面
# ==========================================================

def render_web_kessan_search(ticker, company_name, api_key):

    ticker = str(ticker).strip()
    company_name = str(company_name or "").strip()

    if not ticker:
        return

    if not company_name:
        company_name = ticker

    st.divider()
    st.subheader("🌐 最新の決算短信をWebから取得")

    st.write(
        "Googleで企業の最新決算短信を検索し、"
        "PDFのURLを入力して分析できます。"
    )

    # ------------------------------------------
    # ① Google検索画面を別タブで開く
    # ------------------------------------------

    search_query = (
        f"{ticker} {company_name} 最新 決算短信"
    )

    search_url = (
        "https://www.google.com/search?q="
        + quote_plus(search_query)
    )

    st.link_button(
        "🔍 Googleで最新決算短信を検索",
        search_url,
        width="stretch"
    )


    # ------------------------------------------
    # ② PDFのURLを入力
    # ------------------------------------------

    pdf_url = st.text_input(
        "決算短信PDFのURLを貼り付けてください",
        key=f"web_pdf_url_{ticker}",
        placeholder="https://www.example.co.jp/ir/financial_results.pdf"
    )

    # ------------------------------------------
    # ③ PDFを取得して分析
    # ------------------------------------------

    if st.button(
        "📊 この決算短信を取得して分析する",
        type="primary",
        width="stretch",
        key=f"web_pdf_analyze_{ticker}"
    ):

        if not pdf_url.strip():
            st.warning("PDFのURLを入力してください。")
            return

        if not api_key:
            st.error("Gemini API Keyが設定されていません。")
            return

        with st.spinner("決算短信PDFを取得しています..."):

            pdf_file = download_pdf_from_url(pdf_url)

        if pdf_file is None:
            return

        with st.spinner("決算短信を分析しています..."):

            try:
                # 既存の分析処理を利用
                analysis = manage_analysis(
                    [pdf_file],
                    api_key
                )

                # Webから取得した分析であることを記録
                analysis["source"] = "web"

                # 取得元情報を保存
                analysis["web_source"] = {
                    "url": pdf_url.strip(),
                    "retrieved_at": datetime.now().isoformat()
                }

                st.session_state.current_analysis = analysis

                result_ticker = analysis["meta"]["ticker"]

                # 既存の保存済みレポート等を復元
                load_saved_reports_to_session(result_ticker)

                restore_saved_user_data_to_session(result_ticker)

                st.success("決算短信の分析が完了しました。")

                st.rerun()

            except Exception as e:
                st.error(f"分析中にエラーが発生しました: {e}")
