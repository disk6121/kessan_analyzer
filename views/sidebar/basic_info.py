
import streamlit as st
import pandas as pd


def render_basic_info(stock_meta, combined_data):

    with st.expander("⚙️ 基礎情報"):

        # ----------------------------------
        # ① 基本情報
        # ----------------------------------

        meta_df = pd.DataFrame.from_dict({
            "項目": ["証券コード", "企業名", "上場区分"],
            "値": [
                stock_meta.get("ticker"),
                stock_meta.get("company_name"),
                stock_meta.get("exchange_name")
            ]
        })

        edited_meta = st.data_editor(
            meta_df,
            hide_index=True,
            width="stretch",
            num_rows="fixed",
            disabled=["項目"],
            key="meta_editor"
        )

        if edited_meta is not None:

            new_vals = edited_meta["値"].tolist()

            stock_meta["ticker"] = new_vals[0]
            stock_meta["company_name"] = new_vals[1]
            stock_meta["exchange_name"] = new_vals[2]

        # ----------------------------------
        # ② 最新決算期の選択肢を作成
        # ----------------------------------

        available_periods = []

        for key in (combined_data or {}).keys():

            try:
                year, quarter = key.split("_")

                if quarter in ["1Q", "2Q", "3Q", "4Q"]:
                    available_periods.append(
                        (int(year), quarter)
                    )

            except:
                continue

        available_periods = sorted(
            set(available_periods),
            reverse=True
        )

        if available_periods:

            # analyzed_periodから決算月を取得
            current_period = stock_meta.get(
                "analyzed_period", ""
            )

            try:
                fiscal_month = int(
                    current_period.split("年")[1].split("月期")[0]
                )
            except:
                fiscal_month = ""

            # 選択肢を作成
            period_options = [
                (
                    f"{year}年{fiscal_month}月期 {quarter}"
                    if fiscal_month
                    else f"{year}年 {quarter}"
                )
                for year, quarter in available_periods
            ]

            # analyzed_periodを初期値にする
            if current_period in period_options:
                default_index = period_options.index(
                    current_period
                )
            else:
                default_index = 0

            selected_period = st.selectbox(
                "最新決算期",
                options=period_options,
                index=default_index,
                key=f"basic_info_period_{stock_meta.get('ticker')}"
            )

            # ----------------------------------
            # ③ 選択内容をstock_metaに反映
            # ----------------------------------

            stock_meta["analyzed_period"] = selected_period
