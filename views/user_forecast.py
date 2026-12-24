import streamlit as st
import pandas as pd
import re
import json
import math

from services.forecast_service import update_user_forecast


def to_number(value):
    """数値変換。欠損・不正値はNone。"""
    try:
        if value is None:
            return None

        result = float(value)

        if not math.isfinite(result):
            return None

        return result

    except (TypeError, ValueError):
        return None


def parse_json_dict(value):
    """JSON文字列またはdictをdictに変換。"""
    if isinstance(value, dict):
        return value

    if isinstance(value, str):
        try:
            result = json.loads(value)
            return result if isinstance(result, dict) else {}
        except (ValueError, TypeError):
            return {}

    return {}


def get_period_info(period_str):
    """決算期から年度・四半期を取得。"""
    match = re.search(
        r"(\d+)年.*?(\d+)Q",
        str(period_str)
    )

    if not match:
        return None, None

    return int(match.group(1)), int(match.group(2))


def calculate_ordinary_from_forecast(
    operating_income,
    stock_meta
):
    """
    会社予想の営業利益と経常利益の差額を反映。

    経常利益 = 営業利益
             - (会社予想営業利益 - 会社予想経常利益)

    予想データが不足する場合は営業利益を採用。
    """

    if operating_income is None:
        return None

    annual_perf = parse_json_dict(
        stock_meta.get("annual_performance")
    )

    forecast = get_latest_forecast(annual_perf)

    forecast_operating = to_number(
        forecast.get("operating_income")
    )

    forecast_ordinary = to_number(
        forecast.get("ordinary_income")
    )

    if (
        forecast_operating is not None
        and forecast_ordinary is not None
    ):
        return (
            operating_income
            - (forecast_operating - forecast_ordinary)
        )

    return operating_income


def calculate_ttm(combined_data, period_str):
    """
    直近1年実績を計算する。

    1Q～3Q：
    当期累計 - 前年同期累計 + 前期通期実績

    4Q：
    当期4Q累計実績をそのまま使用。
    """

    result = {
        "revenue": None,
        "operating_income": None,
        "ordinary_income": None,
        "net_income": None
    }

    if not isinstance(combined_data, dict):
        return result

    fiscal_year, quarter = get_period_info(period_str)

    if fiscal_year is None or quarter is None:
        return result

    current_key = f"{fiscal_year}_{quarter}Q"

    current_data = combined_data.get(current_key, {})

    if not isinstance(current_data, dict):
        return result

    metrics = [
        "revenue",
        "operating_income",
        "ordinary_income",
        "net_income"
    ]

    # 4Qは累計値をそのまま使用
    if quarter == 4:

        for metric in metrics:
            result[metric] = to_number(
                current_data.get(metric)
            )

        return result

    # 1Q～3QのTTM計算
    prior_key = f"{fiscal_year - 1}_{quarter}Q"
    previous_full_year_key = f"{fiscal_year - 1}_4Q"

    prior_data = combined_data.get(prior_key, {})
    previous_full_year_data = combined_data.get(
        previous_full_year_key,
        {}
    )

    if not isinstance(prior_data, dict):
        return result

    if not isinstance(previous_full_year_data, dict):
        return result

    for metric in metrics:

        current_value = to_number(
            current_data.get(metric)
        )

        prior_value = to_number(
            prior_data.get(metric)
        )

        previous_full_year_value = to_number(
            previous_full_year_data.get(metric)
        )

        if (
            current_value is None
            or prior_value is None
            or previous_full_year_value is None
        ):
            continue

        result[metric] = (
            current_value
            - prior_value
            + previous_full_year_value
        )

    return result


def calculate_latest_quarter_annualized(
    combined_data,
    period_str,
    stock_meta
):
    """
    直近四半期単独の数値を年換算する。

    売上高・営業利益：四半期単独値 × 4

    経常利益：年換算営業利益に会社予想の差額を反映。

    純利益：既存の推計式を使用。
    """

    result = {
        "revenue": None,
        "gross_profit": None,
        "operating_income": None,
        "ordinary_income": None,
        "net_income": None
    }

    if not isinstance(combined_data, dict):
        return result

    fiscal_year, quarter = get_period_info(period_str)

    if fiscal_year is None or quarter is None:
        return result

    current_key = f"{fiscal_year}_{quarter}Q"

    current_data = combined_data.get(current_key, {})

    if not isinstance(current_data, dict):
        return result

    # 四半期単独値を取得
    current_revenue = to_number(
        current_data.get("revenue")
    )

    current_operating = to_number(
        current_data.get("operating_income")
    )

    if quarter == 1:
        # 1Qは累計値がそのまま単独値
        quarter_revenue = current_revenue
        quarter_operating = current_operating

    else:
        # 2Q～4Qは前四半期累計を差し引く
        previous_key = f"{fiscal_year}_{quarter - 1}Q"

        previous_data = combined_data.get(
            previous_key,
            {}
        )

        if not isinstance(previous_data, dict):
            previous_data = {}

        previous_revenue = to_number(
            previous_data.get("revenue")
        )

        previous_operating = to_number(
            previous_data.get("operating_income")
        )

        quarter_revenue = (
            current_revenue - previous_revenue
            if current_revenue is not None
            and previous_revenue is not None
            else None
        )

        quarter_operating = (
            current_operating - previous_operating
            if current_operating is not None
            and previous_operating is not None
            else None
        )

    # 売上高・営業利益を4倍
    if quarter_revenue is not None:
        result["revenue"] = quarter_revenue * 4

    if quarter_operating is not None:
        result["operating_income"] = (
            quarter_operating * 4
        )

    # 経常利益は会社予想の差額を反映
    result["ordinary_income"] = (
        calculate_ordinary_from_forecast(
            result["operating_income"],
            stock_meta
        )
    )

    # 純利益
    if result["ordinary_income"] is not None:

        dilution_ratio = calculate_dilution_ratio(
            stock_meta
        )

        parent_ratio = calculate_parent_ratio(
            stock_meta
        )

        result["net_income"] = (
            result["ordinary_income"]
            * 0.7
            * dilution_ratio
            * parent_ratio
        )

    return result


def get_latest_forecast(annual_perf):
    """
    ANNUAL_PERF_JSONから最新の今期予想を取得する。
    """

    history = annual_perf.get("history", {})

    if not isinstance(history, dict):
        return {}

    forecasts = []

    for key, data in history.items():

        if not isinstance(data, dict):
            continue

        if data.get("type") != "forecast":
            continue

        year = data.get("fiscal_year")

        if year is None:
            try:
                year = int(key)
            except (TypeError, ValueError):
                year = 0

        forecasts.append((int(year), data))

    if not forecasts:
        return {}

    forecasts.sort(
        key=lambda x: x[0],
        reverse=True
    )

    return forecasts[0][1]


def calculate_dilution_ratio(stock_meta):
    """
    希薄化率 = 希薄化後EPS / 基本EPS

    データがない場合は1.0とする。
    """

    eps_basic = to_number(
        stock_meta.get("eps_basic")
    )

    eps_diluted = to_number(
        stock_meta.get("eps_diluted")
    )

    if (
        eps_basic is None
        or eps_diluted is None
        or eps_basic == 0
        or eps_diluted == 0
    ):
        return 1.0

    return eps_diluted / eps_basic


def calculate_parent_ratio(stock_meta):
    """
    支配株主持分率 =
    (純資産 - 非支配株主持分) / 純資産

    データがない場合は1.0とする。
    """

    net_assets = to_number(
        stock_meta.get("net_assets")
    )

    non_controlling = to_number(
        stock_meta.get("non_controlling_interests")
    )

    if net_assets is None or net_assets <= 0:
        return 1.0

    if non_controlling is None:
        non_controlling = 0

    return (
        net_assets - non_controlling
    ) / net_assets

def calculate_eps(net_income, stock_meta):
    """
    EPS = 純利益（百万円）× 1,000,000
          /（発行済株式数 - 自己株式数）
    """

    net_income = to_number(net_income)

    shares_issued = to_number(
        stock_meta.get("shares_issued")
    )

    treasury_shares = to_number(
        stock_meta.get("treasury_shares")
    )

    if (
        net_income is None
        or shares_issued is None
        or shares_issued <= 0
    ):
        return None

    if treasury_shares is None:
        treasury_shares = 0

    outstanding_shares = (
        shares_issued - treasury_shares
    )

    if outstanding_shares <= 0:
        return None

    return (
        net_income * 1_000_000
        / outstanding_shares
    )


def calculate_auto_forecast(
    stock_meta,
    combined_data,
    ttm
):
    """
    独自予想1期目の自動計算。
    """

    annual_perf = parse_json_dict(
        stock_meta.get("annual_performance")
    )

    forecast = get_latest_forecast(annual_perf)

    if not forecast:
        return None, "今期予想データが見つかりません。"

    period_str = str(
        stock_meta.get("analyzed_period", "")
    )

    _, quarter = get_period_info(period_str)

    if quarter is None:
        return None, "決算期を判定できません。"

    dilution_ratio = calculate_dilution_ratio(
        stock_meta
    )

    parent_ratio = calculate_parent_ratio(
        stock_meta
    )

    forecast_revenue = to_number(
        forecast.get("revenue")
    )

    forecast_operating = to_number(
        forecast.get("operating_income")
    )

    forecast_ordinary = to_number(
        forecast.get("ordinary_income")
    )

    # 4Qの場合は今期会社予想を採用
    if quarter == 4:

        revenue = forecast_revenue

        operating_income = forecast_operating

        ordinary_income = (
            forecast_ordinary
            if forecast_ordinary is not None
            else forecast_operating
        )

    # 1Q～3Qの場合は直近1年実績を採用
    else:

        revenue = to_number(
            ttm.get("revenue")
        )

        operating_income = to_number(
            ttm.get("operating_income")
        )

        if operating_income is None:
            return None, "直近1年実績の営業利益を計算できません。"

        # calculate_ttmで実績が取得できていれば使用
        ordinary_income = to_number(
            ttm.get("ordinary_income")
        )

        # 実績がなければ会社予想の差額を反映
        if ordinary_income is None:

            ordinary_income = (
                calculate_ordinary_from_forecast(
                    operating_income,
                    stock_meta
                )
            )

    if ordinary_income is None:
        return None, "経常利益を計算できません。"

    # 純利益
    net_income = (
        ordinary_income
        * 0.7
        * dilution_ratio
        * parent_ratio
    )

    result = {
        "revenue": revenue,
        "gross_profit": None,
        "operating_income": operating_income,
        "ordinary_income": ordinary_income,
        "net_income": net_income
    }

    return result, None


def render_user_forecast(stock_meta, combined_data=None):

    ticker = stock_meta["ticker"]

    user_fc = stock_meta.get("user_forecast", {})

    st.write("#### ✏️ 独自予想")

    if not isinstance(user_fc, dict):
        user_fc = {}

    year1 = user_fc.get("year1", {})
    year2 = user_fc.get("year2", {})

    if not isinstance(year1, dict):
        year1 = {}

    if not isinstance(year2, dict):
        year2 = {}

    period_str = stock_meta.get("analyzed_period", "")

    combined_data = (
        combined_data
        if isinstance(combined_data, dict)
        else {}
    )

    # --------------------------------
    # 直近1年実績
    # --------------------------------

    ttm = calculate_ttm(
        combined_data,
        period_str
    )

    _, quarter = get_period_info(period_str)

    is_ttm_display = quarter is not None

    # 経常利益が実績データにない場合は会社予想差額を反映
    if (
        ttm["ordinary_income"] is None
        and ttm["operating_income"] is not None
    ):
        ttm["ordinary_income"] = (
            calculate_ordinary_from_forecast(
                ttm["operating_income"],
                stock_meta
            )
        )

    # 4Qの場合、純利益は既存の推計式
    # 1Q～3Qは実績TTMを優先し、取得できなければ推計
    if quarter == 4 or ttm["net_income"] is None:

        if ttm["ordinary_income"] is not None:

            ttm["net_income"] = (
                ttm["ordinary_income"]
                * 0.7
                * calculate_dilution_ratio(stock_meta)
                * calculate_parent_ratio(stock_meta)
            )

    # --------------------------------
    # 直近四半期×4
    # --------------------------------

    annualized = calculate_latest_quarter_annualized(
        combined_data,
        period_str,
        stock_meta
    )

    def format_value(value):
        if value is None:
            return "-"
        return f"{value:,.0f}"

    # --------------------------------
    # 表示データ作成
    # --------------------------------

    rows = [
        {
            "項目": "売上高",
            "直近1年実績": format_value(ttm["revenue"]),
            "直近四半期×4": format_value(annualized["revenue"]),
            "独自予想(1期目)": year1.get("revenue"),
            "独自予想(2期目)": year2.get("revenue")
        },
        {
            "項目": "売上総利益",
            "直近1年実績": "-",
            "直近四半期×4": "-",
            "独自予想(1期目)": year1.get("gross_profit"),
            "独自予想(2期目)": year2.get("gross_profit")
        },
        {
            "項目": "営業利益",
            "直近1年実績": format_value(ttm["operating_income"]),
            "直近四半期×4": format_value(annualized["operating_income"]),
            "独自予想(1期目)": year1.get("operating_income"),
            "独自予想(2期目)": year2.get("operating_income")
        },
        {
            "項目": "経常利益",
            "直近1年実績": format_value(ttm["ordinary_income"]),
            "直近四半期×4": format_value(annualized["ordinary_income"]),
            "独自予想(1期目)": year1.get("ordinary_income"),
            "独自予想(2期目)": year2.get("ordinary_income")
        },
        {
            "項目": "純利益",
            "直近1年実績": format_value(ttm["net_income"]),
            "直近四半期×4": format_value(annualized["net_income"]),
            "独自予想(1期目)": year1.get("net_income"),
            "独自予想(2期目)": year2.get("net_income")
        },
        {
            "項目": "EPS（円）",
            "直近1年実績": format_value(
                calculate_eps(
                    ttm["net_income"],
                    stock_meta
                )
            ),
            "直近四半期×4": format_value(
                calculate_eps(
                    annualized["net_income"],
                    stock_meta
                )
            ),
            "独自予想(1期目)": "-",
            "独自予想(2期目)": "-"
        }
    ]

    forecast_df = pd.DataFrame(rows)

    # --------------------------------
    # 過去の自動計算結果を反映
    # --------------------------------

    # 独自予想列
    forecast_columns = [
        "独自予想(1期目)",
        "独自予想(2期目)"
    ]

    # 自動計算結果の復元
    auto_result_key = f"auto_forecast_result_{ticker}"

    if auto_result_key in st.session_state:

        saved_auto_df = st.session_state[auto_result_key]

        # 実績列は最新データから毎回再計算する
        # 自動計算結果からは独自予想列だけ引き継ぐ
        if isinstance(saved_auto_df, pd.DataFrame):

            for col in forecast_columns:

                if (
                    col in saved_auto_df.columns
                    and col in forecast_df.columns
                ):

                    # 代入前に数値型へ統一
                    forecast_df[col] = pd.to_numeric(
                        forecast_df[col],
                        errors="coerce"
                    )

                    for index in forecast_df.index:

                        if index in saved_auto_df.index:

                            value = pd.to_numeric(
                                saved_auto_df.loc[index, col],
                                errors="coerce"
                            )

                            forecast_df.loc[index, col] = value

    # 編集可能な数値型に統一
    for col in forecast_columns:

        if col in forecast_df.columns:

            forecast_df[col] = pd.to_numeric(
                forecast_df[col],
                errors="coerce"
            ).astype("float64")
    # --------------------------------
    # 1期目自動計算ボタン
    # --------------------------------

    editor_key = f"user_forecast_editor_{ticker}"

    if st.button(
        "🧮 1期目を自動計算",
        key=f"auto_forecast_{ticker}",
        width="stretch"
    ):

        auto_result, error = calculate_auto_forecast(
            stock_meta,
            combined_data,
            ttm
        )

        if error:
            st.error(error)

        else:

            forecast_df.loc[
                forecast_df["項目"] == "売上高",
                "独自予想(1期目)"
            ] = auto_result["revenue"]

            forecast_df.loc[
                forecast_df["項目"] == "売上総利益",
                "独自予想(1期目)"
            ] = None

            forecast_df.loc[
                forecast_df["項目"] == "営業利益",
                "独自予想(1期目)"
            ] = auto_result["operating_income"]

            forecast_df.loc[
                forecast_df["項目"] == "経常利益",
                "独自予想(1期目)"
            ] = auto_result["ordinary_income"]

            forecast_df.loc[
                forecast_df["項目"] == "純利益",
                "独自予想(1期目)"
            ] = auto_result["net_income"]

            st.session_state[
                auto_result_key
            ] = forecast_df.copy()

            st.success("1期目の自動計算が完了しました。")

    # --------------------------------
    # 独自予想入力・保存
    # --------------------------------

    with st.form(key=f"user_forecast_form_{ticker}"):

        col1, col2 = st.columns([4, 6])

        with col1:

            st.write("✏️ 独自収支予想")

            edited_df = st.data_editor(
                forecast_df,
                hide_index=True,
                width="stretch",
                disabled=[
                    "直近1年実績",
                    "直近四半期×4"
                ],
                key=editor_key
            )

        with col2:

            memo = st.text_area(
                "✏️ 独自予想の根拠",
                value=user_fc.get("memo", ""),
                height=260,
                key=f"user_forecast_memo_{ticker}"
            )

        submitted = st.form_submit_button(
            "💾 独自予想を更新",
            width="stretch"
        )

    if submitted:

        save_df = edited_df.drop(
            columns=[
                "直近1年実績",
                "直近四半期×4"
            ],
            errors="ignore"
        )

        save_df = save_df[
            save_df["項目"] != "EPS（円）"
        ]

        update_user_forecast(
            stock_meta,
            save_df,
            memo
        )

        st.success("独自予想を更新しました")
