
import json
import re
import pandas as pd
import streamlit as st

from database.supabase_client import supabase


# =========================================================
# 銘柄スクリーニング用関数
# =========================================================

def screening_to_dict(value):
    """JSONBのdict/string両方に対応"""
    if isinstance(value, dict):
        return value

    if isinstance(value, str):
        try:
            result = json.loads(value)
            return result if isinstance(result, dict) else {}
        except Exception:
            return {}

    return {}


def screening_float(value):
    """数値変換。変換できない場合はNone"""
    try:
        if value is None:
            return None

        if isinstance(value, str):
            value = value.replace(",", "").replace("%", "").strip()

        if value == "":
            return None

        result = float(value)

        if pd.isna(result):
            return None

        return result

    except (ValueError, TypeError):
        return None


def screening_fetch_all(table_name):
    """
    Supabaseの取得件数上限に対応して全件取得する。
    1,000件ずつ取得する。
    """
    all_rows = []
    offset = 0
    page_size = 1000

    while True:
        response = (
            supabase
            .table(table_name)
            .select("*")
            .range(offset, offset + page_size - 1)
            .execute()
        )

        rows = response.data or []
        all_rows.extend(rows)

        if len(rows) < page_size:
            break

        offset += page_size

    return all_rows


def screening_normalize_ticker(value):
    """証券コードの.Tなどを除去"""
    return str(value or "").replace(".T", "").strip().upper()


def screening_extract_quarters(combined_data):
    """
    累計値から四半期単独の売上高・営業利益を算出する。

    1Q：1Q累計
    2Q：2Q累計 - 1Q累計
    3Q：3Q累計 - 2Q累計
    4Q：通期実績 - 3Q累計
    """

    cumulative = {}

    for key, values in combined_data.items():

        match = re.match(r"^(\d{4})_(1Q|2Q|3Q|4Q)$", str(key))

        if not match:
            continue

        year = int(match.group(1))
        quarter = int(match.group(2)[0])

        if not isinstance(values, dict):
            continue

        cumulative[(year, quarter)] = {
            "revenue": screening_float(values.get("revenue")),
            "operating_income": screening_float(
                values.get("operating_income")
            )
        }

    # 四半期単独値を作成
    standalone = {}

    for year, quarter in sorted(cumulative.keys()):

        current = cumulative[(year, quarter)]

        result = {}

        for metric in ["revenue", "operating_income"]:

            current_value = current.get(metric)

            if current_value is None:
                result[metric] = None
                continue

            if quarter == 1:
                # 1Qは累計値＝単独値
                result[metric] = current_value

            elif quarter in [2, 3]:
                previous = cumulative.get((year, quarter - 1), {})
                previous_value = previous.get(metric)

                if previous_value is None:
                    result[metric] = None
                else:
                    result[metric] = current_value - previous_value

            else:
                # 4Qは通期 - 3Q累計
                previous = cumulative.get((year, 3), {})
                previous_value = previous.get(metric)

                if previous_value is None:
                    result[metric] = None
                else:
                    result[metric] = current_value - previous_value

        standalone[(year, quarter)] = result

    return standalone


def screening_growth(current, previous):
    """成長率計算。前年・前四半期の値が0以下なら計算しない"""
    if current is None or previous is None:
        return None

    if previous <= 0:
        return None

    return (current / previous - 1) * 100


def screening_build_company(company, initial):
    """1銘柄分のスクリーニングデータを作成"""

    ticker = screening_normalize_ticker(company.get("ticker"))

    combined = screening_to_dict(
        initial.get("combined_data_json")
    )

    quarters = screening_extract_quarters(combined)

    if not quarters:
        return None

    # 最新決算期
    latest_period = max(quarters.keys())
    year, quarter = latest_period

    latest_data = quarters[latest_period]

    # 前四半期
    previous_period = (
        (year, quarter - 1)
        if quarter > 1
        else (year - 1, 4)
    )

    previous_data = quarters.get(previous_period, {})

    # 前年同期
    yoy_period = (year - 1, quarter)
    yoy_data = quarters.get(yoy_period, {})

    revenue = latest_data.get("revenue")
    operating_income = latest_data.get("operating_income")

    # QoQ
    revenue_qoq = screening_growth(
        revenue,
        previous_data.get("revenue")
    )

    operating_income_qoq = screening_growth(
        operating_income,
        previous_data.get("operating_income")
    )

    # YoY
    revenue_yoy = screening_growth(
        revenue,
        yoy_data.get("revenue")
    )

    operating_income_yoy = screening_growth(
        operating_income,
        yoy_data.get("operating_income")
    )

    # 最新四半期の営業利益率
    operating_margin = None

    if (
        revenue is not None
        and revenue > 0
        and operating_income is not None
    ):
        operating_margin = operating_income / revenue * 100

    # 財務情報
    financial = screening_to_dict(
        company.get("financial_meta_json")
    )

    current_price = screening_float(
        company.get("current_price")
    )

    per = screening_float(company.get("per"))
    pbr = screening_float(company.get("pbr"))

    # 発行済株式数・自己株式数
    shares_issued = screening_float(
        financial.get("shares_issued")
    )

    treasury_shares = screening_float(
        financial.get("treasury_shares")
    )

    if treasury_shares is None:
        treasury_shares = 0

    net_shares = None

    if shares_issued is not None:
        net_shares = shares_issued - treasury_shares

    # 時価総額（億円）
    market_cap = None

    if (
        current_price is not None
        and current_price > 0
        and net_shares is not None
        and net_shares > 0
    ):
        market_cap = current_price * net_shares / 100_000_000

    # ROE（予想）
    net_income_forecast = screening_float(
        financial.get("net_income_forecast")
    )

    net_assets = screening_float(
        financial.get("net_assets")
    )

    roe = None

    if (
        net_income_forecast is not None
        and net_assets is not None
        and net_assets > 0
    ):
        roe = net_income_forecast / net_assets * 100

    # 配当利回り（予想）
    dividend_forecast = screening_float(
        financial.get("dividend_forecast")
    )

    dividend_yield = None

    if (
        dividend_forecast is not None
        and current_price is not None
        and current_price > 0
    ):
        dividend_yield = (
            dividend_forecast / current_price * 100
        )

    return {
        "証券コード": ticker,
        "企業名": company.get("company_name") or "",
        "最新決算期": f"{year}年{quarter}Q",

        "売上高QoQ(%)": revenue_qoq,
        "売上高YoY(%)": revenue_yoy,

        "営業利益QoQ(%)": operating_income_qoq,
        "営業利益YoY(%)": operating_income_yoy,

        "営業利益率(%)": operating_margin,
        "ROE(予想)(%)": roe,

        "PER": per,
        "PBR": pbr,
        "配当利回り(%)": dividend_yield,
        "時価総額(億円)": market_cap,

        "投資メモ": company.get("investment_memo") or "",
        "保存日": company.get("saved_date") or ""
    }


def screening_filter_range(df, column, min_value, max_value):
    """
    指定された範囲で絞り込む。
    条件指定がある場合、欠損値は対象外とする。
    """

    if min_value is None and max_value is None:
        return df

    values = pd.to_numeric(df[column], errors="coerce")

    mask = values.notna()

    if min_value is not None:
        mask &= values >= min_value

    if max_value is not None:
        mask &= values <= max_value

    return df[mask].copy()


def screening_range_input(label, key):
    """下限・上限入力欄"""

    col1, col2 = st.columns(2)

    with col1:
        min_value = st.number_input(
            f"{label} 下限",
            value=None,
            placeholder="指定なし",
            key=f"{key}_min"
        )

    with col2:
        max_value = st.number_input(
            f"{label} 上限",
            value=None,
            placeholder="指定なし",
            key=f"{key}_max"
        )

    return min_value, max_value









# =========================================================
# 【1-7】銘柄スクリーニング
# =========================================================

st.divider()
st.subheader("🔎 銘柄スクリーニング")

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
