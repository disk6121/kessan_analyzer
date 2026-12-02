import pandas as pd
import streamlit as st
import re

from database.load_repository import get_latest_forecast


def format_amount(value):
    if value is None:
        return "-"
    return f"{value:,.0f} 百万円"


def get_margin(value, revenue):
    if value is None or revenue is None or revenue == 0:
        return "-"
    return f"{value / revenue * 100:.1f}%"


def get_pct_string(current, base):
    if current is None or base is None or base == 0:
        return "-"
    change = (current - base) / base * 100
    return f"{change:+.1f}%"

def render_cash_flow_table(stock_meta):
    annual = stock_meta.get("annual_performance", {}) or {}
    history = annual.get("history", {}) or {}
    # CF情報が存在する年度のみ抽出
    years = sorted(
        [
            y for y, data in history.items()
            if isinstance(data.get("cash_flow"), dict)
            and any(
                v is not None
                for v in data["cash_flow"].values()
            )
        ],
        key=int
    )

    if not years:
        return

    st.write("#### 💰 キャッシュフロー実績")
    st.caption("単位：百万円")

    items = [
        ("営業活動CF", "operating_cf"),
        ("投資活動CF", "investing_cf"),
        ("財務活動CF", "financing_cf"),
        ("現金及び現金同等物の増減", "net_change_in_cash"),
        ("フリーキャッシュフロー（FCF）", "free_cash_flow"),
    ]

    rows = []

    for item_name, metric in items:
        row = {"項目": item_name}
        for year in years:
            cf = history[year].get("cash_flow", {})
            if metric == "free_cash_flow":
                operating = cf.get("operating_cf")
                investing = cf.get("investing_cf")

                value = (
                    operating + investing
                    if operating is not None
                    and investing is not None
                    else None
                )

            else:
                value = cf.get(metric)

            row[f"{year}年"] = (
                f"{value:,.0f}"
                if value is not None
                else "-"
            )

        rows.append(row)

    cf_df = pd.DataFrame(rows)

    st.dataframe(
        cf_df,
        hide_index=True,
        width="stretch"
    )


def render_growth_table(stock_meta):

    st.write("#### 📈 通期実績・通期予想")
    annual = stock_meta.get("annual_performance", {}) or {}
    history = annual.get("history", {})
    if not history:
        st.info("通期データがありません。")
        return
    fiscal_month = stock_meta.get("analyzed_period")
    match = re.search(r"(\d+)月期", str(fiscal_month))
    fiscal_month = int(match.group(1)) if match else ""
    items = [
        ("売上高", "revenue"),
        ("売上総利益", "gross_profit"),
        ("営業利益", "operating_income"),
        ("経常利益", "ordinary_income"),
        ("純利益", "net_income"),
    ]

    # 年度順
    years = sorted(history.keys(), key=int)
    rows = []
    for item_name, metric in items:
        row = {
            "項目": item_name
        }
        prev_value = None
        for year in years:
            data = history[year]
            value = data.get(metric)
            revenue = data.get("revenue")
            data_type = data.get("type", "actual")
            title = f"{year}/{fiscal_month}期"
            if data_type == "forecast":
                title += "(予)"
            row[f"{title}\n金額"] = format_amount(value)
            row[f"{title}\n利益率"] = (
                "-"
                if metric == "revenue"
                else get_margin(value, revenue)
            )
            if prev_value is None:
                row[f"{title}\n成長率"] = "-"
            else:
                row[f"{title}\n成長率"] = get_pct_string(
                    value,
                    prev_value
                )
            prev_value = value
        rows.append(row)
    growth_df = pd.DataFrame(rows)
    #
    # 色付け
    #
    def style_table(df):
        styles = pd.DataFrame(
            "",
            index=df.index,
            columns=df.columns
        )
        col = 1
        for year in years:
            data_type = history[year].get("type")
            if data_type == "forecast":
                color = "#e1fff1"      # 薄緑
            else:
                color = "#eef7ff"      # 水色
            styles.iloc[:, col:col+3] = f"background-color:{color}"
            col += 3
        # 成長率
        for col_name in df.columns:
            if "成長率" not in col_name:
                continue
            for idx in df.index:
                val = str(df.loc[idx, col_name])
                if val.startswith("+"):
                    styles.loc[idx, col_name] += ";color:green;font-weight:bold"
                elif val.startswith("-") and val != "-":
                    styles.loc[idx, col_name] += ";color:red;font-weight:bold"

        return styles
    styled_df = (
        growth_df.style
        .apply(style_table, axis=None)
    )
    st.dataframe(
        styled_df,
        hide_index=True,
        width="stretch"
    )

    render_cash_flow_table(stock_meta)



def get_progress_judgement(progress_pct, quarter):

    if progress_pct is None:
        return "-"

    # 目安
    target_map = {
        "1Q": 25,
        "2Q": 50,
        "3Q": 75
    }

    target = target_map.get(quarter)

    if target is None:
        return "-"

    ratio = progress_pct / target

    if ratio >= 1.15:
        return "◎ 上振れ期待"
    elif ratio >= 1.0:
        return "○ 順調"
    elif ratio >= 0.85:
        return "△ やや遅れ"
    else:
        return "× 遅れ"







def render_progress_table(stock_meta, combined_data):

    fiscal_month = stock_meta.get("analyzed_period", "")

    try:

        fiscal_month = int(

            fiscal_month.split("年")[1].split("月期")[0]

        )

    except:

        fiscal_month = None

    # ----------------------------------

    # ① combined_dataから四半期一覧を取得

    # ----------------------------------

    available_periods = []

    for key in combined_data.keys():

        try:

            year, quarter = key.split("_")

            if quarter in ["1Q", "2Q", "3Q"]:

                available_periods.append(

                    (int(year), quarter)

                )

        except:

            continue

    # 重複排除・新しい順に並べる

    available_periods = sorted(

        set(available_periods),

        reverse=True

    )

    if not available_periods:

        return

    # ----------------------------------

    # ② combined_dataの最新四半期を初期値にする

    # ----------------------------------

    default_period = available_periods[0]

    period_str = stock_meta.get("analyzed_period", "")

    try:

        analyzed_year = int(period_str[:4])

        if "3Q" in period_str:

            analyzed_quarter = "3Q"

        elif "2Q" in period_str:

            analyzed_quarter = "2Q"

        elif "1Q" in period_str:

            analyzed_quarter = "1Q"

        else:

            analyzed_quarter = None

    except:

        analyzed_quarter = None

        analyzed_year = None

    default_period = (analyzed_year, analyzed_quarter)

    if default_period not in available_periods:

        default_period = available_periods[0]

    # ----------------------------------

    # ③ プルダウン

    # ----------------------------------

    period_options = [

        f"{year}年{fiscal_month or ''}月期 {quarter}"

        for year, quarter in available_periods

    ]

    default_index = available_periods.index(

        default_period

    )

    selected_label = st.selectbox(

        "表示する決算期",

        period_options,

        index=default_index,

        key=f"progress_period_{stock_meta.get('ticker')}"

    )

    selected_index = period_options.index(selected_label)

    fiscal_year, q = available_periods[selected_index]

    # ----------------------------------

    # ④ 選択期と前年同期のデータ取得

    # ----------------------------------

    current_key = f"{fiscal_year}_{q}"

    prior_key = f"{fiscal_year-1}_{q}"

    current_data = combined_data.get(current_key, {})

    prior_data = combined_data.get(prior_key, {})

    ap = stock_meta.get("annual_performance", {})

    forecast = get_latest_forecast(ap)

    metrics = [

        ("売上高", "revenue"),

        ("営業利益", "operating_income"),

        ("純利益", "net_income")

    ]

    rows = []

    for name, key in metrics:

        current_value = current_data.get(key)

        prior_value = prior_data.get(key)

        forecast_value = forecast.get(key)

        # 前年同期比

        if (

            current_value is not None

            and prior_value not in (None, 0)

        ):

            yoy = (

                (current_value-prior_value)

                / prior_value * 100

            )

            yoy_str = f"{yoy:+.1f}%"

        else:

            yoy_str = "-"

        # 進捗率

        if (

            current_value is not None

            and forecast_value not in (None, 0)

        ):

            progress = (

                current_value / forecast_value * 100

            )

            progress_str = f"{progress:.1f}%"

        else:

            progress = None

            progress_str = "-"

        rows.append({

            "項目": name,

            f"{fiscal_year-1}年{fiscal_month or ''}月期{q}":

                f"{prior_value:,.0f} 百万円"

                if prior_value is not None else "-",

            f"{fiscal_year}年{fiscal_month or ''}月期{q}":

                f"{current_value:,.0f} 百万円"

                if current_value is not None else "-",

            "前年同期比": yoy_str,

            "通期予想進捗率": progress_str,

            "達成度判定":

                get_progress_judgement(progress, q)

        })

    df = pd.DataFrame(rows)

    # ----------------------------------

    # ⑤ 表の装飾

    # ----------------------------------

    def style_table(df):

        styles = pd.DataFrame(

            "",

            index=df.index,

            columns=df.columns

        )

        styles.iloc[:, 1] = "background-color:#fafafa"

        styles.iloc[:, 2] = "background-color:#eef7ff"

        for col in df.columns:

            if "前年同期比" in col:

                for idx in df.index:

                    val = str(df.loc[idx, col])

                    if val.startswith("+"):

                        styles.loc[idx, col] = (

                            "color:green;font-weight:bold"

                        )

                    elif val.startswith("-") and val != "-":

                        styles.loc[idx, col] = (

                            "color:red;font-weight:bold"

                        )

        for idx in df.index:

            judge = df.loc[idx, "達成度判定"]

            if "◎" in judge:

                styles.loc[idx, "達成度判定"] = (

                    "background-color:#d8f5d8;font-weight:bold"

                )

            elif "○" in judge:

                styles.loc[idx, "達成度判定"] = (

                    "background-color:#edf7d6"

                )

            elif "△" in judge:

                styles.loc[idx, "達成度判定"] = (

                    "background-color:#fff2cc"

                )

            elif "×" in judge:

                styles.loc[idx, "達成度判定"] = (

                    "background-color:#ffd6d6;font-weight:bold"

                )

        return styles

    st.dataframe(

        df.style.apply(style_table, axis=None),

        hide_index=True,

        width="stretch"

    )

    # ----------------------------------

    # ⑥ 業績予想修正チェック

    # ----------------------------------

    if forecast:

        net_income = forecast.get("net_income", {})

        forecast_profit = stock_meta.get("net_income_forecast") or 0

        if forecast_profit / 1000000 != net_income:

            st.warning("★★★業績予想の修正あり★★★")

            st.write(

                f"純利益 ： {net_income}百万円 "

                f"---→ {forecast_profit/1000000}百万円"

            )
